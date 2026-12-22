"""Statement compilation coordinator, hydration targets, and wire result formats."""

from typing import assert_never

from pgdorm.model import (
    AnyTable,
    ColBase,
    Table,
)
from pgdorm.query._ast import (
    Delete,
    Insert,
    InsertFromSelect,
    InsertMany,
    Merge,
    Select,
    SetOpBase,
    Truncate,
    Update,
    WithQuery,
    WriteWithQuery,
    exprs_projected_col_pairs,
    select_tables_map,
)
from pgdorm.query._clauses import (
    AllTableCols,
    Executable,
    Returning,
    ReturningRefBase,
    SelectedCols,
    SelectedExprs,
    TableSource,
    _ReturningMixin,
    _TaggableMixin,
    build_tuple_hydration_target,
    wrap_into_if_flat,
)

_TEXT_RESULT_PG_TYPES: frozenset[str] = frozenset({"tsvector", "tsquery", "jsonpath", "regconfig"})

_SENTINEL = object()

type HydrationTarget = type[object] | None

_DML_CLASSES = (Insert, InsertFromSelect, InsertMany, Update, Delete, Merge)


def _same_hydration_target(left: HydrationTarget, right: HydrationTarget) -> bool:
    if left is None or right is None:
        return False
    if left == right:
        return True
    for attr in ("__pg_tuple_post__", "__pg_into_plan__"):
        lv = getattr(left, attr, None)
        if lv is not None and lv == getattr(right, attr, None):
            return True
    return False


def _select_projected_col_pairs(stmt: Select[object]) -> list[tuple[str | None, ColBase | None]]:
    tbl = stmt._source.table if isinstance(stmt._source, TableSource) else None
    match stmt._projection:
        case AllTableCols():
            return (
                [(n, tbl.__pg_columns__[n]) for n in tbl.__pg_column_order__]
                if tbl is not None
                else []
            )
        case SelectedCols(cols=sel_cols, col_descs=descs):
            return [(cname, col) for (_, cname), col in zip(sel_cols, descs, strict=True)]
        case SelectedExprs() as proj:
            return exprs_projected_col_pairs(stmt._source, stmt._joins, tbl, proj)
        case _:
            assert_never(stmt._projection)


def _returning_col_name(ref: ReturningRefBase) -> str | None:
    if ref.output_alias is not None:
        return ref.output_alias
    if ref.kind == "expr":
        return None
    if ref.kind == "merge_action":
        return "merge_action"
    return ref.column


def _dml_returning_col_pairs(
    stmt: _ReturningMixin[Table],
) -> list[tuple[str | None, ColBase | None]]:
    if not stmt._returning_cols:
        return []
    return [
        (_returning_col_name(ref), col)
        for ref, col in zip(stmt._returning, stmt._returning_cols, strict=True)
    ]


def _stmt_projected_col_pairs(
    target: Executable[object] | _TaggableMixin | SetOpBase,
) -> list[tuple[str | None, ColBase | None]]:
    match target:
        case Returning(_stmt=inner):
            return _stmt_projected_col_pairs(inner)
        case WithQuery(_main=main) | WriteWithQuery(_main=main):
            return _stmt_projected_col_pairs(main)
        case SetOpBase(_left=left):
            return _stmt_projected_col_pairs(left)
        case Select():
            return _select_projected_col_pairs(target)
        case _ if isinstance(target, _DML_CLASSES):
            return _dml_returning_col_pairs(target)
        case _:  # pragma: no cover - unreachable for supported statements
            return []


def _wrap_into_if_flat(
    into_cls: type[object], source_stmt: Executable[object] | _TaggableMixin | SetOpBase
) -> type[object]:
    if hasattr(into_cls, "__pg_nested_plan__"):
        return into_cls
    col_map: dict[str, ColBase | None] = {
        name: col for name, col in _stmt_projected_col_pairs(source_stmt) if name is not None
    }
    return wrap_into_if_flat(into_cls, col_map)


def _tuple_hydration_target(
    target: Executable[object] | _TaggableMixin | SetOpBase,
) -> HydrationTarget:
    pairs = _stmt_projected_col_pairs(target)
    if not pairs:
        return None
    return build_tuple_hydration_target([col for _, col in pairs])


def hydration_target(stmt: Executable[object] | SetOpBase) -> HydrationTarget:
    """Pure function returning the hydration target class or `None`."""
    bound_cls: object = getattr(stmt, "_bound_hydrate_cls", _SENTINEL)
    if bound_cls is None or isinstance(bound_cls, type):
        return bound_cls
    if isinstance(stmt, Returning):
        if stmt._into is not None:
            return _wrap_into_if_flat(stmt._into, stmt._stmt)
        target: Executable[object] | _TaggableMixin | SetOpBase = stmt._stmt
    else:
        target = stmt
    if isinstance(into := getattr(target, "_into", None), type):
        return _wrap_into_if_flat(into, target)
    out: HydrationTarget
    match target:
        case Select(_source=TableSource(table=tbl), _projection=AllTableCols()):
            out = tbl
        case SetOpBase(_left=left, _right=right):
            left_h = hydration_target(left)
            out = left_h if _same_hydration_target(left_h, hydration_target(right)) else None
        case WithQuery(_main=main) | WriteWithQuery(_main=main):
            out = hydration_target(main)
        case Select():
            out = _tuple_hydration_target(target)
        case _ if isinstance(target, _DML_CLASSES):
            out = target._table if target._hydrate_table else _tuple_hydration_target(target)
        case Truncate():
            out = None
        case _:
            raise TypeError(f"Unsupported statement type: {type(target).__name__}")
    return out


def _table_all_cols(tbl: AnyTable) -> list[ColBase | None]:
    cols: list[ColBase | None] = [tbl.__pg_columns__[n] for n in tbl.__pg_column_order__]
    if tbl.__pg_optimistic_lock__:
        cols.append(None)
    return cols


def _selected_result_cols(
    stmt: Select[object], tbl: AnyTable, sel_cols: tuple[tuple[str | None, str], ...]
) -> list[ColBase | None]:
    by_tbl = select_tables_map(stmt._source, stmt._joins, tbl)
    return [
        (by_tbl.get(t, tbl) if t is not None else tbl).__pg_columns__.get(cname)
        for t, cname in sel_cols
    ]


def _is_text_result_pg_type(pg_type: str) -> bool:
    return pg_type.startswith("custom:") or pg_type.rstrip("[]") in _TEXT_RESULT_PG_TYPES


def _result_pg_types_for_stmt(
    stmt: Executable[object] | _TaggableMixin | SetOpBase,
) -> list[str | None] | None:
    out: list[str | None] | None
    match stmt:
        case Returning(_stmt=inner):
            out = _result_pg_types_for_stmt(inner)
        case WithQuery(_main=main) | WriteWithQuery(_main=main):
            out = _result_pg_types_for_stmt(main)
        case SetOpBase(_left=left):
            out = _result_pg_types_for_stmt(left)
        case Select(_source=TableSource(table=tbl), _projection=AllTableCols()):
            out = [c.pg_type if c is not None else None for c in _table_all_cols(tbl)]
        case Select(_source=TableSource(table=tbl), _projection=SelectedCols(cols=sel_cols)):
            out = [
                c.pg_type if c is not None else None
                for c in _selected_result_cols(stmt, tbl, sel_cols)
            ]
        case Select(_projection=SelectedCols(pg_types=pg_types)):
            out = list(pg_types)
        case Select(_projection=SelectedExprs(meta=meta)) if meta:
            out = [pg_ty for _, pg_ty in meta]
        case Insert() | InsertFromSelect() | InsertMany() | Update() | Delete() | Merge():
            out = _dml_result_pg_types(stmt)
        case _:
            out = None
    return out


def _dml_result_pg_types[T: Table](stmt: _ReturningMixin[T]) -> list[str | None] | None:
    if stmt._hydrate_table:
        return [c.pg_type if c is not None else None for c in _table_all_cols(stmt._table)]
    if not stmt._returning:
        return None
    cols = stmt._table.__pg_columns__
    return [
        r.pg_type
        if r.kind in ("expr", "source_col")
        else (
            "text"
            if r.kind == "merge_action"
            else (c.pg_type if (c := cols.get(r.column)) is not None else None)
        )
        for r in stmt._returning
    ]


def _result_formats_for_stmt(stmt: Executable[object] | _TaggableMixin) -> list[int] | None:
    pg_types = _result_pg_types_for_stmt(stmt)
    if pg_types is not None and any(t is not None and _is_text_result_pg_type(t) for t in pg_types):
        return [0 if t is not None and _is_text_result_pg_type(t) else 1 for t in pg_types]
    return None
