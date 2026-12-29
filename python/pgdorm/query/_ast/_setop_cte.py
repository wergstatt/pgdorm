"""Set operations (`SetOp`), CTEs (`cte`, `recursive_cte`), and `WITH` query wrappers."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Generic, overload

from pgdorm._compat import frozendict
from pgdorm.enums import SetOpKind
from pgdorm.model import (
    AliasedExpr,
    ColBase,
    ExprBase,
    NamedExpr,
    OrderSpec,
    QueryBuildError,
    Table,
    TypeTable,
)
from pgdorm.query._ast._proj_infer import (
    ProjectedEntry,
    clean_explicit_cte_names,
    explicit_col_map,
    item_projected_entry,
    returning_projected_entries,
    source_projected_entries,
)
from pgdorm.query._ast._returning import Returning
from pgdorm.query._ast._select_helpers import normalize_order_items
from pgdorm.query._ast._sources import (
    Cte,
    CteRef,
    Executable,
    ReadQuery,
    RecursiveCte,
    SelectLike,
    StmtChildren,
    WriteCte,
    _SeqScanMixin,
    _T_co,
    as_select_like,
    is_concrete_table,
    retype_replace,
    unwrap_table_cls,
)
from pgdorm.query._clauses import (
    CycleClause,
    SearchClause,
    validate_into_model_cls,
    validate_limit_args,
    validate_non_negative_bigint,
    validate_reason,
    wrap_flat_into_target,
)


def _select_col_map_for_into(sel: SelectLike) -> dict[str, ColBase | None]:
    if sel.explicit_columns:
        return explicit_col_map(sel.explicit_columns)
    if sel.source is not None and is_concrete_table(sel.source):
        return dict(unwrap_table_cls(sel.source).__pg_meta__.columns)
    if isinstance(sel.source, (Cte, WriteCte, RecursiveCte, CteRef)):
        return dict(sel.source._projected_col_defs)
    return {}


def _col_map_for_into(query: Executable[object]) -> dict[str, ColBase | None]:
    if (sel := as_select_like(query)) is not None:
        return _select_col_map_for_into(sel)
    if isinstance(query, SetOp):
        return _col_map_for_into(query.left)
    if isinstance(query, (WithQuery, WriteWithQuery)):
        return _col_map_for_into(query.query)
    return {}


def infer_projected_types(query: Executable[object]) -> tuple[str, ...]:
    """Return ordered PG type strings for a query's projection (allows duplicate col names)."""
    return tuple(pg_t for _, pg_t, _ in _raw_projected_entries(query))


def infer_projected_meta(
    query: Executable[object], *, explicit_names: Sequence[str] = ()
) -> tuple[frozendict[str, str], frozendict[str, ColBase]]:
    """Infer `({col_name: pg_type}, {col_name: ColBase})` for a CTE or LATERAL query body."""
    raw = _raw_projected_entries(query)
    if explicit_names:
        cleaned = clean_explicit_cte_names(explicit_names)
        if raw and len(cleaned) != len(raw):
            raise QueryBuildError(
                f"CTE declares {len(cleaned)} explicit column(s) but query projects {len(raw)}"
            )
        if not raw:
            return frozendict((c, "text") for c in cleaned), frozendict()
        pairs = list(zip(cleaned, raw, strict=True))
        return (
            frozendict((c, pg_t) for c, (_, pg_t, _) in pairs),
            frozendict((c, col) for c, (_, _, col) in pairs if col is not None),
        )
    out, defs_out = {}, {}
    for cname, pg_t, col in raw:
        if cname is None:
            continue
        if cname in out:
            raise QueryBuildError(f"CTE/LATERAL projection has duplicate column name {cname!r}")
        out[cname] = pg_t
        if col is not None:
            defs_out[cname] = col
    return frozendict(out), frozendict(defs_out)


def infer_projected_cols(
    query: Executable[object], *, explicit_names: Sequence[str] = ()
) -> frozendict[str, str]:
    """Infer `{col_name: pg_type}` for a CTE or LATERAL query body."""
    return infer_projected_meta(query, explicit_names=explicit_names)[0]


def raw_projected_entries(query: Executable[object]) -> list[ProjectedEntry]:
    """Return ordered `(output_name | None, pg_type, source_col)` entries for a query."""
    if (sel := as_select_like(query)) is not None:
        if sel.explicit_columns:
            return [item_projected_entry(item) for item in sel.explicit_columns]
        return source_projected_entries(sel.source) if sel.source is not None else []
    if isinstance(query, SetOp):
        return raw_projected_entries(query.left)
    if isinstance(query, (WithQuery, WriteWithQuery)):
        return raw_projected_entries(query.query)
    if isinstance(query, Returning) and query.returning_items:
        return returning_projected_entries(query.returning_items)
    return []


_raw_projected_entries = raw_projected_entries


def _whole_table_cls_of(q: ReadQuery[object]) -> type[Table | TypeTable] | None:
    cur: ReadQuery[object] = q
    while isinstance(cur, WithQuery):
        cur = cur.query
    if isinstance(cur, SetOp):
        return _whole_table_cls_of(cur.left)
    if (
        (sel := as_select_like(cur)) is not None
        and not sel.explicit_columns
        and sel.source is not None
        and is_concrete_table(sel.source)
    ):
        return unwrap_table_cls(sel.source)
    return None


def _validate_whole_table_set_op(left: ReadQuery[object], right: ReadQuery[object]) -> None:
    l_tbl = _whole_table_cls_of(left)
    r_tbl = _whole_table_cls_of(right)
    if l_tbl is None or r_tbl is None or l_tbl is r_tbl:
        return
    l_meta, r_meta = l_tbl.__pg_meta__, r_tbl.__pg_meta__
    l_cols, r_cols = list(l_meta.columns.keys()), list(r_meta.columns.keys())
    l_pk, r_pk = set(l_meta.pk_order), set(r_meta.pk_order)
    if len(l_cols) != len(r_cols) or any(
        lc != rc and not (lc in l_pk and rc in r_pk) for lc, rc in zip(l_cols, r_cols, strict=True)
    ):
        raise QueryBuildError(
            f"Set operation between whole tables {l_tbl.__name__} and {r_tbl.__name__} "
            f"has mismatched column order ({l_cols} vs {r_cols}); "
            "pass .columns(...) explicitly on both arms"
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class SetOp(_SeqScanMixin, ReadQuery[_T_co], Generic[_T_co]):  # noqa: UP046
    """Typed `UNION [ALL]` / `INTERSECT [ALL]` / `EXCEPT [ALL]` query combinator."""

    op: SetOpKind
    left: ReadQuery[object]
    right: ReadQuery[object]
    order_by_specs: tuple[OrderSpec, ...] = ()
    limit_val: int | None = None
    limit_unordered_reason: str | None = None
    offset_val: int | None = None
    offset_reason: str | None = None
    into_target: object | None = None
    op_tag: str | None = None
    timeout_ms: int | None = None
    allow_seq_scan_reason: str | None = None
    unprobeable_ack_reason: str | None = None

    def __post_init__(self) -> None:
        _validate_whole_table_set_op(self.left, self.right)

    def children(self) -> StmtChildren:
        return StmtChildren(stmts=(self.left, self.right), exprs=self.order_by_specs)

    def union(self, other: ReadQuery[object]) -> SetOp[_T_co]:
        return SetOp(op=SetOpKind.UNION, left=self, right=other)

    def union_all(self, other: ReadQuery[object]) -> SetOp[_T_co]:
        return SetOp(op=SetOpKind.UNION_ALL, left=self, right=other)

    def intersect(self, other: ReadQuery[object]) -> SetOp[_T_co]:
        return SetOp(op=SetOpKind.INTERSECT, left=self, right=other)

    def intersect_all(self, other: ReadQuery[object]) -> SetOp[_T_co]:
        return SetOp(op=SetOpKind.INTERSECT_ALL, left=self, right=other)

    def except_(self, other: ReadQuery[object]) -> SetOp[_T_co]:
        return SetOp(op=SetOpKind.EXCEPT, left=self, right=other)

    def except_all(self, other: ReadQuery[object]) -> SetOp[_T_co]:
        return SetOp(op=SetOpKind.EXCEPT_ALL, left=self, right=other)

    def order_by(self, *items: OrderSpec | ExprBase) -> SetOp[_T_co]:
        return replace(
            self,
            order_by_specs=(
                *self.order_by_specs,
                *normalize_order_items(items, label="order_by(...)"),
            ),
        )

    def limit(
        self,
        count: int,
        *,
        allow_unordered: bool = False,
        reason: str | None = None,
    ) -> SetOp[_T_co]:
        lim, unordered_reason = validate_limit_args(
            count, allow_unordered=allow_unordered, reason=reason
        )
        return replace(self, limit_val=lim, limit_unordered_reason=unordered_reason)

    def offset(self, count: int, *, reason: str | None = None) -> SetOp[_T_co]:
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise QueryBuildError(f"offset() requires a non-negative integer, got {count!r}")
        off = validate_non_negative_bigint(count, label="offset()")
        clean = validate_reason(reason, exc_type=QueryBuildError) if reason is not None else None
        return replace(self, offset_val=off, offset_reason=clean)

    def into[M](self, model_cls: type[M]) -> SetOp[M]:
        cls = validate_into_model_cls(model_cls)
        return retype_replace(self, into_target=wrap_flat_into_target(cls, _col_map_for_into(self)))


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
class WithQuery(_SeqScanMixin, ReadQuery[_T_co], Generic[_T_co]):  # noqa: UP046
    """Read-only `WITH ... SELECT ...` query."""

    ctes: tuple[Cte | WriteCte | RecursiveCte, ...]
    query: ReadQuery[_T_co]
    into_target: object | None = None
    op_tag: str | None = None
    timeout_ms: int | None = None
    allow_seq_scan_reason: str | None = None
    unprobeable_ack_reason: str | None = None

    def children(self) -> StmtChildren:
        return StmtChildren(sources=self.ctes, stmts=(self.query,))

    def into[M](self, model_cls: type[M]) -> WithQuery[M]:
        cls = validate_into_model_cls(model_cls)
        col_map = _col_map_for_into(self.query)
        return retype_replace(self, into_target=wrap_flat_into_target(cls, col_map))


@dataclass(frozen=True, kw_only=True, slots=True)
class WriteWithQuery(_SeqScanMixin, Executable[_T_co], Generic[_T_co]):  # noqa: UP046
    """Data-modifying `WITH ... INSERT|UPDATE|DELETE|MERGE` or writable-CTE query."""

    ctes: tuple[Cte | WriteCte | RecursiveCte, ...]
    query: Executable[_T_co]
    into_target: object | None = None
    op_tag: str | None = None
    timeout_ms: int | None = None
    allow_seq_scan_reason: str | None = None
    unprobeable_ack_reason: str | None = None

    def children(self) -> StmtChildren:
        return StmtChildren(sources=self.ctes, stmts=(self.query,))

    def into[M](self, model_cls: type[M]) -> WriteWithQuery[M]:
        cls = validate_into_model_cls(model_cls)
        col_map = _col_map_for_into(self.query)
        return retype_replace(self, into_target=wrap_flat_into_target(cls, col_map))


@overload
def cte(
    name: str,
    query: ReadQuery[object],
    *,
    columns: Sequence[str] = (),
    materialized: bool | None = None,
) -> Cte: ...


@overload
def cte(
    name: str,
    query: Executable[object],
    *,
    columns: Sequence[str] = (),
    materialized: bool | None = None,
) -> WriteCte: ...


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
        proj, col_defs = infer_projected_meta(query, explicit_names=col_names)
        return Cte(
            name=clean,
            query=query,
            columns=col_names,
            materialized=materialized,
            _projected_cols=proj,
            _projected_col_defs=col_defs,
        )
    if isinstance(query, Executable):
        if not isinstance(query, Returning) or not query.returning_items:
            raise QueryBuildError(
                f"Writable CTE '{clean}' must include a non-empty .returning(...) clause"
            )
        proj, col_defs = infer_projected_meta(query, explicit_names=col_names)
        return WriteCte(
            name=clean,
            query=query,
            columns=col_names,
            _projected_cols=proj,
            _projected_col_defs=col_defs,
        )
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
        assert isinstance(search.by, tuple)
        _check_clause_cols_in_base(base_proj, search.by, "SEARCH")
        _check_clause_out_col(proj, search.set_col, "SEARCH")
        proj[search.set_col] = "text"
    if cycle is not None:
        if not isinstance(cycle, CycleClause):
            raise TypeError(f"cycle= expects a CycleClause, got {type(cycle).__name__}")
        assert isinstance(cycle.columns, tuple)
        _check_clause_cols_in_base(base_proj, cycle.columns, "CYCLE")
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
    base_proj, base_col_defs = infer_projected_meta(base, explicit_names=col_names)
    proj = _validate_rec_search_cycle(base_proj, search, cycle)
    ref = CteRef(name=clean, _projected_cols=base_proj, _projected_col_defs=base_col_defs)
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
        _projected_col_defs=base_col_defs,
    )


@overload
def with_[T](*ctes: Cte | RecursiveCte, query: ReadQuery[T]) -> WithQuery[T]: ...


@overload
def with_[T](*ctes: Cte | WriteCte | RecursiveCte, query: Executable[T]) -> WriteWithQuery[T]: ...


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
