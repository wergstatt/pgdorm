import typing
from dataclasses import dataclass

from pgdorm.model import AnyTable, QueryBuildError, TypeTable
from pgdorm.query._clauses._into_targets import (
    _BoundSource,
    _is_kw_only,
    _is_optional_hint,
    _is_scalar_collection_col,
    _is_scalar_jsonb_col,
    _is_scalar_type_table_col,
    _match_table_source,
    _PlanCollectionDtoField,
    _PlanField,
    _PlanLeaf,
    _PlanNode,
    _resolve_scalar,
    _scalar_field_names,
    _try_match_joined_source,
    _unwrap_collection,
    _unwrap_nested_model,
    _unwrap_nested_table,
    resolve_field_post,
)
from pgdorm.query._clauses._joins import (
    IncludeSpec,
    is_columnar_include_eligible,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class _IntoWalkState:
    root: _BoundSource
    joined: tuple[_BoundSource, ...]
    includes: tuple[IncludeSpec, ...]
    narrowed_includes: dict[str, tuple[str, ...]]
    columnar_includes: dict[str, bool]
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
) -> tuple[int, bool]:
    prev = state.narrowed_includes.get(inc.lat_alias)
    if prev is not None and prev != cols:
        raise QueryBuildError(
            f"Include {inc.name!r} bound with conflicting projections; "
            "add a second .include(..., alias=...) for distinct projections"
        )
    state.narrowed_includes[inc.lat_alias] = cols
    columnar = is_columnar_include_eligible(inc, cols)
    state.columnar_includes[inc.lat_alias] = columnar
    idx = len(state.leaf_cols)
    if columnar:
        tbl_cols = inc.child.table.__pg_columns__
        for i, cname in enumerate(cols):
            state.leaf_cols.append((inc.lat_alias, f"_a{i}"))
            pg_ty = "xid" if cname == "xmin" else tbl_cols[cname].pg_type
            state.leaf_pg_types.append(f"{pg_ty}[]")
    else:
        state.leaf_cols.append((inc.lat_alias, "items"))
        state.leaf_pg_types.append("jsonb")
    return idx, columnar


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
        col_idx, columnar = _record_include_projection(inc, cols, state)
        if columnar:
            return (fname, ("table_col", col_idx, inc.child.table, is_tuple, len(cols)))
        return (fname, ("table", col_idx, inc.child.table, is_tuple, pg_types))

    dto_fields = state.field_getter(elem_cls)
    inc = _match_dto_include(model, fname, elem_cls, dto_fields, state.includes)
    missing = [f for f in dto_fields if f not in inc.child.table.__pg_columns__]
    if missing:
        raise QueryBuildError(
            f"Nested collection model {elem_cls.__name__} field(s) {missing} do not exist on "
            f"{inc.child.table.__name__}"
        )
    col_idx, columnar = _record_include_projection(inc, dto_fields, state)
    child_hints = typing.get_type_hints(elem_cls, include_extras=True)
    field_specs: tuple[_PlanCollectionDtoField, ...] = tuple(
        (
            f,
            (col := inc.child.table.__pg_columns__[f]).pg_type,
            *(
                resolve_field_post(col, child_hints.get(f), label=f"{elem_cls.__name__}.{f}")
                or (None, None, False, False, None, "")
            ),
        )
        for f in dto_fields
    )
    tag: typing.Literal["dto", "dto_col"] = "dto_col" if columnar else "dto"
    return (fname, (tag, col_idx, elem_cls, is_tuple, (_is_kw_only(elem_cls), field_specs)))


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


def _bind_scalar_field(
    model: type[object],
    fname: str,
    ann: object,
    current: _BoundSource,
    state: _IntoWalkState,
) -> _PlanField:
    col_pair, pg_type, src = _resolve_scalar(
        model, fname, current, state.joined, is_root=(current is state.root)
    )
    if current is state.root and src.nullable and not _is_optional_hint(ann):
        raise QueryBuildError(
            f"Field {fname!r} on {model.__name__} targets an outer-joined table "
            f"({src.qualifier!r}) and must be typed as optional (| None)"
        )
    post = resolve_field_post(
        src.table.__pg_columns__.get(fname), ann, label=f"{model.__name__}.{fname}"
    )
    idx = len(state.leaf_cols)
    state.leaf_cols.append(col_pair)
    state.leaf_pg_types.append(pg_type)
    leaf: _PlanLeaf = (idx, *post) if post is not None else idx
    return (fname, leaf)


def _build_node(
    model: type[object],
    fields: tuple[str, ...],
    current: _BoundSource,
    state: _IntoWalkState,
    *,
    nullable: bool,
    parent_nullable: bool,
) -> _PlanNode:
    hints = typing.get_type_hints(model, include_extras=True)
    leaf_start = len(state.leaf_cols)
    all_sources = (state.root, *state.joined)
    plan_fields: list[_PlanField] = []
    for fname in fields:
        ann = hints.get(fname)
        if (nested := _unwrap_nested_model(ann)) is not None and not _is_scalar_jsonb_col(
            fname, current, all_sources, is_root=(current is state.root)
        ):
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
            fname, tbl[0], current, all_sources, is_root=(current is state.root)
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
            plan_fields.append(_bind_scalar_field(model, fname, ann, current, state))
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
    hints = typing.get_type_hints(model, include_extras=True)
    for f in fields:
        ann = hints.get(f)
        if _unwrap_nested_model(ann) is not None and not (
            (col := source_table.__pg_columns__.get(f)) is not None
            and col.pg_type in ("json", "jsonb")
        ):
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
