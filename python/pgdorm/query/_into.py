import dataclasses
import types
import typing
from collections.abc import Mapping
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import Any, Literal

lazy from pydantic import BaseModel, RootModel, TypeAdapter

from pgdorm.enums import JoinKind
from pgdorm.model import AnyTable, ColBase, QueryBuildError, Table, TypeTable
from pgdorm.query._joins import (
    CrossJoin,
    IncludeSpec,
    JoinSpec,
    OnExprJoin,
    OnJoin,
    TableSource,
    UsingJoin,
)


class _PydanticTupleValidator:
    __slots__ = ("_field_order", "_validate")

    def __init__(
        self,
        field_order: tuple[str, ...],
        validate: typing.Callable[[dict[str, object]], object],
    ) -> None:
        self._field_order = field_order
        self._validate = validate

    def validate_python(self, vals: tuple[object, ...]) -> object:
        return self._validate(dict(zip(self._field_order, vals, strict=True)))


@lru_cache(maxsize=256)
def compile_pydantic_tuple_validator(
    model: type[object],
    field_order: tuple[str, ...],
) -> _PydanticTupleValidator | None:
    if not (
        isinstance(model, type)
        and isinstance(getattr(model, "model_fields", None), Mapping)
        and callable(getattr(model, "model_validate", None))
    ):
        return None
    if not issubclass(model, BaseModel) or issubclass(model, RootModel):
        return None
    return _PydanticTupleValidator(field_order, TypeAdapter(model).validate_python)


type _PlanTable = tuple[AnyTable, bool, int, int]

type _PlanCollectionTable = tuple[Literal["table"], int, AnyTable, bool, tuple[str, ...]]

type _PlanCollectionDtoField = tuple[str, str, ColBase]

type _PlanCollectionDto = tuple[
    Literal["dto"], int, type[object], bool, tuple[bool, tuple[_PlanCollectionDtoField, ...]]
]

type _PlanCollection = _PlanCollectionTable | _PlanCollectionDto

type _PlanField = (
    tuple[str, int] | tuple[str, _PlanTable] | tuple[str, _PlanCollection] | tuple[str, _PlanNode]
)

type _PlanNode = tuple[type[object], bool, bool, int, int, tuple[_PlanField, ...]]


@dataclass(frozen=True, kw_only=True, slots=True)
class _BoundSource:
    table: AnyTable
    qualifier: str
    alias: str | None
    nullable: bool


def _is_row_model(obj: object) -> bool:
    return (
        isinstance(obj, type)
        and not issubclass(obj, Table)
        and (
            dataclasses.is_dataclass(obj)
            or (issubclass(obj, tuple) and isinstance(getattr(obj, "_fields", None), tuple))
            or isinstance(getattr(obj, "model_fields", None), Mapping)
        )
    )


def _is_kw_only(model: type[object]) -> bool:
    if dataclasses.is_dataclass(model):
        return any(f.kw_only for f in dataclasses.fields(model) if f.init)
    return isinstance(getattr(model, "model_fields", None), Mapping)


def _is_optional_hint(ann: object) -> bool:
    if ann is None or ann is object or ann is Any:  # typing-boundary: dynamic untyped annotation
        return True
    return typing.get_origin(ann) in (types.UnionType, typing.Union) and type(
        None
    ) in typing.get_args(ann)


def _unwrap_type(ann: object) -> tuple[type[object], bool] | None:
    if typing.get_origin(ann) in (types.UnionType, typing.Union):
        args = typing.get_args(ann)
        non_none = [a for a in args if a is not type(None)]
        if len(non_none) == 1 and isinstance(non_none[0], type):
            return non_none[0], len(non_none) < len(args)
        return None
    return (ann, False) if isinstance(ann, type) else None


def _unwrap_nested_model(ann: object) -> tuple[type[object], bool] | None:
    unwrapped = _unwrap_type(ann)
    return unwrapped if unwrapped is not None and _is_row_model(unwrapped[0]) else None


def _unwrap_nested_table(ann: object) -> tuple[AnyTable, bool] | None:
    unwrapped = _unwrap_type(ann)
    if unwrapped is None:
        return None
    cls, is_opt = unwrapped
    if issubclass(cls, (Table, TypeTable)) and cls not in (Table, TypeTable):
        return cls, is_opt
    return None


def _unwrap_collection(ann: object) -> tuple[type[object], bool, bool] | None:
    """Return `(elem_cls, is_tuple, is_table)` for `list[Elem]` / `tuple[Elem, ...]`."""
    origin = typing.get_origin(ann)
    args = typing.get_args(ann)
    if origin is list and len(args) == 1 and isinstance(args[0], type):
        elem, is_tuple = args[0], False
    elif origin is tuple and len(args) == 2 and args[1] is Ellipsis and isinstance(args[0], type):
        elem, is_tuple = args[0], True
    else:
        return None
    if issubclass(elem, (Table, TypeTable)) and elem not in (Table, TypeTable):
        return elem, is_tuple, True
    if _is_row_model(elem):
        return elem, is_tuple, False
    return None


def _is_scalar_collection_col(
    fname: str, current: _BoundSource, includes: tuple[IncludeSpec, ...]
) -> bool:
    if any(fname in (inc.name, inc.child.table.__pg_table__) for inc in includes):
        return False
    col = current.table.__pg_columns__.get(fname)
    return col is not None and (col.pg_type in ("json", "jsonb") or col.pg_type.endswith("[]"))


def _is_scalar_type_table_col(
    fname: str,
    tbl_cls: AnyTable,
    current: _BoundSource,
    all_sources: tuple[_BoundSource, ...],
) -> bool:
    return (
        issubclass(tbl_cls, TypeTable)
        and fname in current.table.__pg_columns__
        and current.table.__pg_columns__[fname].enum_type is tbl_cls
        and not any(fname in (s.alias, s.table.__pg_table__) for s in all_sources)
    )


def _scalar_field_names(model: type[object], fields: tuple[str, ...]) -> tuple[str, ...]:
    hints = typing.get_type_hints(model)
    return tuple(
        f
        for f in fields
        if _unwrap_nested_model(hints.get(f)) is None and _unwrap_nested_table(hints.get(f)) is None
    )


def _pick_unique_source(
    hits: list[_BoundSource], parent_cls: type[object], rel_field: str, sub_cls: type[object]
) -> _BoundSource | None:
    if len(hits) == 1:
        return hits[0]
    if len(hits) > 1:
        names = [s.qualifier for s in hits]
        raise QueryBuildError(
            f"Nested field {rel_field!r} ({sub_cls.__name__}) on {parent_cls.__name__} "
            f"ambiguously matches multiple joined tables: {names}; use Table.alias({rel_field!r})"
        )
    return None


def _try_match_joined_source(
    parent_cls: type[object],
    rel_field: str,
    sub_cls: type[object],
    scalars: tuple[str, ...],
    joined: tuple[_BoundSource, ...],
) -> _BoundSource | None:
    exact = [s for s in joined if rel_field in (s.alias, s.table.__pg_table__)]
    if (hit := _pick_unique_source(exact, parent_cls, rel_field, sub_cls)) is not None:
        return hit
    by_cols = (
        [s for s in joined if all(f in s.table.__pg_columns__ for f in scalars)] if scalars else []
    )
    return _pick_unique_source(by_cols, parent_cls, rel_field, sub_cls)


def _match_table_source(
    parent_cls: type[object],
    rel_field: str,
    target_cls: AnyTable,
    all_sources: tuple[_BoundSource, ...],
) -> _BoundSource:
    by_name = [s for s in all_sources if rel_field in (s.alias, s.table.__pg_table__)]
    if by_name:
        compat = [s for s in by_name if issubclass(s.table, target_cls)]
        if not compat:
            actual = by_name[0].table.__name__
            raise QueryBuildError(
                f"Nested table field {rel_field!r} ({target_cls.__name__}) on "
                f"{parent_cls.__name__} matches source {rel_field!r} ({actual}), "
                f"which is not a {target_cls.__name__}"
            )
        hit = _pick_unique_source(compat, parent_cls, rel_field, target_cls)
        assert hit is not None
        return hit
    exact_cls = [s for s in all_sources if s.table is target_cls]
    if (hit := _pick_unique_source(exact_cls, parent_cls, rel_field, target_cls)) is not None:
        return hit
    sub_cls = [s for s in all_sources if issubclass(s.table, target_cls)]
    if (hit := _pick_unique_source(sub_cls, parent_cls, rel_field, target_cls)) is not None:
        return hit
    raise QueryBuildError(
        f"Nested table field {rel_field!r} ({target_cls.__name__}) on {parent_cls.__name__} "
        "does not match any FROM/JOIN table; add .join(...) for it"
    )


def _resolve_scalar(
    model: type[object],
    field_name: str,
    current: _BoundSource,
    joined: tuple[_BoundSource, ...],
    *,
    is_root: bool,
) -> tuple[tuple[str, str], str, _BoundSource]:
    if field_name in current.table.__pg_columns__:
        col = current.table.__pg_columns__[field_name]
        qual = current.alias or current.table.__pg_table__
        return (qual, field_name), col.pg_type, current
    if is_root and joined:
        hits = [s for s in joined if field_name in s.table.__pg_columns__]
        if len(hits) == 1:
            col = hits[0].table.__pg_columns__[field_name]
            return (hits[0].qualifier, field_name), col.pg_type, hits[0]
        if len(hits) > 1:
            names = [s.qualifier for s in hits]
            raise QueryBuildError(
                f"Field {field_name!r} on {model.__name__} is ambiguous across joined tables: "
                f"{names}"
            )
    raise QueryBuildError(
        f"Row model {model.__name__} field {field_name!r} does not exist on "
        f"{current.table.__name__}"
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class _IntoWalkState:
    root: _BoundSource
    joined: tuple[_BoundSource, ...]
    includes: tuple[IncludeSpec, ...]
    narrowed_includes: dict[str, tuple[str, ...]]
    leaf_cols: list[tuple[str | None, str]]
    leaf_pg_types: list[str | None]
    field_getter: typing.Callable[[type[object]], tuple[str, ...]]


def _pick_unique_include(
    hits: list[IncludeSpec], parent_cls: type[object], rel_field: str, elem_cls: type[object]
) -> IncludeSpec | None:
    if len(hits) == 1:
        return hits[0]
    if len(hits) > 1:
        names = [inc.name for inc in hits]
        raise QueryBuildError(
            f"Nested collection field {rel_field!r} ({elem_cls.__name__}) on {parent_cls.__name__} "
            f"ambiguously matches multiple includes: {names}; pass alias={rel_field!r}"
        )
    return None


def _match_table_include(
    parent_cls: type[object],
    rel_field: str,
    elem_cls: AnyTable,
    includes: tuple[IncludeSpec, ...],
) -> IncludeSpec:
    by_name = [inc for inc in includes if rel_field in (inc.name, inc.child.table.__pg_table__)]
    if by_name:
        compat = [inc for inc in by_name if issubclass(inc.child.table, elem_cls)]
        if not compat:
            actual = by_name[0].child.table.__name__
            raise QueryBuildError(
                f"Nested collection field {rel_field!r} ({elem_cls.__name__}) on "
                f"{parent_cls.__name__} matches include {rel_field!r} ({actual}), "
                f"which is not a {elem_cls.__name__}"
            )
        hit = _pick_unique_include(compat, parent_cls, rel_field, elem_cls)
        assert hit is not None
        return hit
    for group in (
        [inc for inc in includes if inc.child.table is elem_cls],
        [inc for inc in includes if issubclass(inc.child.table, elem_cls)],
    ):
        if (hit := _pick_unique_include(group, parent_cls, rel_field, elem_cls)) is not None:
            return hit
    raise QueryBuildError(
        f"Nested collection field {rel_field!r} ({elem_cls.__name__}) on {parent_cls.__name__} "
        f"does not match any .include(...); add .include({elem_cls.__name__})"
    )


def _match_dto_include(
    parent_cls: type[object],
    rel_field: str,
    dto_cls: type[object],
    dto_fields: tuple[str, ...],
    includes: tuple[IncludeSpec, ...],
) -> IncludeSpec:
    by_name = [inc for inc in includes if rel_field in (inc.name, inc.child.table.__pg_table__)]
    if (hit := _pick_unique_include(by_name, parent_cls, rel_field, dto_cls)) is not None:
        return hit
    by_cols = (
        [inc for inc in includes if all(f in inc.child.table.__pg_columns__ for f in dto_fields)]
        if dto_fields
        else []
    )
    if (hit := _pick_unique_include(by_cols, parent_cls, rel_field, dto_cls)) is not None:
        return hit
    raise QueryBuildError(
        f"Nested collection field {rel_field!r} ({dto_cls.__name__}) on {parent_cls.__name__} "
        "does not match any .include(...); add .include(ChildTable, ...) for it"
    )


def _record_include_projection(
    inc: IncludeSpec, cols: tuple[str, ...], state: _IntoWalkState
) -> int:
    prev = state.narrowed_includes.get(inc.lat_alias)
    if prev is not None and prev != cols:
        raise QueryBuildError(
            f"Include {inc.name!r} bound with conflicting projections; "
            "add a second .include(..., alias=...) for distinct projections"
        )
    state.narrowed_includes[inc.lat_alias] = cols
    idx = len(state.leaf_cols)
    state.leaf_cols.append((inc.lat_alias, "items"))
    state.leaf_pg_types.append("jsonb")
    return idx


def _bind_collection_field(
    model: type[object],
    fname: str,
    elem_cls: type[object],
    *,
    is_tuple: bool,
    is_table: bool,
    state: _IntoWalkState,
) -> _PlanField:
    if is_table:
        # typing-boundary: _unwrap_collection verified elem_cls is a concrete Table/TypeTable
        tbl_cls: AnyTable = elem_cls  # ty: ignore[invalid-assignment]
        inc = _match_table_include(model, fname, tbl_cls, state.includes)
        cols = inc.child.table.__pg_column_order__
        pg_types = tuple(inc.child.table.__pg_columns__[c].pg_type for c in cols)
        if inc.child.table.__pg_optimistic_lock__:
            cols = (*cols, "xmin")
            pg_types = (*pg_types, "xid")
        col_idx = _record_include_projection(inc, cols, state)
        return (fname, ("table", col_idx, inc.child.table, is_tuple, pg_types))

    dto_fields = state.field_getter(elem_cls)
    inc = _match_dto_include(model, fname, elem_cls, dto_fields, state.includes)
    missing = [f for f in dto_fields if f not in inc.child.table.__pg_columns__]
    if missing:
        raise QueryBuildError(
            f"Nested collection model {elem_cls.__name__} field(s) {missing} do not exist on "
            f"{inc.child.table.__name__}"
        )
    col_idx = _record_include_projection(inc, dto_fields, state)
    field_specs = tuple(
        (f, inc.child.table.__pg_columns__[f].pg_type, inc.child.table.__pg_columns__[f])
        for f in dto_fields
    )
    return (fname, ("dto", col_idx, elem_cls, is_tuple, (_is_kw_only(elem_cls), field_specs)))


def _bind_table_field(
    model: type[object],
    fname: str,
    tbl_cls: AnyTable,
    field_nullable: bool,
    state: _IntoWalkState,
    *,
    parent_nullable: bool,
) -> _PlanField:
    all_sources = (state.root, *state.joined)
    matched = _match_table_source(model, fname, tbl_cls, all_sources)
    if (matched.nullable or parent_nullable) and not field_nullable:
        raise QueryBuildError(
            f"Nested field {fname!r} on {model.__name__} targets an outer join "
            f"({matched.qualifier!r}) and must be typed as {tbl_cls.__name__} | None"
        )
    col_offset = len(state.leaf_cols)
    qual = matched.alias or matched.table.__pg_table__
    for col_name in matched.table.__pg_column_order__:
        col = matched.table.__pg_columns__[col_name]
        state.leaf_cols.append((qual, col_name))
        state.leaf_pg_types.append(col.pg_type)
    if matched.table.__pg_optimistic_lock__:
        state.leaf_cols.append((qual, "xmin"))
        state.leaf_pg_types.append("xid")
    return (fname, (matched.table, field_nullable, col_offset, len(state.leaf_cols)))


def _bind_child_model(
    model: type[object],
    fname: str,
    sub_cls: type[object],
    field_nullable: bool,
    current: _BoundSource,
    state: _IntoWalkState,
    *,
    parent_nullable: bool,
) -> _PlanField:
    sub_fields = state.field_getter(sub_cls)
    scalars = _scalar_field_names(sub_cls, sub_fields)
    matched = _try_match_joined_source(model, fname, sub_cls, scalars, state.joined)
    if matched is None:
        if sub_fields and not scalars:
            child = _build_node(
                sub_cls,
                sub_fields,
                current,
                state,
                nullable=field_nullable,
                parent_nullable=parent_nullable,
            )
            return (fname, child)
        raise QueryBuildError(
            f"Nested field {fname!r} ({sub_cls.__name__}) on {model.__name__} "
            "does not match any joined table; add .join(...) for it"
        )
    if (matched.nullable or parent_nullable) and not field_nullable:
        raise QueryBuildError(
            f"Nested field {fname!r} on {model.__name__} targets an outer join "
            f"({matched.qualifier!r}) and must be typed as {sub_cls.__name__} | None"
        )
    child = _build_node(
        sub_cls,
        sub_fields,
        matched,
        state,
        nullable=field_nullable,
        parent_nullable=parent_nullable or matched.nullable,
    )
    return (fname, child)


def _build_node(
    model: type[object],
    fields: tuple[str, ...],
    current: _BoundSource,
    state: _IntoWalkState,
    *,
    nullable: bool,
    parent_nullable: bool,
) -> _PlanNode:
    hints = typing.get_type_hints(model)
    leaf_start = len(state.leaf_cols)
    all_sources = (state.root, *state.joined)
    plan_fields: list[_PlanField] = []
    for fname in fields:
        ann = hints.get(fname)
        if (nested := _unwrap_nested_model(ann)) is not None:
            plan_fields.append(
                _bind_child_model(
                    model,
                    fname,
                    nested[0],
                    nested[1],
                    current,
                    state,
                    parent_nullable=parent_nullable,
                )
            )
        elif (tbl := _unwrap_nested_table(ann)) is not None and not _is_scalar_type_table_col(
            fname, tbl[0], current, all_sources
        ):
            plan_fields.append(
                _bind_table_field(
                    model, fname, tbl[0], tbl[1], state, parent_nullable=parent_nullable
                )
            )
        elif (coll := _unwrap_collection(ann)) is not None and not _is_scalar_collection_col(
            fname, current, state.includes
        ):
            plan_fields.append(
                _bind_collection_field(
                    model, fname, coll[0], is_tuple=coll[1], is_table=coll[2], state=state
                )
            )
        else:
            col_pair, pg_type, src = _resolve_scalar(
                model, fname, current, state.joined, is_root=(current is state.root)
            )
            if current is state.root and src.nullable and not _is_optional_hint(ann):
                raise QueryBuildError(
                    f"Field {fname!r} on {model.__name__} targets an outer-joined table "
                    f"({src.qualifier!r}) and must be typed as optional (| None)"
                )
            idx = len(state.leaf_cols)
            state.leaf_cols.append(col_pair)
            state.leaf_pg_types.append(pg_type)
            plan_fields.append((fname, idx))
    return (
        model,
        nullable,
        _is_kw_only(model),
        leaf_start,
        len(state.leaf_cols),
        tuple(plan_fields),
    )


def has_nested_fields(
    model: type[object],
    fields: tuple[str, ...],
    source_table: AnyTable,
    includes: tuple[IncludeSpec, ...] = (),
) -> bool:
    hints = typing.get_type_hints(model)
    for f in fields:
        ann = hints.get(f)
        if _unwrap_nested_model(ann) is not None:
            return True
        if _unwrap_collection(ann) is not None and not (
            f in source_table.__pg_columns__
            and not any(f in (inc.name, inc.child.table.__pg_table__) for inc in includes)
            and (
                source_table.__pg_columns__[f].pg_type in ("json", "jsonb")
                or source_table.__pg_columns__[f].pg_type.endswith("[]")
            )
        ):
            return True
        tbl = _unwrap_nested_table(ann)
        if tbl is not None and not (
            issubclass(tbl[0], TypeTable)
            and f in source_table.__pg_columns__
            and source_table.__pg_columns__[f].enum_type is tbl[0]
        ):
            return True
    return False


def resolve_into(
    model: type[object],
    fields: tuple[str, ...],
    source: TableSource,
    joins: tuple[JoinSpec, ...],
    field_getter: typing.Callable[[type[object]], tuple[str, ...]],
) -> tuple[tuple[tuple[str | None, str], ...], tuple[str | None, ...], type[object]]:
    projected, pg_types, target, _ = resolve_select_into(
        model, fields, source, joins, (), field_getter
    )
    return projected, pg_types, target


def resolve_select_into(
    model: type[object],
    fields: tuple[str, ...],
    source: TableSource,
    joins: tuple[JoinSpec, ...],
    includes: tuple[IncludeSpec, ...],
    field_getter: typing.Callable[[type[object]], tuple[str, ...]],
) -> tuple[
    tuple[tuple[str | None, str], ...],
    tuple[str | None, ...],
    type[object],
    tuple[IncludeSpec, ...],
]:
    if not joins and not includes and not has_nested_fields(model, fields, source.table, includes):
        tbl = source.table
        missing = [f for f in fields if f not in tbl.__pg_columns__]
        if missing:
            raise QueryBuildError(
                f"Row model {model.__name__} field(s) {missing} do not exist on "
                f"{tbl.__name__}; call .columns(...) with explicit aliases before .into(...)"
            )
        qual = source.alias or tbl.__pg_table__
        projected = tuple((qual, f) for f in fields)
        pg_types = tuple(tbl.__pg_columns__[f].pg_type for f in fields)
        return projected, pg_types, model, includes
    return resolve_nested_into(model, fields, source, joins, includes, field_getter)


def _join_parent_nullable(j: JoinSpec, seen: list[_BoundSource]) -> bool:
    by_qual = {s.qualifier: s for s in seen}
    match j.predicate:
        case OnJoin(pairs=pairs):
            return any(
                by_qual[q].nullable for lt, _, rt, _ in pairs for q in (lt, rt) if q in by_qual
            )
        case UsingJoin(cols=cols):
            matching = [s for s in seen if all(c in s.table.__pg_columns__ for c in cols)]
            return all(s.nullable for s in matching)
        case OnExprJoin(expr=expr):
            return any(by_qual[q].nullable for q in expr._rust.referenced_tables() if q in by_qual)
        case CrossJoin():  # pragma: no cover - CROSS JOIN never uses JoinKind.INNER
            return False


def _bind_join_sources(
    source: TableSource, joins: tuple[JoinSpec, ...]
) -> tuple[_BoundSource, tuple[_BoundSource, ...]]:
    root = _BoundSource(
        table=source.table,
        qualifier=source.alias or source.table.__pg_table__,
        alias=source.alias,
        nullable=False,
    )
    seen: list[_BoundSource] = [root]
    for j in joins:
        if j.kind in (JoinKind.RIGHT, JoinKind.FULL):
            seen = [dataclasses.replace(s, nullable=True) for s in seen]
        if isinstance(j.target, TableSource):
            is_nullable = j.kind in (JoinKind.LEFT, JoinKind.FULL) or (
                j.kind is JoinKind.INNER and _join_parent_nullable(j, seen)
            )
            seen.append(
                _BoundSource(
                    table=j.target.table,
                    qualifier=j.target.alias or j.target.table.__pg_table__,
                    alias=j.target.alias,
                    nullable=is_nullable,
                )
            )
    return seen[0], tuple(seen[1:])


def resolve_nested_into(
    model: type[object],
    fields: tuple[str, ...],
    source: TableSource,
    joins: tuple[JoinSpec, ...],
    includes: tuple[IncludeSpec, ...],
    field_getter: typing.Callable[[type[object]], tuple[str, ...]],
) -> tuple[
    tuple[tuple[str | None, str], ...],
    tuple[str | None, ...],
    type[object],
    tuple[IncludeSpec, ...],
]:
    root, joined = _bind_join_sources(source, joins)
    narrowed: dict[str, tuple[str, ...]] = {}
    state = _IntoWalkState(
        root=root,
        joined=joined,
        includes=includes,
        narrowed_includes=narrowed,
        leaf_cols=[],
        leaf_pg_types=[],
        field_getter=field_getter,
    )
    plan = _build_node(model, fields, root, state, nullable=False, parent_nullable=False)
    carrier: type[object] = type(f"_NestedInto_{model.__name__}", (), {"__pg_nested_plan__": plan})
    updated_includes = tuple(
        replace(inc, projected_cols=narrowed[inc.lat_alias]) if inc.lat_alias in narrowed else inc
        for inc in includes
    )
    return tuple(state.leaf_cols), tuple(state.leaf_pg_types), carrier, updated_includes


def resolve_select_except(
    source: object,
    cols: tuple[ColBase, ...],
) -> tuple[tuple[tuple[str | None, str], ...], tuple[str | None, ...]]:
    if not isinstance(source, TableSource):
        raise QueryBuildError("select_except(...) requires a Table or TypeTable source")
    tbl = source.table
    excluded: set[str] = set()
    for col in cols:
        if not isinstance(col, ColBase):
            raise QueryBuildError(f"select_except(...) expects column references, got {col!r}")
        if col.name not in tbl.__pg_columns__ or col.owner not in tbl.__mro__:
            raise QueryBuildError(
                f"select_except(...) column {col.name!r} does not belong to {tbl.__name__}"
            )
        excluded.add(col.name)
    remaining = [name for name in tbl.__pg_column_order__ if name not in excluded]
    if not remaining:
        raise QueryBuildError(f"select_except(...) excluded all columns of {tbl.__name__}")
    qual = source.alias or tbl.__pg_table__
    projected = tuple((qual, name) for name in remaining)
    pg_types = tuple(tbl.__pg_columns__[name].pg_type for name in remaining)
    return projected, pg_types
