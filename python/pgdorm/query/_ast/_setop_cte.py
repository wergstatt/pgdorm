"""Set operations (`SetOp`), CTEs (`cte`, `recursive_cte`), and `WITH` query wrappers."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Generic, overload

from pgdorm._compat import frozendict
from pgdorm.enums import SetOpKind
from pgdorm.model import (
    AliasedExpr,
    AnyShape,
    ColBase,
    ExprBase,
    NamedExpr,
    OrderSpec,
    PgType,
    QueryBuildError,
    ShapeAlias,
    ShapeInfo,
    ShapeMeta,
    Table,
    TypeTable,
    is_concrete_shape,
)
from pgdorm.query._ast._proj_infer import (
    ProjectedEntry,
    clean_explicit_cte_names,
    explicit_col_map,
    infer_returning_nullability,
    infer_select_nullability,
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
    _pg_types_compatible,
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


def _combine_setop_null(op: SetOpKind, ln: bool | None, rn: bool | None) -> bool | None:
    if op in (SetOpKind.EXCEPT, SetOpKind.EXCEPT_ALL):
        return ln
    if op in (SetOpKind.INTERSECT, SetOpKind.INTERSECT_ALL):
        if ln is False or rn is False:
            return False
        return True if (ln is True and rn is True) else None
    if ln is True or rn is True:
        return True
    return False if (ln is False and rn is False) else None


def infer_query_nullability(query: Executable[object]) -> list[bool | None]:
    """Return ordered `bool | None` nullability flags for a query's projection."""
    if (sel := as_select_like(query)) is not None:
        return infer_select_nullability(sel)
    if isinstance(query, SetOp):
        left_n = infer_query_nullability(query.left)
        right_n = infer_query_nullability(query.right)
        if len(left_n) != len(right_n):
            return [None] * len(left_n)
        return [
            _combine_setop_null(query.op, ln, rn) for ln, rn in zip(left_n, right_n, strict=True)
        ]
    if isinstance(query, (WithQuery, WriteWithQuery)):
        return infer_query_nullability(query.query)
    if isinstance(query, Returning):
        return infer_returning_nullability(type(query.stmt).__name__, query.returning_items)
    return []


def _explicit_projected_meta_with_nulls(
    raw: list[ProjectedEntry],
    nulls_list: list[bool | None],
    explicit_names: Sequence[str],
) -> tuple[frozendict[str, str], frozendict[str, ColBase], frozendict[str, bool | None]]:
    cleaned = clean_explicit_cte_names(explicit_names)
    if raw and len(cleaned) != len(raw):
        raise QueryBuildError(
            f"CTE declares {len(cleaned)} explicit column(s) but query projects {len(raw)}"
        )
    if not raw:
        return (
            frozendict((c, "text") for c in cleaned),
            frozendict(),
            frozendict((c, None) for c in cleaned),
        )
    triples = [
        (c, raw[i][1], raw[i][2], nulls_list[i] if i < len(nulls_list) else None)
        for i, c in enumerate(cleaned)
    ]
    return (
        frozendict((c, pg_t) for c, pg_t, _, _ in triples),
        frozendict((c, col) for c, _, col, _ in triples if col is not None),
        frozendict((c, is_n) for c, _, _, is_n in triples),
    )


def infer_projected_meta_with_nulls(
    query: Executable[object], *, explicit_names: Sequence[str] = ()
) -> tuple[frozendict[str, str], frozendict[str, ColBase], frozendict[str, bool | None]]:
    """Infer `({col_name: pg_type}, {col_name: ColBase}, {col_name: nullable})` for a query."""
    raw = _raw_projected_entries(query)
    nulls_list = infer_query_nullability(query)
    if explicit_names:
        return _explicit_projected_meta_with_nulls(raw, nulls_list, explicit_names)
    out: dict[str, str] = {}
    defs_out: dict[str, ColBase] = {}
    nulls_out: dict[str, bool | None] = {}
    for idx, (cname, pg_t, col) in enumerate(raw):
        if cname is None:
            continue
        if cname in out:
            raise QueryBuildError(f"CTE/LATERAL projection has duplicate column name {cname!r}")
        out[cname] = pg_t
        if col is not None:
            defs_out[cname] = col
        nulls_out[cname] = nulls_list[idx] if idx < len(nulls_list) else None
    return frozendict(out), frozendict(defs_out), frozendict(nulls_out)


def infer_projected_meta(
    query: Executable[object], *, explicit_names: Sequence[str] = ()
) -> tuple[frozendict[str, str], frozendict[str, ColBase]]:
    """Infer `({col_name: pg_type}, {col_name: ColBase})` for a CTE or LATERAL query body."""
    proj, defs, _ = infer_projected_meta_with_nulls(query, explicit_names=explicit_names)
    return proj, defs


def _check_shape_col_match(
    col: ColBase,
    proj_cols: frozendict[str, str],
    proj_nulls: frozendict[str, bool | None],
) -> str | None:
    cname = col.name
    if cname not in proj_cols:
        return f"{cname}: {col.pg_type}, but the query returns no such column"
    actual_pg = proj_cols[cname]
    actual_norm = PgType.parse(actual_pg).canonical
    exp_norm = PgType.parse(col.pg_type).canonical
    if not _pg_types_compatible(actual_norm, exp_norm):
        return f"{cname}: {col.pg_type}, but the query returns {actual_pg}"
    if not col.nullable and proj_nulls.get(cname) is True:
        return f"{cname}: declared non-nullable Col, but the query can return NULL (use | None)"
    return None


def validate_shape_against_query(
    shape: AnyShape,
    query: Executable[object],
    *,
    source_label: str,
) -> ShapeInfo:
    """Validate that `shape`'s column names, PG types, and nullability match `query`."""
    if not is_concrete_shape(shape):
        raise QueryBuildError(
            f"{source_label} expects a concrete pgd.Shape subclass or alias, got {shape!r}"
        )
    s_info = ShapeInfo.of(shape)
    cls_label = s_info.shape_cls.__name__ if s_info.shape_cls is not None else s_info.name
    raw = _raw_projected_entries(query)
    proj_cols, _, proj_nulls = infer_projected_meta_with_nulls(query)
    problems = [
        f"column #{idx + 1} ({pg_t}) has no name (add .alias(...))"
        for idx, (cname, pg_t, _) in enumerate(raw)
        if cname is None
    ]
    for cname in s_info.column_order:
        err = _check_shape_col_match(s_info.columns[cname], proj_cols, proj_nulls)
        if err is not None:
            problems.append(err)
    for qname, qpg in proj_cols.items():
        if qname not in s_info.columns:
            problems.append(f"{qname}: returned by query ({qpg}), but not declared on {cls_label}")
    if problems:
        raise QueryBuildError(
            f"{cls_label} does not match {source_label} {s_info.name!r}: {'; '.join(problems)}"
        )
    return s_info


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


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, eq=False, match_args=False)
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
        specs = normalize_order_items(items, label="order_by(...)")
        out_names = {n for n, _, _ in raw_projected_entries(self.left) if n is not None}
        for spec in specs:
            expr = spec.expr
            if isinstance(expr, (AliasedExpr, ColBase, NamedExpr)):
                if out_names and expr.name not in out_names:
                    raise QueryBuildError(
                        f"ORDER BY column {expr.name!r} is not in the result columns of "
                        f"{self.op.value.upper()} ({sorted(out_names)}); "
                        "give the expression an .alias(...) in the first query"
                    )
            else:
                raise QueryBuildError(
                    f"ORDER BY on a {self.op.value.upper()} result must reference a projected "
                    "column or aliased expression; add .alias('...') in the first query and "
                    "pass that aliased expression to .order_by(...)"
                )
        return replace(self, order_by_specs=(*self.order_by_specs, *specs))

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


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, eq=False, match_args=False)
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


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, eq=False, match_args=False)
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
    name: str | AnyShape,
    query: ReadQuery[object],
    *,
    columns: Sequence[str] = (),
    materialized: bool | None = None,
) -> Cte: ...


@overload
def cte(
    name: str | AnyShape,
    query: Executable[object],
    *,
    columns: Sequence[str] = (),
    materialized: bool | None = None,
) -> WriteCte: ...


def _resolve_cte_name_and_shape(
    name: object, columns: Sequence[str], *, fn_name: str
) -> tuple[str, tuple[str, ...], AnyShape | None]:
    col_names = tuple(columns)
    if isinstance(name, (ShapeMeta, ShapeAlias)):
        if not is_concrete_shape(name):
            raise QueryBuildError(
                f"{fn_name}() expects a concrete pgd.Shape subclass or alias, got {name!r}"
            )
        if col_names:
            raise QueryBuildError(
                f"{fn_name}() with a pgd.Shape cannot specify columns=; "
                "declare columns on the Shape class"
            )
        return ShapeInfo.of(name).name, (), name
    if not isinstance(name, str) or not name.strip():
        raise QueryBuildError(f"{fn_name}() requires a non-empty CTE name or pgd.Shape")
    return name.strip(), col_names, None


def _shape_cte_meta(
    s_info: ShapeInfo,
) -> tuple[frozendict[str, str], frozendict[str, ColBase], frozendict[str, bool | None]]:
    return (
        frozendict((c, col.pg_type) for c, col in s_info.columns.items()),
        frozendict(s_info.columns),
        frozendict((c, col.nullable) for c, col in s_info.columns.items()),
    )


def cte(
    name: str | AnyShape,
    query: Executable[object],
    *,
    columns: Sequence[str] = (),
    materialized: bool | None = None,
) -> Cte | WriteCte:
    """Define a named or `pgd.Shape`-typed read CTE or writable data-modifying CTE."""
    clean, col_names, shape = _resolve_cte_name_and_shape(name, columns, fn_name="cte")
    if isinstance(query, (WithQuery, WriteWithQuery)):
        raise QueryBuildError("cte() does not support nesting a WithQuery directly")
    if isinstance(query, ReadQuery):
        if shape is not None:
            s_info = validate_shape_against_query(shape, query, source_label="CTE")
            proj, col_defs, proj_nulls = _shape_cte_meta(s_info)
        else:
            proj, col_defs, proj_nulls = infer_projected_meta_with_nulls(
                query, explicit_names=col_names
            )
        return Cte(
            name=clean,
            query=query,
            columns=col_names,
            materialized=materialized,
            shape=shape,
            _projected_cols=proj,
            _projected_col_defs=col_defs,
            _projected_nulls=proj_nulls,
        )
    if isinstance(query, Executable):
        if not isinstance(query, Returning) or not query.returning_items:
            raise QueryBuildError(
                f"Writable CTE '{clean}' must include a non-empty .returning(...) clause"
            )
        if shape is not None:
            s_info = validate_shape_against_query(shape, query, source_label="CTE")
            proj, col_defs, proj_nulls = _shape_cte_meta(s_info)
        else:
            proj, col_defs, proj_nulls = infer_projected_meta_with_nulls(
                query, explicit_names=col_names
            )
        return WriteCte(
            name=clean,
            query=query,
            columns=col_names,
            shape=shape,
            _projected_cols=proj,
            _projected_col_defs=col_defs,
            _projected_nulls=proj_nulls,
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
    name: str | AnyShape,
    base: ReadQuery[object],
    step: Callable[[CteRef], ReadQuery[object]],
    *,
    columns: Sequence[str] = (),
    union_all: bool = True,
    search: SearchClause | None = None,
    cycle: CycleClause | None = None,
) -> RecursiveCte:
    """Define a `WITH RECURSIVE` CTE with optional PG 14+ `SEARCH` and `CYCLE` clauses."""
    clean, col_names, shape = _resolve_cte_name_and_shape(name, columns, fn_name="recursive_cte")
    if shape is not None:
        s_info = validate_shape_against_query(shape, base, source_label="recursive CTE base")
        base_proj, base_col_defs, base_nulls = _shape_cte_meta(s_info)
    else:
        base_proj, base_col_defs, base_nulls = infer_projected_meta_with_nulls(
            base, explicit_names=col_names
        )
    proj = _validate_rec_search_cycle(base_proj, search, cycle)
    ref = CteRef(
        name=clean,
        shape=shape,
        _projected_cols=base_proj,
        _projected_col_defs=base_col_defs,
        _projected_nulls=base_nulls,
    )
    step_q = step(ref)
    if not isinstance(step_q, ReadQuery):
        raise TypeError(
            f"recursive_cte() step must return a ReadQuery, got {type(step_q).__name__}"
        )
    if shape is not None:
        validate_shape_against_query(shape, step_q, source_label="recursive CTE step")
    return RecursiveCte(
        name=clean,
        base=base,
        step=step_q,
        columns=col_names,
        union_all=union_all,
        search=search,
        cycle=cycle,
        shape=shape,
        _projected_cols=frozendict(proj),
        _projected_col_defs=base_col_defs,
        _projected_nulls=base_nulls,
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
    op_tag = query.op_tag
    timeout_ms = query.timeout_ms
    unprobeable_ack_reason = query.unprobeable_ack_reason
    if not isinstance(query, ReadQuery) or has_write_cte:
        return WriteWithQuery(
            ctes=tuple(ctes),
            query=query,
            op_tag=op_tag,
            timeout_ms=timeout_ms,
            unprobeable_ack_reason=unprobeable_ack_reason,
        )
    return WithQuery(
        ctes=tuple(ctes),
        query=query,
        op_tag=op_tag,
        timeout_ms=timeout_ms,
        unprobeable_ack_reason=unprobeable_ack_reason,
    )
