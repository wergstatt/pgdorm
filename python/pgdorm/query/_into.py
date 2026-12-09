import dataclasses
import types
import typing
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

lazy from pydantic_core import SchemaValidator, core_schema

from pgdorm.enums import JoinKind
from pgdorm.model import AnyTable, ColBase, QueryBuildError, Table
from pgdorm.query._cti_scope import column_qualifier
from pgdorm.query._joins import JoinSpec, TableSource


def _uses_validation_info(node: object) -> bool:
    match node:
        case Mapping():
            t = node.get("type")
            return t == "with-info" or (
                t != "model" and any(_uses_validation_info(v) for v in node.values())
            )
        case list():
            return any(_uses_validation_info(v) for v in node)
        case _:
            return False


def _unwrap_model_schema(
    raw_schema: Mapping[str, object],
) -> tuple[
    Mapping[str, object] | None,
    list[Mapping[str, object]],
    list[Any] | None,  # typing-boundary: pydantic_core dynamic CoreSchema definitions
]:
    definitions: list[Any] | None = None  # typing-boundary: pydantic_core CoreSchema definitions
    node: Mapping[str, object] = raw_schema
    if node.get("type") == "definitions":
        raw_defs, inner = node.get("definitions"), node.get("schema")
        if not isinstance(raw_defs, list) or not isinstance(inner, Mapping):  # pragma: no cover
            return None, [], None
        definitions, node = raw_defs, inner
        if node.get("type") == "definition-ref":
            target_ref = node.get("schema_ref")
            resolved = next(
                (d for d in definitions if isinstance(d, Mapping) and d.get("ref") == target_ref),
                None,
            )
            if resolved is None:  # pragma: no cover
                return None, [], None
            node = resolved
    after_wrappers: list[Mapping[str, object]] = []
    while node.get("type") == "function-after":
        inner = node.get("schema")
        if not isinstance(inner, Mapping):  # pragma: no cover
            return None, [], None
        after_wrappers.append(node)
        node = inner
    return (node, after_wrappers, definitions) if node.get("type") == "model" else (None, [], None)


def _extract_tuple_item_schemas(
    model: type[object],
    model_node: Mapping[str, object],
    field_order: tuple[str, ...],
) -> list[Any] | None:  # typing-boundary: pydantic_core dynamic CoreSchema list
    config = model_node.get("config")
    inner = model_node.get("schema")
    if (
        model_node.get("custom_init")
        or model_node.get("root_model")
        or getattr(model, "__private_attributes__", None)
        or (isinstance(config, Mapping) and config.get("extra_fields_behavior") == "allow")
        or not isinstance(inner, Mapping)
        or inner.get("type") != "model-fields"
    ):
        return None
    fields_map = inner.get("fields")
    if (
        not isinstance(fields_map, Mapping)
        or len(field_order) != len(fields_map)
        or frozenset(field_order) != frozenset(fields_map)
    ):
        return None
    item_schemas: list[Any] = []  # typing-boundary: pydantic_core dynamic CoreSchema items
    for fname in field_order:
        fspec = fields_map[fname]
        if (
            not isinstance(fspec, Mapping)
            or "validation_alias" in fspec
            or _uses_validation_info(fschema := fspec.get("schema"))
        ):
            return None
        item_schemas.append(fschema)
    return item_schemas


@lru_cache(maxsize=256)
def compile_pydantic_tuple_validator(
    model: type[object],
    field_order: tuple[str, ...],
) -> Any | None:  # typing-boundary: returns lazy pydantic_core.SchemaValidator or None
    raw_schema = getattr(model, "__pydantic_core_schema__", None)
    if not isinstance(raw_schema, Mapping):
        return None
    model_node, after_wrappers, definitions = _unwrap_model_schema(raw_schema)
    if (
        model_node is None
        or (item_schemas := _extract_tuple_item_schemas(model, model_node, field_order)) is None
    ):
        return None

    fields_set = frozenset(field_order)
    post_init: Any = (  # typing-boundary: optional BaseModel.model_post_init hook
        getattr(model, "model_post_init", None)
        if getattr(model, "__pydantic_post_init__", None)
        else None
    )
    _new, _setattr = object.__new__, object.__setattr__

    def _build(vals: tuple[object, ...]) -> object:
        inst = _new(model)
        _setattr(inst, "__dict__", dict(zip(field_order, vals, strict=True)))
        _setattr(inst, "__pydantic_fields_set__", set(fields_set))
        _setattr(inst, "__pydantic_extra__", None)
        _setattr(inst, "__pydantic_private__", None)
        if post_init is not None:
            post_init(inst, None)
        return inst

    # typing-boundary: pydantic_core dynamic CoreSchema dict
    built: Any = core_schema.no_info_after_validator_function(
        _build, core_schema.tuple_schema(item_schemas)
    )
    for wrapper in reversed(after_wrappers):
        # typing-boundary: pydantic_core dynamic CoreSchema dict
        wrapped: Any = {**wrapper, "schema": built}
        built = wrapped
    if definitions is not None:
        built = core_schema.definitions_schema(built, definitions)
    config: Any = model_node.get("config")  # typing-boundary: pydantic_core CoreConfig
    return SchemaValidator(built, config=config)


type _PlanField = tuple[str, int] | tuple[str, _PlanNode]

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


def _unwrap_nested_model(ann: object) -> tuple[type[object], bool] | None:
    if typing.get_origin(ann) in (types.UnionType, typing.Union):
        args = typing.get_args(ann)
        non_none = [a for a in args if a is not type(None)]
        return (
            (non_none[0], len(non_none) < len(args))
            if len(non_none) == 1 and _is_row_model(non_none[0])
            else None
        )
    return (ann, False) if isinstance(ann, type) and _is_row_model(ann) else None


def _scalar_field_names(model: type[object], fields: tuple[str, ...]) -> tuple[str, ...]:
    hints = typing.get_type_hints(model)
    return tuple(f for f in fields if _unwrap_nested_model(hints.get(f)) is None)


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


def _match_joined_source(
    parent_cls: type[object],
    rel_field: str,
    sub_cls: type[object],
    sub_fields: tuple[str, ...],
    joined: tuple[_BoundSource, ...],
) -> _BoundSource:
    exact = [s for s in joined if rel_field in (s.alias, s.table.__pg_table__)]
    if (hit := _pick_unique_source(exact, parent_cls, rel_field, sub_cls)) is not None:
        return hit
    scalars = _scalar_field_names(sub_cls, sub_fields)
    by_cols = (
        [s for s in joined if all(f in s.table.__pg_columns__ for f in scalars)] if scalars else []
    )
    if (hit := _pick_unique_source(by_cols, parent_cls, rel_field, sub_cls)) is not None:
        return hit
    raise QueryBuildError(
        f"Nested field {rel_field!r} ({sub_cls.__name__}) on {parent_cls.__name__} "
        "does not match any joined table; add .join(...) for it"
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
        qual = column_qualifier(current.table, current.alias, field_name)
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
    leaf_cols: list[tuple[str | None, str]]
    leaf_pg_types: list[str | None]
    field_getter: typing.Callable[[type[object]], tuple[str, ...]]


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
    plan_fields: list[_PlanField] = []
    for fname in fields:
        nested = _unwrap_nested_model(hints.get(fname))
        if nested is not None:
            sub_cls, field_nullable = nested
            sub_fields = state.field_getter(sub_cls)
            matched = _match_joined_source(model, fname, sub_cls, sub_fields, state.joined)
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
            plan_fields.append((fname, child))
        else:
            col_pair, pg_type, src = _resolve_scalar(
                model, fname, current, state.joined, is_root=(current is state.root)
            )
            if current is state.root and src.nullable and not _is_optional_hint(hints.get(fname)):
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


def has_nested_fields(model: type[object], fields: tuple[str, ...]) -> bool:
    hints = typing.get_type_hints(model)
    return any(_unwrap_nested_model(hints.get(f)) is not None for f in fields)


def resolve_into(
    model: type[object],
    fields: tuple[str, ...],
    source: TableSource,
    joins: tuple[JoinSpec, ...],
    field_getter: typing.Callable[[type[object]], tuple[str, ...]],
) -> tuple[tuple[tuple[str | None, str], ...], tuple[str | None, ...], type[object]]:
    if not joins and not has_nested_fields(model, fields):
        tbl = source.table
        missing = [f for f in fields if f not in tbl.__pg_columns__]
        if missing:
            raise QueryBuildError(
                f"Row model {model.__name__} field(s) {missing} do not exist on "
                f"{tbl.__name__}; call .columns(...) with explicit aliases before .into(...)"
            )
        qual = source.alias
        projected = tuple((column_qualifier(tbl, qual, f), f) for f in fields)
        pg_types = tuple(tbl.__pg_columns__[f].pg_type for f in fields)
        return projected, pg_types, model
    return resolve_nested_into(model, fields, source, joins, field_getter)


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
            seen.append(
                _BoundSource(
                    table=j.target.table,
                    qualifier=j.target.alias or j.target.table.__pg_table__,
                    alias=j.target.alias,
                    nullable=j.kind in (JoinKind.LEFT, JoinKind.FULL),
                )
            )
    return seen[0], tuple(seen[1:])


def resolve_nested_into(
    model: type[object],
    fields: tuple[str, ...],
    source: TableSource,
    joins: tuple[JoinSpec, ...],
    field_getter: typing.Callable[[type[object]], tuple[str, ...]],
) -> tuple[tuple[tuple[str | None, str], ...], tuple[str | None, ...], type[object]]:
    root, joined = _bind_join_sources(source, joins)
    state = _IntoWalkState(
        root=root, joined=joined, leaf_cols=[], leaf_pg_types=[], field_getter=field_getter
    )
    plan = _build_node(model, fields, root, state, nullable=False, parent_nullable=False)
    carrier: type[object] = type(f"_NestedInto_{model.__name__}", (), {"__pg_nested_plan__": plan})
    return tuple(state.leaf_cols), tuple(state.leaf_pg_types), carrier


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
    projected = tuple((column_qualifier(tbl, source.alias, name), name) for name in remaining)
    pg_types = tuple(tbl.__pg_columns__[name].pg_type for name in remaining)
    return projected, pg_types
