"""Projection column & PostgreSQL type inference helpers for CTEs, SetOps, and `.into(...)`."""

from collections.abc import Sequence

from pgdorm.model import AliasedExpr, ColBase, ExprBase, NamedExpr, QueryBuildError
from pgdorm.query._ast._sources import (
    Cte,
    CteRef,
    FuncSource,
    RecursiveCte,
    UnnestSource,
    WriteCte,
    is_concrete_table,
    unwrap_table_cls,
)
from pgdorm.query._clauses import MergeActionRef, NewRef, OldRef


def explicit_col_map(items: Sequence[object]) -> dict[str, ColBase | None]:
    """Map explicit projection column/alias names to their backing `ColBase` (if any)."""
    out: dict[str, ColBase | None] = {}
    for item in items:
        if isinstance(item, ColBase):
            out[item.name] = item
        elif isinstance(item, AliasedExpr):
            out[item.name] = item._col_ref if isinstance(item._col_ref, ColBase) else None
        elif isinstance(item, NamedExpr):
            out[item.name] = None
    return out


def clean_explicit_cte_names(explicit_names: Sequence[str]) -> list[str]:
    """Validate and deduplicate explicit CTE `columns=(...)` names."""
    cleaned: list[str] = []
    seen: set[str] = set()
    for cname in explicit_names:
        if not isinstance(cname, str) or not cname.strip():
            raise QueryBuildError(f"CTE columns= has empty/whitespace column name {cname!r}")
        c = cname.strip()
        if c in seen:
            raise QueryBuildError(f"CTE columns= contains duplicate column name {c!r}")
        seen.add(c)
        cleaned.append(c)
    return cleaned


def source_projected_pairs(src: object) -> list[tuple[str | None, str]]:
    """Return `(col_name, pg_type)` pairs for an implicit `FROM <src>` projection."""
    if is_concrete_table(src):
        tbl = unwrap_table_cls(src)
        pairs: list[tuple[str | None, str]] = [
            (cname, col.pg_type) for cname, col in getattr(tbl, "__pg_columns__", {}).items()
        ]
        if getattr(tbl, "__pg_optimistic_lock__", False) and not any(c == "xmin" for c, _ in pairs):
            pairs.append(("xmin", "xid"))
        return pairs
    if isinstance(src, UnnestSource):
        u_pairs: list[tuple[str | None, str]] = list(src.col_types.items())
        if src.with_ordinality:
            u_pairs.append(("ord", "int8"))
        return u_pairs
    if isinstance(src, (Cte, WriteCte, RecursiveCte, CteRef)):
        return list(src._projected_cols.items())
    if isinstance(src, FuncSource):
        return list(src.column_defs)
    return []


def returning_projected_pairs(items: Sequence[object]) -> list[tuple[str | None, str]]:
    """Return `(col_name, pg_type)` pairs for a DML `RETURNING ...` projection."""
    out: list[tuple[str | None, str]] = []
    for item in items:
        if is_concrete_table(item):
            tbl = unwrap_table_cls(item)
            out.extend((c, col.pg_type) for c, col in getattr(tbl, "__pg_columns__", {}).items())
            if getattr(tbl, "__pg_optimistic_lock__", False) and not any(
                c == "xmin" for c, _ in out
            ):
                out.append(("xmin", "xid"))
        else:
            out.append(item_name_and_type(item))
    return out


def _expr_pg_type_or_text(item: AliasedExpr[object] | ExprBase) -> str:
    node_pg = getattr(item.node, "pg_type", None)
    if isinstance(node_pg, str) and node_pg.startswith("custom:"):
        return node_pg
    return getattr(item, "_pg_type", None) or "text"


def item_name_and_type(item: object) -> tuple[str | None, str]:
    """Return `(output_name | None, pg_type)` for a single projection expression."""
    if isinstance(item, ColBase):
        return (item.name, item.pg_type)
    if isinstance(item, AliasedExpr):
        return (item.name, _expr_pg_type_or_text(item))
    if isinstance(item, NamedExpr):
        return (item.name, getattr(item, "_pg_type", None) or "text")
    if isinstance(item, (OldRef, NewRef, MergeActionRef)):
        return (item.name, item._pg_type)
    if isinstance(item, ExprBase):
        return (None, _expr_pg_type_or_text(item))
    return (None, "text")
