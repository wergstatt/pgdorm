"""NOT NULL, range-column, and unprobeable metadata extraction for SQL coverage."""

from collections.abc import Sequence

from pgdorm.model import AnyTable, Table
from pgdorm.query._ast import (
    Cte,
    Delete,
    Insert,
    InsertFromSelect,
    InsertMany,
    Merge,
    MergeCteSource,
    MergeSelectSource,
    MergeUnnestSource,
    Select,
    SetOpBase,
    Update,
    WithQuery,
    WriteCte,
    WriteWithQuery,
)
from pgdorm.query._clauses import (
    AsofLateralSpec,
    CteSource,
    CteTarget,
    Executable,
    FuncSource,
    LateralSource,
    NearestLateralSpec,
    Returning,
    TableSource,
    UnnestSource,
)
from pgdorm.query._compile._compile_cov_nulls import (
    _record_cte_not_null,
    _record_table_not_null,
    _SchemaColAcc,
    table_not_null_cols,
    table_range_cols,
)
from pgdorm.query._compile._compile_ctes import (
    walk_expr_subqueries,
    walk_select_subqueries,
)

__all__ = [
    "extract_coverage_cols",
    "extract_coverage_meta",
    "extract_not_null_cols",
    "extract_unprobeable_ack_reason",
    "table_not_null_cols",
    "table_range_cols",
]


def _collect_cte_not_null(cte_obj: Cte | WriteCte, out: _SchemaColAcc, seen: set[int]) -> None:
    if id(cte_obj) in seen:
        return
    seen.add(id(cte_obj))
    _collect_stmt_not_null(cte_obj.base, out, seen)
    if isinstance(cte_obj, Cte):
        if cte_obj.recursive_step is not None:
            _collect_stmt_not_null(cte_obj.recursive_step[1], out, seen)
        _record_cte_not_null(cte_obj, out)


def _collect_source_not_null(src: object, out: _SchemaColAcc, seen: set[int]) -> None:
    match src:
        case TableSource(table=tbl, alias=alias):
            _record_table_not_null(out, tbl, alias=alias)
        case CteSource(target=Cte() as cte_obj):
            _collect_cte_not_null(cte_obj, out, seen)
        case LateralSource(subquery=Select() as sub):
            _collect_select_not_null(sub, out, seen)
        case LateralSource(subquery=AsofLateralSpec(target=tgt) | NearestLateralSpec(target=tgt)):
            _record_table_not_null(out, tgt.table, alias=tgt.alias)
        case FuncSource(func_expr=fe):
            walk_expr_subqueries(fe, lambda sub: _collect_select_not_null(sub, out, seen))


def _collect_select_not_null(node: Select[object], out: _SchemaColAcc, seen: set[int]) -> None:
    _collect_source_not_null(node._source, out, seen)
    for j in node._joins:
        _collect_source_not_null(j.target, out, seen)
    for sj in node._semi_joins:
        _record_table_not_null(out, sj.target.table, alias=sj.target.alias)
    for inc in node._includes:
        _record_table_not_null(out, inc.child.table, alias=inc.child.alias)
        if inc.through is not None:
            _record_table_not_null(out, inc.through.table, alias=inc.through.alias)
    walk_select_subqueries(
        node,
        lambda sub: _collect_select_not_null(sub, out, seen),
        lambda sub: _collect_stmt_not_null(sub, out, seen),
    )


def _collect_dml_sources_not_null(
    srcs: Sequence[AnyTable | CteTarget | UnnestSource], out: _SchemaColAcc, seen: set[int]
) -> None:
    for src in srcs:
        if isinstance(src, Cte):
            _collect_cte_not_null(src, out, seen)
        elif hasattr(src, "__pg_table__"):
            # typing-boundary: __pg_table__ sentinel narrows Table or TableAlias to AnyTable
            _record_table_not_null(out, src)  # ty: ignore[invalid-argument-type]


def _collect_merge_not_null(node: Merge[Table, Table], out: _SchemaColAcc, seen: set[int]) -> None:
    _record_table_not_null(out, node._table)
    src = node._source
    if isinstance(src, MergeUnnestSource):
        _record_table_not_null(out, src.table)
    elif isinstance(src, MergeSelectSource):
        _collect_select_not_null(src.stmt, out, seen)
    elif isinstance(src, MergeCteSource):
        if isinstance(src.cte, (Cte, WriteCte)):
            _collect_cte_not_null(src.cte, out, seen)
    elif src is not None:
        _record_table_not_null(out, src)


def _collect_stmt_not_null(node: object, out: _SchemaColAcc, seen: set[int]) -> None:
    match node:
        case Returning(_stmt=inner):
            _collect_stmt_not_null(inner, out, seen)
        case Select():
            _collect_select_not_null(node, out, seen)
        case SetOpBase(_left=left, _right=right):
            _collect_stmt_not_null(left, out, seen)
            _collect_stmt_not_null(right, out, seen)
        case WithQuery(_ctes=ctes, _main=main) | WriteWithQuery(_ctes=ctes, _main=main):
            for c in ctes:
                _collect_cte_not_null(c, out, seen)
            _collect_stmt_not_null(main, out, seen)
        case Insert(_table=tbl) | InsertMany(_table=tbl):
            _record_table_not_null(out, tbl)
        case InsertFromSelect(_table=tbl, _source=src):
            _record_table_not_null(out, tbl)
            _collect_stmt_not_null(src, out, seen)
        case (
            Update(_table=tbl, _from_tables=srcs, _filter=flt)
            | Delete(_table=tbl, _using_tables=srcs, _filter=flt)
        ):
            _record_table_not_null(out, tbl)
            _collect_dml_sources_not_null(srcs, out, seen)
            walk_expr_subqueries(flt, lambda sub: _collect_select_not_null(sub, out, seen))
        case Merge():
            _collect_merge_not_null(node, out, seen)
        case _:
            return


def extract_coverage_meta(
    stmt: Executable[object],
) -> tuple[
    tuple[tuple[str, tuple[str, ...]], ...],
    tuple[tuple[str, tuple[str, ...]], ...],
    dict[str, type[Table]],
]:
    """Lazily collect `(not_null_cols, range_cols, tables_by_key)` for SQL coverage."""
    inner: object = getattr(stmt, "_cov_stmt", stmt)
    acc = _SchemaColAcc()
    _collect_stmt_not_null(inner, acc, set())
    return tuple(acc.not_null.items()), tuple(acc.ranges.items()), acc.tables


def extract_coverage_cols(
    stmt: Executable[object],
) -> tuple[
    tuple[tuple[str, tuple[str, ...]], ...],
    tuple[tuple[str, tuple[str, ...]], ...],
]:
    """Lazily collect `(not_null_cols, range_cols)` table mappings for SQL coverage."""
    not_null, ranges, _ = extract_coverage_meta(stmt)
    return not_null, ranges


def extract_not_null_cols(stmt: Executable[object]) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Lazily collect `(table_or_alias, not_null_cols)` pairs with PK columns first."""
    not_null, _ = extract_coverage_cols(stmt)
    return not_null


def extract_unprobeable_ack_reason(stmt: Executable[object] | None) -> str | None:
    """Return the trimmed `.allow_unprobeable(reason=...)` annotation on `stmt`, if any."""
    if stmt is None:
        return None
    inner: object = getattr(stmt, "_cov_stmt", stmt)
    if isinstance(inner, Returning):
        inner = inner._stmt
    reason: str | None = getattr(inner, "_allow_unprobeable_reason", None)
    return reason
