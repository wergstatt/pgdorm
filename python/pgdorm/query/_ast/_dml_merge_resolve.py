from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, assert_never

from pgdorm._pgdorm import RustExpr
from pgdorm.model import (
    AnyTable,
    Assign,
    ColBase,
    Expr,
    ExprBase,
    NamedExprBase,
    QueryBuildError,
    Table,
    unwrap_table_alias,
)
from pgdorm.query._ast._select import AllTableCols, QueryRow, Select, SelectedCols, TableSource
from pgdorm.query._clauses import (
    CteTarget,
    CurrvalRef,
    SelectedExprs,
    check_writable_target,
    col_belongs_to_table,
    is_col_omitted,
    validate_writable_columns,
)

type MergeAssignValue = ColBase | ExprBase | CurrvalRef

type MergeCompiledValue = str | ExprBase | RustExpr | CurrvalRef


type MergeClauseKind = Literal["matched", "not_matched", "not_matched_by_source"]


@dataclass(frozen=True, kw_only=True, slots=True)
class MergeClause:
    kind: MergeClauseKind
    action: Literal["update", "insert", "delete", "do_nothing"]
    condition: Expr[bool] | None = None
    pairs: tuple[tuple[str, MergeCompiledValue], ...] = ()


_MERGE_MATCHED_DELETE = MergeClause(kind="matched", action="delete")
_MERGE_MATCHED_DO_NOTHING = MergeClause(kind="matched", action="do_nothing")
_MERGE_NOT_MATCHED_DO_NOTHING = MergeClause(kind="not_matched", action="do_nothing")
_MERGE_NOT_MATCHED_BY_SOURCE_DELETE = MergeClause(kind="not_matched_by_source", action="delete")
_MERGE_NOT_MATCHED_BY_SOURCE_DO_NOTHING = MergeClause(
    kind="not_matched_by_source", action="do_nothing"
)


@dataclass(frozen=True, kw_only=True, slots=True)
class MergeUnnestSource:
    table: type[Table]
    rows: tuple[Table, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class MergeSelectSource:
    stmt: Select[QueryRow]


@dataclass(frozen=True, kw_only=True, slots=True)
class MergeCteSource:
    cte: CteTarget


type MergeSourceSpec = type[Table] | MergeUnnestSource | MergeSelectSource | MergeCteSource


def _merge_source_cte_name(source: MergeSourceSpec | None) -> str | None:
    return source.cte.name if isinstance(source, MergeCteSource) else None


def _merge_source_table_for_returning(source: MergeSourceSpec | None) -> AnyTable | None:
    match source:
        case MergeUnnestSource(table=src_tbl):
            return src_tbl
        case MergeSelectSource(stmt=sub_sel) if isinstance(sub_sel._source, TableSource):
            return unwrap_table_alias(sub_sel._source.table)[0]
        case type() as src_tbl:
            return src_tbl
        case _:
            return None


def _merge_compiled_val(val: MergeAssignValue, cte_name: str | None) -> MergeCompiledValue:
    if isinstance(val, ColBase):
        return val.name
    if (
        cte_name is not None
        and isinstance(val, NamedExprBase)
        and val._alias is None
        and val._func is None
        and val._col_ref is not None
        and val._col_ref[0] == cte_name
    ):
        return val._col_ref[1]
    return val


def _collect_merge_col_map(
    table: type[Table],
    assignments: Sequence[Assign],
    kwargs: dict[str, MergeAssignValue],
    clause: str,
    *,
    require_non_empty: bool = True,
) -> dict[str, MergeAssignValue]:
    merged: dict[str, MergeAssignValue] = {}
    for item in assignments:
        col = item.column
        if not col_belongs_to_table(table, col):
            msg = f"Column {col.owner.__name__}.{col.name} does not belong to {table.__name__}"
            raise QueryBuildError(f"{msg} in Merge.{clause}")
        if not isinstance(item.value, (ColBase, ExprBase, CurrvalRef)):
            raise QueryBuildError(
                f"Merge.{clause} requires a source column or SQL Expr on the right-hand side of "
                f"{col.owner.__name__}.{col.name}.to(...)"
            )
        merged[col.name] = item.value
    for k, v in kwargs.items():
        if not isinstance(v, (ColBase, ExprBase, CurrvalRef)):
            raise QueryBuildError(
                f"Merge.{clause} requires a source column or SQL Expr for {k!r}, "
                f"got {type(v).__name__}"
            )
        merged[k] = v
    if require_non_empty and not merged:
        raise QueryBuildError(f"Merge.{clause} requires at least one column mapping")
    validate_writable_columns(
        table,
        merged,
        f"Merge.{clause}",
        allow_created_stamp=(clause == "when_not_matched_insert"),
        allow_immutable=(clause == "when_not_matched_insert"),
    )
    return merged


def _table_source_cols(src: AnyTable, target: type[Table]) -> dict[str, str | None]:
    self_merge = unwrap_table_alias(src)[0] is target
    return {
        name: c.pg_type
        for name in src.__pg_column_order__
        if (c := src.__pg_columns__[name]).generated is None
        and not (self_merge and (c.identity or c.server_managed))
    }


def _collect_projected(
    items: Sequence[tuple[str | None, str | None]], clause: str
) -> dict[str, str | None]:
    cols: dict[str, str | None] = {}
    for name, pg_ty in items:
        if name is None:
            raise QueryBuildError(
                f"Merge.{clause}(by_name=True) requires .alias(...) on projected expressions"
            )
        if name in cols:
            raise QueryBuildError(f"Duplicate source column {name!r} in Merge.{clause}")
        cols[name] = pg_ty
    return cols


def _resolve_source_cols(
    source: MergeSourceSpec, target: type[Table], clause: str
) -> dict[str, str | None]:
    match source:
        case MergeUnnestSource(table=src_tbl, rows=rows):
            return {
                name: c.pg_type
                for col_idx, name in enumerate(src_tbl.__pg_column_order__)
                if (c := src_tbl.__pg_columns__[name]).generated is None
                and not all(is_col_omitted(r, col_idx, c, getattr(r, c.slot_name)) for r in rows)
            }
        case MergeSelectSource(stmt=sub_sel):
            match sub_sel._projection:
                case AllTableCols():
                    if not isinstance(sub_sel._source, TableSource):
                        raise QueryBuildError(
                            f"Merge.{clause}(by_name=True) needs .columns(...) on CTE/scalar Select"
                        )
                    return _table_source_cols(sub_sel._source.table, target)
                case SelectedCols(cols=pcols, pg_types=ptypes):
                    return _collect_projected(
                        [(n, ty) for (_, n), ty in zip(pcols, ptypes, strict=True)], clause
                    )
                case SelectedExprs(meta=meta):
                    return _collect_projected(meta, clause)
                case _:
                    assert_never(sub_sel._projection)
        case MergeCteSource(cte=cte_tgt):
            proj: dict[str, str | None] | None = getattr(cte_tgt, "_projected_cols", None)
            if not proj:
                raise QueryBuildError(
                    f"Merge.{clause}(by_name=True) requires CTE {cte_tgt.name!r} "
                    "to project named columns"
                )
            return dict(proj)
        case src_tbl:
            return _table_source_cols(src_tbl, target)


def _check_auto_target(
    target: type[Table], name: str, src_ty: str | None, skip_cols: set[str], clause: str
) -> bool:
    tcol = target.__pg_columns__.get(name)
    if (
        tcol is not None
        and clause == "when_matched_update"
        and (
            name in skip_cols
            or tcol.primary_key
            or tcol.identity
            or tcol.server_managed
            or tcol.immutable
        )
    ):
        return False
    check_writable_target(target, name, src_ty, f"Merge.{clause}")
    return True


def _merge_source_table(source: MergeSourceSpec | None) -> type[Table] | None:
    if isinstance(source, MergeUnnestSource):
        return source.table
    if isinstance(source, type):
        return source
    return None


def _validate_merge_on_target_col(target: type[Table], col: ColBase, *, label: str) -> None:
    if target.__pg_columns__.get(col.name) is not col:
        raise QueryBuildError(
            f"Merge.on(...) {label} {col.owner.__name__}.{col.name} does not belong to "
            f"{target.__name__}"
        )


def _validate_merge_on_key(
    target: type[Table],
    source: MergeSourceSpec | None,
    key: ColBase | tuple[ColBase, ColBase | NamedExprBase],
) -> tuple[str, str]:
    src_tbl = _merge_source_table(source)
    match key:
        case ColBase():
            _validate_merge_on_target_col(target, key, label="column")
            if src_tbl is not None and key.name not in src_tbl.__pg_columns__:
                raise QueryBuildError(
                    f"Merge.on(...) column {key.name!r} does not exist on source table "
                    f"{src_tbl.__name__}; pass a (TargetCol, SourceCol) pair"
                )
            if (
                isinstance(source, MergeCteSource)
                and (proj := getattr(source.cte, "_projected_cols", None))
                and key.name not in proj
            ):
                raise QueryBuildError(
                    f"Merge.on(...) column {key.name!r} is not projected by CTE "
                    f"{source.cte.name!r}; pass a (TargetCol, cte[col]) pair"
                )
            return (key.name, key.name)
        case (ColBase() as left, ColBase() as right):
            _validate_merge_on_target_col(target, left, label="left column")
            if src_tbl is not None and src_tbl.__pg_columns__.get(right.name) is not right:
                raise QueryBuildError(
                    f"Merge.on(...) right column {right.owner.__name__}.{right.name} does not "
                    f"belong to source table {src_tbl.__name__}"
                )
            return (left.name, right.name)
        case (ColBase() as left, NamedExprBase() as right):
            _validate_merge_on_target_col(target, left, label="left column")
            cte_name = _merge_source_cte_name(source)
            if (
                right._col_ref is None
                or src_tbl is not None
                or (cte_name is not None and right._col_ref[0] != cte_name)
            ):
                raise QueryBuildError(
                    f"Merge.on(...) right column {right.name!r} does not belong to source CTE "
                    f"{cte_name!r}"
                )
            return (left.name, right._col_ref[1])
        case _:
            raise QueryBuildError(
                f"Merge.on(...) expects Col or (TargetCol, SourceCol) pairs, got "
                f"{type(key).__name__}; use .on(Target.col) or .on((Target.col, Source.col))"
            )
