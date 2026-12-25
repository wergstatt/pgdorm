import dataclasses
import typing
from collections.abc import Sequence
from dataclasses import replace

from pgdorm._pgdorm import RustExpr
from pgdorm.enums import JoinKind
from pgdorm.model import ColBase, ExprBase, QueryBuildError
from pgdorm.query._clauses._into_nested import (
    _bind_collection_field,
    _build_node,
    _IntoWalkState,
    has_nested_fields,
)
from pgdorm.query._clauses._into_targets import (
    _BoundSource,
    _is_kw_only,
    _is_optional_hint,
    _PlanField,
    _PlanLeaf,
    _PlanNode,
    _unwrap_collection,
    resolve_field_post,
)
from pgdorm.query._clauses._joins import (
    CrossJoin,
    IncludeSpec,
    JoinSpec,
    OnExprJoin,
    OnJoin,
    TableSource,
    UsingJoin,
)
from pgdorm.query._clauses._projection import SelectedCols, SelectedExprs


def resolve_into(
    model: type[object],
    fields: tuple[str, ...],
    source: TableSource,
    joins: tuple[JoinSpec, ...],
    field_getter: typing.Callable[[type[object]], tuple[str, ...]],
) -> tuple[tuple[tuple[str | None, str], ...], tuple[str | None, ...], type[object]]:
    projected, pg_types, _, target, _ = resolve_select_into(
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
    tuple[ColBase | None, ...],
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
        col_descs: tuple[ColBase | None, ...] = tuple(tbl.__pg_columns__[f] for f in fields)
        return projected, pg_types, col_descs, model, includes
    projected, pg_types, carrier, updated_includes = resolve_nested_into(
        model, fields, source, joins, includes, field_getter
    )
    return projected, pg_types, (), carrier, updated_includes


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
    columnar_map: dict[str, bool] = {}
    state = _IntoWalkState(
        root=root,
        joined=joined,
        includes=includes,
        narrowed_includes=narrowed,
        columnar_includes=columnar_map,
        leaf_cols=[],
        leaf_pg_types=[],
        field_getter=field_getter,
    )
    plan = _build_node(model, fields, root, state, nullable=False, parent_nullable=False)
    carrier: type[object] = type(f"_NestedInto_{model.__name__}", (), {"__pg_nested_plan__": plan})
    updated_includes = tuple(
        replace(
            inc,
            projected_cols=narrowed[inc.lat_alias],
            columnar=columnar_map.get(inc.lat_alias, False),
        )
        if inc.lat_alias in narrowed
        else inc
        for inc in includes
    )
    return tuple(state.leaf_cols), tuple(state.leaf_pg_types), carrier, updated_includes


def _index_projected_items(
    projected_items: Sequence[tuple[str | None, ColBase | None]],
) -> dict[str, tuple[int, ColBase | None]]:
    proj_map: dict[str, tuple[int, ColBase | None]] = {}
    for idx, (name, col_desc) in enumerate(projected_items):
        if name is None:
            raise QueryBuildError(
                "Select.columns(...).include(...).into(...) requires .alias(...) "
                "on projected expressions"
            )
        if name in proj_map:
            raise QueryBuildError(
                f"Duplicate projected column name {name!r} before .into(...); "
                "add .alias(...) to disambiguate"
            )
        proj_map[name] = (idx, col_desc)
    return proj_map


def _check_projected_into_parity(
    model: type[object],
    fields: tuple[str, ...],
    proj_map: dict[str, tuple[int, ColBase | None]],
    includes: tuple[IncludeSpec, ...],
    *,
    extra_dto_fields: list[str],
    used_projected: set[str],
    used_includes: set[str],
) -> None:
    if extra_dto_fields:
        raise QueryBuildError(
            f"Row model {model.__name__} field(s) {extra_dto_fields} do not match any "
            f"projected column or .include(...) (projected: {list(proj_map)}, "
            f"includes: {[inc.name for inc in includes]})"
        )
    if missing_proj := [name for name in proj_map if name not in used_projected]:
        raise QueryBuildError(
            f"Projected column(s) {missing_proj} are not present on row model "
            f"{model.__name__} (fields: {list(fields)})"
        )
    if missing_inc := [inc.name for inc in includes if inc.lat_alias not in used_includes]:
        raise QueryBuildError(
            f"Select.include(...) alias(es) {missing_inc} have no matching collection field "
            f"on row model {model.__name__} (fields: {list(fields)})"
        )


def _bind_projected_scalar(
    model: type[object],
    fname: str,
    ann: object,
    coll: tuple[type[object], bool, bool] | None,
    hit: tuple[int, ColBase | None],
    includes: tuple[IncludeSpec, ...],
) -> _PlanField:
    if coll is not None and any(
        fname in (inc.name, inc.child.table.__pg_table__) for inc in includes
    ):
        raise QueryBuildError(
            f"Row model {model.__name__} field {fname!r} collides between "
            ".columns(...) and .include(...)"
        )
    col_idx, col_desc = hit
    post = resolve_field_post(col_desc, ann, label=f"{model.__name__}.{fname}")
    leaf: _PlanLeaf = (col_idx, *post) if post is not None else col_idx
    return (fname, leaf)


def resolve_projected_into(
    model: type[object],
    fields: tuple[str, ...],
    source: TableSource,
    includes: tuple[IncludeSpec, ...],
    projected_items: Sequence[tuple[str | None, ColBase | None]],
    field_getter: typing.Callable[[type[object]], tuple[str, ...]],
) -> tuple[tuple[tuple[str, str, str], ...], type[object], tuple[IncludeSpec, ...]]:
    proj_map = _index_projected_items(projected_items)
    base_count = len(projected_items)
    root = _BoundSource(
        table=source.table,
        qualifier=source.alias or source.table.__pg_table__,
        alias=source.alias,
        nullable=False,
    )
    narrowed: dict[str, tuple[str, ...]] = {}
    columnar_map: dict[str, bool] = {}
    state = _IntoWalkState(
        root=root,
        joined=(),
        includes=includes,
        narrowed_includes=narrowed,
        columnar_includes=columnar_map,
        leaf_cols=[(None, "")] * base_count,
        leaf_pg_types=[None] * base_count,
        field_getter=field_getter,
    )
    hints = typing.get_type_hints(model, include_extras=True)
    used_projected: set[str] = set()
    used_includes: set[str] = set()
    extra_dto_fields: list[str] = []
    plan_fields: list[_PlanField] = []
    for fname in fields:
        ann = hints.get(fname)
        coll = _unwrap_collection(ann)
        if coll is not None and fname not in proj_map:
            field_spec = _bind_collection_field(
                model, fname, coll[0], is_tuple=coll[1], is_table=coll[2], state=state
            )
            lat_alias = state.leaf_cols[-1][0]
            assert lat_alias is not None
            used_includes.add(lat_alias)
            plan_fields.append(field_spec)
        elif (hit := proj_map.get(fname)) is not None:
            used_projected.add(fname)
            plan_fields.append(_bind_projected_scalar(model, fname, ann, coll, hit, includes))
        else:
            extra_dto_fields.append(fname)
    _check_projected_into_parity(
        model,
        fields,
        proj_map,
        includes,
        extra_dto_fields=extra_dto_fields,
        used_projected=used_projected,
        used_includes=used_includes,
    )
    plan: _PlanNode = (
        model,
        False,
        _is_kw_only(model),
        0,
        len(state.leaf_cols),
        tuple(plan_fields),
    )
    carrier: type[object] = type(f"_NestedInto_{model.__name__}", (), {"__pg_nested_plan__": plan})
    appended_cols = tuple(
        (qual, cname, pg_ty or "jsonb")
        for (qual, cname), pg_ty in zip(
            state.leaf_cols[base_count:], state.leaf_pg_types[base_count:], strict=True
        )
        if qual is not None
    )
    updated_includes = tuple(
        replace(
            inc,
            projected_cols=narrowed[inc.lat_alias],
            columnar=columnar_map.get(inc.lat_alias, False),
        )
        if inc.lat_alias in narrowed
        else inc
        for inc in includes
    )
    return appended_cols, carrier, updated_includes


def _arg_is_guaranteed_non_null(
    arg: RustExpr,
    nullable_quals: set[str],
    non_null_cols: dict[str, frozenset[str]],
) -> bool:
    if arg.is_non_null_const():
        return True
    if arg.referenced_functions():
        return False
    tbls = arg.referenced_tables()
    cols = arg.referenced_columns()
    return (
        len(tbls) == 1
        and tbls[0] not in nullable_quals
        and len(cols) == 1
        and cols[0] in non_null_cols.get(tbls[0], ())
    )


def _expr_touches_outer_null(
    item: ColBase | ExprBase,
    nullable_quals: set[str],
    non_null_cols: dict[str, frozenset[str]],
) -> str | None:
    if isinstance(item, ColBase):
        return item.qualifier if item.qualifier in nullable_quals else None
    ref_tables = [t for t in item._rust.referenced_tables() if t in nullable_quals]
    if not ref_tables:
        return None
    if item._func is not None:
        fn = item._func.name.rsplit(".", 1)[-1].lower()
        if fn == "count":
            return None
        if fn == "coalesce" and any(
            _arg_is_guaranteed_non_null(a, nullable_quals, non_null_cols) for a in item._func.args
        ):
            return None
    return ref_tables[0]


def _raise_outer_null_err(model: type[object], field: str, qualifier: str) -> typing.NoReturn:
    raise QueryBuildError(
        f"Field {field!r} on {model.__name__} projects from outer-joined table "
        f"{qualifier!r} and must be typed as optional (| None) or wrapped in pg.coalesce(...)"
    )


def _check_selected_cols_outer(
    model: type[object],
    projection: SelectedCols,
    nullable_quals: set[str],
    hints: dict[str, object],
) -> None:
    for (qual, cname), col_desc in zip(projection.cols, projection.col_descs, strict=True):
        eff_q = qual or (col_desc.qualifier if col_desc is not None else None)
        if eff_q in nullable_quals and cname in hints and not _is_optional_hint(hints[cname]):
            _raise_outer_null_err(model, cname, eff_q)


def _check_selected_exprs_outer(
    model: type[object],
    projection: SelectedExprs,
    nullable_quals: set[str],
    non_null_cols: dict[str, frozenset[str]],
    hints: dict[str, object],
) -> None:
    for (out_name, _), item in zip(projection.meta, projection.raw_items, strict=True):
        if out_name is None or out_name not in hints or _is_optional_hint(hints[out_name]):
            continue
        if (outer_q := _expr_touches_outer_null(item, nullable_quals, non_null_cols)) is not None:
            _raise_outer_null_err(model, out_name, outer_q)


def validate_projected_outer_nullability(
    model: type[object],
    source: TableSource,
    joins: tuple[JoinSpec, ...],
    projection: SelectedCols | SelectedExprs,
) -> None:
    """Reject non-optional DTO fields from outer-joined tables in `.columns(...).into(...)`."""
    if not joins:
        return
    root, joined = _bind_join_sources(source, joins)
    all_sources = (root, *joined)
    nullable_quals = {s.qualifier for s in all_sources if s.nullable}
    if not nullable_quals:
        return
    hints = typing.get_type_hints(model, include_extras=True)
    if isinstance(projection, SelectedCols):
        _check_selected_cols_outer(model, projection, nullable_quals, hints)
        return
    non_null_cols = {
        s.qualifier: frozenset(n for n, c in s.table.__pg_columns__.items() if not c.nullable)
        for s in all_sources
        if not s.nullable
    }
    _check_selected_exprs_outer(model, projection, nullable_quals, non_null_cols, hints)


def resolve_select_except(
    source: object,
    cols: tuple[ColBase, ...],
) -> tuple[tuple[tuple[str | None, str], ...], tuple[str | None, ...], tuple[ColBase | None, ...]]:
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
    col_descs: tuple[ColBase | None, ...] = tuple(tbl.__pg_columns__[name] for name in remaining)
    return projected, pg_types, col_descs
