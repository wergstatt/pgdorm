"""Projection column & PostgreSQL type inference helpers for CTEs, SetOps, and `.into(...)`."""

from collections.abc import Sequence
from typing import Protocol, assert_never, runtime_checkable

from pgdorm.model import AliasedExpr, ColBase, ExprBase, NamedExpr, QueryBuildError
from pgdorm.query._ast._sources import (
    Cte,
    CteRef,
    FuncSource,
    RecursiveCte,
    SelectSource,
    UnnestSource,
    WriteCte,
    is_concrete_table,
    unwrap_table_cls,
)
from pgdorm.query._clauses import MergeActionRef, NewRef, OldRef


def item_source_col(item: object) -> ColBase | None:
    """Return the backing `ColBase` for a projection item (column, ref, or CTE/aliased expr)."""
    if isinstance(item, ColBase):
        return item
    if isinstance(item, (OldRef, NewRef)):
        return item.col
    if isinstance(item, ExprBase):
        cur: ExprBase | None = item._source_col
        while cur is not None:
            if isinstance(cur, ColBase):
                return cur
            cur = cur._source_col
    return None


def explicit_col_map(items: Sequence[object]) -> dict[str, ColBase | None]:
    """Map explicit projection column/alias names to their backing `ColBase` (if any)."""
    out: dict[str, ColBase | None] = {}
    for item in items:
        if isinstance(item, (ColBase, NamedExpr)):
            out[item.name] = item_source_col(item)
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


@runtime_checkable
class _HasPgTypeNode(Protocol):
    @property
    def pg_type(self) -> str | None: ...


type ProjectedEntry = tuple[str | None, str, ColBase | None]


def source_projected_entries(src: SelectSource) -> list[ProjectedEntry]:
    """Return `(col_name, pg_type, source_col)` entries for an implicit `FROM <src>` projection."""
    if is_concrete_table(src):
        meta = unwrap_table_cls(src).__pg_meta__
        entries: list[ProjectedEntry] = [
            (cname, col.pg_type, col) for cname, col in meta.columns.items()
        ]
        if meta.optimistic_lock and not any(c == "xmin" for c, _, _ in entries):
            entries.append(("xmin", "xid", None))
        return entries
    if isinstance(src, UnnestSource):
        u_entries: list[ProjectedEntry] = [(c, t, None) for c, t in src.col_types.items()]
        if src.with_ordinality:
            u_entries.append(("ord", "int8", None))
        return u_entries
    if isinstance(src, (Cte, WriteCte, RecursiveCte, CteRef)):
        return [(c, t, src._projected_col_defs.get(c)) for c, t in src._projected_cols.items()]
    if isinstance(src, FuncSource):
        f_entries: list[ProjectedEntry] = [(c, t, None) for c, t in src.column_defs]
        if src.with_ordinality:
            if not f_entries:
                f_entries.append((src.alias_name, "text", None))
            f_entries.append(("ord", "int8", None))
        return f_entries
    assert_never(src)


def returning_projected_entries(items: Sequence[object]) -> list[ProjectedEntry]:
    """Return `(col_name, pg_type, source_col)` entries for a DML `RETURNING ...` projection."""
    out: list[ProjectedEntry] = []
    for item in items:
        if is_concrete_table(item):
            meta = unwrap_table_cls(item).__pg_meta__
            out.extend((c, col.pg_type, col) for c, col in meta.columns.items())
            if meta.optimistic_lock and not any(c == "xmin" for c, _, _ in out):
                out.append(("xmin", "xid", None))
        else:
            out.append(item_projected_entry(item))
    return out


def _expr_pg_type_or_text(item: AliasedExpr[object] | ExprBase) -> str:
    node = item.node
    if (
        isinstance(node, _HasPgTypeNode)
        and isinstance(node.pg_type, str)
        and node.pg_type.startswith("custom:")
    ):
        return node.pg_type
    return item._pg_type or "text"


def item_projected_entry(item: object) -> ProjectedEntry:
    """Return `(output_name | None, pg_type, source_col)` for a single projection expression."""
    if isinstance(item, ColBase):
        return (item.name, item.pg_type, item)
    if isinstance(item, NamedExpr):
        pg_t = (
            _expr_pg_type_or_text(item)
            if isinstance(item, AliasedExpr)
            else (item._pg_type or "text")
        )
        return (item.name, pg_t, item_source_col(item))
    if isinstance(item, (OldRef, NewRef, MergeActionRef)):
        return (item.name, item._pg_type, None if isinstance(item, MergeActionRef) else item.col)
    if isinstance(item, ExprBase):
        return (None, _expr_pg_type_or_text(item), None)
    return (None, "text", None)  # pragma: no cover  # defensive: unknown projection item fallback
