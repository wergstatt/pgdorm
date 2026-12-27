"""Set operations (`SetOp`), CTEs (`cte`, `recursive_cte`), and `WITH` query wrappers."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Self

from pgdorm._compat import frozendict
from pgdorm.enums import SetOpKind
from pgdorm.model import (
    AliasedExpr,
    ColBase,
    ExprBase,
    NamedExpr,
    OrderSpec,
    QueryBuildError,
)
from pgdorm.query._ast._select_helpers import normalize_order_items
from pgdorm.query._ast._sources import (
    Cte,
    CteRef,
    Executable,
    FuncSource,
    ReadQuery,
    RecursiveCte,
    UnnestSource,
    WriteCte,
    is_concrete_table,
    unwrap_table_cls,
)
from pgdorm.query._clauses import (
    CycleClause,
    MergeActionRef,
    NewRef,
    OldRef,
    SearchClause,
    validate_into_model_cls,
    validate_non_negative_bigint,
    validate_reason,
    validate_timeout_ms,
    wrap_flat_into_target,
)


def _explicit_col_map(items: Sequence[object]) -> dict[str, ColBase | None]:
    out: dict[str, ColBase | None] = {}
    for item in items:
        if isinstance(item, ColBase):
            out[item.name] = item
        elif isinstance(item, AliasedExpr):
            out[item.name] = item._col_ref if isinstance(item._col_ref, ColBase) else None
        elif isinstance(item, NamedExpr):
            out[item.name] = None
    return out


def _is_select_like(query: object) -> bool:
    return hasattr(query, "explicit_columns") and hasattr(query, "source")


def _col_map_for_into(query: object) -> dict[str, ColBase | None]:
    if _is_select_like(query):
        explicit: Sequence[object] = getattr(query, "explicit_columns", ())
        if explicit:
            return _explicit_col_map(explicit)
        src = getattr(query, "source", None)
        if src is not None and is_concrete_table(src):
            return dict(getattr(unwrap_table_cls(src), "__pg_columns__", {}))
        return {}
    if isinstance(query, SetOp):
        return _col_map_for_into(query.left)
    if isinstance(query, (WithQuery, WriteWithQuery)):
        return _col_map_for_into(query.query)
    return {}


def infer_projected_types(query: object) -> tuple[str, ...]:
    """Return ordered PG type strings for a query's projection (allows duplicate col names)."""
    return tuple(pg_t for _, pg_t in _raw_projected_pairs(query))


def _clean_explicit_cte_names(explicit_names: Sequence[str]) -> list[str]:
    cleaned: list[str] = []
    seen_exp: set[str] = set()
    for cname in explicit_names:
        if not isinstance(cname, str) or not cname.strip():
            raise QueryBuildError(f"CTE columns= has empty/whitespace column name {cname!r}")
        c = cname.strip()
        if c in seen_exp:
            raise QueryBuildError(f"CTE columns= contains duplicate column name {c!r}")
        seen_exp.add(c)
        cleaned.append(c)
    return cleaned


def infer_projected_cols(
    query: object, *, explicit_names: Sequence[str] = ()
) -> frozendict[str, str]:
    """Infer `{col_name: pg_type}` for a CTE or LATERAL query body."""
    raw = _raw_projected_pairs(query)
    if explicit_names:
        cleaned = _clean_explicit_cte_names(explicit_names)
        if raw and len(cleaned) != len(raw):
            raise QueryBuildError(
                f"CTE declares {len(cleaned)} explicit column(s) but query projects {len(raw)}"
            )
        if raw:
            return frozendict((cname, pg_t) for cname, (_, pg_t) in zip(cleaned, raw, strict=True))
        return frozendict((cname, "text") for cname in cleaned)
    out: dict[str, str] = {}
    for cname, pg_t in raw:
        if cname is None:
            continue
        if cname in out:
            raise QueryBuildError(f"CTE/LATERAL projection has duplicate column name {cname!r}")
        out[cname] = pg_t
    return frozendict(out)


def _raw_projected_pairs(query: object) -> list[tuple[str | None, str]]:
    if _is_select_like(query):
        return _select_projected_pairs(query)
    if isinstance(query, SetOp):
        return _raw_projected_pairs(query.left)
    if isinstance(query, (WithQuery, WriteWithQuery)):
        return _raw_projected_pairs(query.query)
    ret_items: Sequence[object] = getattr(query, "returning_items", ())
    if ret_items:
        return _returning_projected_pairs(ret_items)
    return []


def _select_projected_pairs(sel: object) -> list[tuple[str | None, str]]:
    explicit: Sequence[object] = getattr(sel, "explicit_columns", ())
    if explicit:
        return [_item_name_and_type(item) for item in explicit]
    src = getattr(sel, "source", None)
    if src is None:
        return []
    return _source_projected_pairs(src)


def _source_projected_pairs(src: object) -> list[tuple[str | None, str]]:
    if is_concrete_table(src):
        tbl = unwrap_table_cls(src)
        pairs = [(cname, col.pg_type) for cname, col in getattr(tbl, "__pg_columns__", {}).items()]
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


def _returning_projected_pairs(items: Sequence[object]) -> list[tuple[str | None, str]]:
    out: list[tuple[str | None, str]] = []
    for item in items:
        if is_concrete_table(item):
            tbl = unwrap_table_cls(item)
            for cname, col in getattr(tbl, "__pg_columns__", {}).items():
                out.append((cname, col.pg_type))
            if getattr(tbl, "__pg_optimistic_lock__", False) and not any(
                c == "xmin" for c, _ in out
            ):
                out.append(("xmin", "xid"))
        else:
            out.append(_item_name_and_type(item))
    return out


def _expr_pg_type_or_text(item: AliasedExpr[object] | ExprBase) -> str:
    node_pg = getattr(item.node, "pg_type", None)
    if isinstance(node_pg, str) and node_pg.startswith("custom:"):
        return node_pg
    return getattr(item, "_pg_type", None) or "text"


def _item_name_and_type(item: object) -> tuple[str | None, str]:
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


class _QueryMetaMixin:
    __slots__ = ()

    def tag(self, op_tag: str) -> Self:
        if not isinstance(op_tag, str) or not op_tag.strip():
            raise QueryBuildError("tag() requires a non-empty operation name")
        return replace(self, op_tag=op_tag.strip())  # ty: ignore[invalid-argument-type]

    def timeout(self, duration: float | timedelta) -> Self:
        return replace(self, timeout_ms=validate_timeout_ms(duration))  # ty: ignore[invalid-argument-type]

    def allow_seq_scan(self, *, reason: str) -> Self:
        return replace(
            self,  # ty: ignore[invalid-argument-type]
            allow_seq_scan_reason=validate_reason(reason, exc_type=QueryBuildError),
        )

    def allow_unprobeable(self, *, reason: str) -> Self:
        return replace(
            self,  # ty: ignore[invalid-argument-type]
            unprobeable_ack_reason=validate_reason(reason, exc_type=QueryBuildError),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class SetOp[T](_QueryMetaMixin, ReadQuery[T]):
    """Typed `UNION [ALL]` / `INTERSECT [ALL]` / `EXCEPT [ALL]` query combinator."""

    op: SetOpKind
    left: ReadQuery[object]
    right: ReadQuery[object]
    order_by_specs: tuple[OrderSpec, ...] = ()
    limit_val: int | None = None
    offset_val: int | None = None
    offset_reason: str | None = None
    into_target: object | None = None
    op_tag: str | None = None
    timeout_ms: int | None = None
    allow_seq_scan_reason: str | None = None
    unprobeable_ack_reason: str | None = None

    def union(self, other: ReadQuery[object]) -> SetOp[T]:
        return SetOp(op=SetOpKind.UNION, left=self, right=other)

    def union_all(self, other: ReadQuery[object]) -> SetOp[T]:
        return SetOp(op=SetOpKind.UNION_ALL, left=self, right=other)

    def intersect(self, other: ReadQuery[object]) -> SetOp[T]:
        return SetOp(op=SetOpKind.INTERSECT, left=self, right=other)

    def intersect_all(self, other: ReadQuery[object]) -> SetOp[T]:
        return SetOp(op=SetOpKind.INTERSECT_ALL, left=self, right=other)

    def except_(self, other: ReadQuery[object]) -> SetOp[T]:
        return SetOp(op=SetOpKind.EXCEPT, left=self, right=other)

    def except_all(self, other: ReadQuery[object]) -> SetOp[T]:
        return SetOp(op=SetOpKind.EXCEPT_ALL, left=self, right=other)

    def order_by(self, *items: OrderSpec | ExprBase) -> SetOp[T]:
        specs = normalize_order_items(items, label="order_by(...)")
        return replace(self, order_by_specs=(*self.order_by_specs, *specs))

    def limit(self, count: int) -> SetOp[T]:
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise QueryBuildError(f"limit() requires a non-negative integer, got {count!r}")
        return replace(self, limit_val=validate_non_negative_bigint(count, label="limit()"))

    def offset(self, count: int, *, reason: str | None = None) -> SetOp[T]:
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise QueryBuildError(f"offset() requires a non-negative integer, got {count!r}")
        off = validate_non_negative_bigint(count, label="offset()")
        clean_reason = (
            validate_reason(reason, exc_type=QueryBuildError) if reason is not None else None
        )
        return replace(self, offset_val=off, offset_reason=clean_reason)

    def into[M](self, model_cls: type[M]) -> SetOp[M]:
        cls = validate_into_model_cls(model_cls)
        col_map = _col_map_for_into(self)
        return replace(self, into_target=wrap_flat_into_target(cls, col_map))  # ty: ignore[invalid-explicit-return]


def union[T](left: ReadQuery[T], right: ReadQuery[T]) -> SetOp[T]:
    return SetOp(op=SetOpKind.UNION, left=left, right=right)


def union_all[T](left: ReadQuery[T], right: ReadQuery[T]) -> SetOp[T]:
    return SetOp(op=SetOpKind.UNION_ALL, left=left, right=right)


def intersect[T](left: ReadQuery[T], right: ReadQuery[T]) -> SetOp[T]:
    return SetOp(op=SetOpKind.INTERSECT, left=left, right=right)


def intersect_all[T](left: ReadQuery[T], right: ReadQuery[T]) -> SetOp[T]:
    return SetOp(op=SetOpKind.INTERSECT_ALL, left=left, right=right)


def except_[T](left: ReadQuery[T], right: ReadQuery[T]) -> SetOp[T]:
    return SetOp(op=SetOpKind.EXCEPT, left=left, right=right)


def except_all[T](left: ReadQuery[T], right: ReadQuery[T]) -> SetOp[T]:
    return SetOp(op=SetOpKind.EXCEPT_ALL, left=left, right=right)


@dataclass(frozen=True, kw_only=True, slots=True)
class WithQuery[T](_QueryMetaMixin, ReadQuery[T]):
    """Read-only `WITH ... SELECT ...` query."""

    ctes: tuple[Cte | WriteCte | RecursiveCte, ...]
    query: ReadQuery[T]
    into_target: object | None = None
    op_tag: str | None = None
    timeout_ms: int | None = None
    allow_seq_scan_reason: str | None = None
    unprobeable_ack_reason: str | None = None

    def into[M](self, model_cls: type[M]) -> WithQuery[M]:
        cls = validate_into_model_cls(model_cls)
        col_map = _col_map_for_into(self.query)
        return replace(self, into_target=wrap_flat_into_target(cls, col_map))  # ty: ignore[invalid-explicit-return]


@dataclass(frozen=True, kw_only=True, slots=True)
class WriteWithQuery[T](_QueryMetaMixin, Executable[T]):
    """Data-modifying `WITH ... INSERT|UPDATE|DELETE|MERGE` or writable-CTE query."""

    ctes: tuple[Cte | WriteCte | RecursiveCte, ...]
    query: Executable[T]
    into_target: object | None = None
    op_tag: str | None = None
    timeout_ms: int | None = None
    allow_seq_scan_reason: str | None = None
    unprobeable_ack_reason: str | None = None

    def into[M](self, model_cls: type[M]) -> WriteWithQuery[M]:
        cls = validate_into_model_cls(model_cls)
        col_map = _col_map_for_into(self.query)
        return replace(self, into_target=wrap_flat_into_target(cls, col_map))  # ty: ignore[invalid-explicit-return]


def cte(
    name: str,
    query: Executable[object],
    *,
    columns: Sequence[str] = (),
    materialized: bool | None = None,
) -> Cte | WriteCte:
    """Define a named read CTE or writable data-modifying CTE (requiring `RETURNING`)."""
    if not isinstance(name, str) or not name.strip():
        raise QueryBuildError("cte() requires a non-empty CTE name")
    clean = name.strip()
    col_names = tuple(columns)
    if isinstance(query, (WithQuery, WriteWithQuery)):
        raise QueryBuildError("cte() does not support nesting a WithQuery directly")
    if isinstance(query, ReadQuery):
        proj = infer_projected_cols(query, explicit_names=col_names)
        return Cte(
            name=clean,
            query=query,
            columns=col_names,
            materialized=materialized,
            _projected_cols=proj,
        )
    if isinstance(query, Executable):
        ret_items = getattr(query, "returning_items", ())
        if not ret_items:
            raise QueryBuildError(
                f"Writable CTE '{clean}' requires a non-empty .returning(...) clause"
            )
        proj = infer_projected_cols(query, explicit_names=col_names)
        return WriteCte(name=clean, query=query, columns=col_names, _projected_cols=proj)
    raise TypeError(
        f"cte() expects a Select, SetOp, or Returning DML query, got {type(query).__name__}"
    )


def _check_clause_cols_in_base(
    base_proj: frozendict[str, str], cols: tuple[object, ...], label: str
) -> None:
    for col in cols:
        cname = col.name if isinstance(col, (ColBase, AliasedExpr, NamedExpr)) else str(col)
        if base_proj and cname not in base_proj:
            raise QueryBuildError(f"{label} column {cname!r} is not projected by base query")


def _check_clause_out_col(proj: dict[str, str], col_name: str, label: str) -> None:
    if col_name in proj:
        raise QueryBuildError(
            f"{label} column {col_name!r} collides with an existing projected column"
        )


def _validate_rec_search_cycle(
    base_proj: frozendict[str, str], search: SearchClause | None, cycle: CycleClause | None
) -> dict[str, str]:
    proj = dict(base_proj)
    if search is not None:
        if not isinstance(search, SearchClause):
            raise TypeError(f"search= expects a SearchClause, got {type(search).__name__}")
        _check_clause_cols_in_base(base_proj, search.by, "SEARCH")  # ty: ignore[invalid-argument-type]
        _check_clause_out_col(proj, search.set_col, "SEARCH")
        proj[search.set_col] = "text"
    if cycle is not None:
        if not isinstance(cycle, CycleClause):
            raise TypeError(f"cycle= expects a CycleClause, got {type(cycle).__name__}")
        _check_clause_cols_in_base(base_proj, cycle.columns, "CYCLE")  # ty: ignore[invalid-argument-type]
        _check_clause_out_col(proj, cycle.set_col, "CYCLE")
        _check_clause_out_col(proj, cycle.using_col, "CYCLE")
        proj[cycle.set_col], proj[cycle.using_col] = "bool", "text[]"
    return proj


def recursive_cte(
    name: str,
    base: ReadQuery[object],
    step: Callable[[CteRef], ReadQuery[object]],
    *,
    columns: Sequence[str] = (),
    union_all: bool = True,
    search: SearchClause | None = None,
    cycle: CycleClause | None = None,
) -> RecursiveCte:
    """Define a `WITH RECURSIVE` CTE with optional PG 14+ `SEARCH` and `CYCLE` clauses."""
    if not isinstance(name, str) or not name.strip():
        raise QueryBuildError("recursive_cte() requires a non-empty CTE name")
    clean = name.strip()
    col_names = tuple(columns)
    base_proj = infer_projected_cols(base, explicit_names=col_names)
    proj = _validate_rec_search_cycle(base_proj, search, cycle)
    ref = CteRef(name=clean, _projected_cols=base_proj)
    step_q = step(ref)
    if not isinstance(step_q, ReadQuery):
        raise TypeError(
            f"recursive_cte() step must return a ReadQuery, got {type(step_q).__name__}"
        )
    return RecursiveCte(
        name=clean,
        base=base,
        step=step_q,
        columns=col_names,
        union_all=union_all,
        search=search,
        cycle=cycle,
        _projected_cols=frozendict(proj),
    )


def with_[T](
    *ctes: Cte | WriteCte | RecursiveCte,
    query: Executable[T],
) -> WithQuery[T] | WriteWithQuery[T]:
    """Attach one or more CTEs to a main SELECT or DML query."""
    if not ctes:
        raise QueryBuildError("with_() requires at least one CTE")
    has_write_cte = any(isinstance(c, WriteCte) for c in ctes)
    if not isinstance(query, ReadQuery) or has_write_cte:
        return WriteWithQuery(ctes=tuple(ctes), query=query)
    return WithQuery(ctes=tuple(ctes), query=query)
