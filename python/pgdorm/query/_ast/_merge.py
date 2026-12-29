"""Immutable `Merge[T, S]` SQL MERGE AST builder (PostgreSQL 17/18/19)."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, overload

from pgdorm.model import (
    AliasedExpr,
    Assign,
    BoolPredicate,
    ColBase,
    ColNode,
    ExprBase,
    ExprNode,
    LitNode,
    NamedExpr,
    NamedExprBase,
    PgType,
    QueryBuildError,
    Table,
    TableInfo,
    TypeTable,
    UnsetType,
    coerce_bool_predicate,
)
from pgdorm.query._ast._dml import (
    _check_assign_column,
    _check_not_sti_root,
    _check_writable_table,
    _normalize_exclude,
)
from pgdorm.query._ast._returning import _ReturningMixin
from pgdorm.query._ast._setop_cte import infer_projected_cols
from pgdorm.query._ast._sources import (
    AnyCte,
    AnyTableLike,
    Cte,
    CteRef,
    Executable,
    ReadQuery,
    RecursiveCte,
    StmtChildren,
    WriteCte,
    _pg_types_compatible,
    as_select_like,
    is_concrete_table,
    retype_replace,
    unwrap_table_cls,
)
from pgdorm.query._clauses import UnsafeDmlError, validate_reason


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, eq=False, match_args=False)
class MergeWhenClause:
    """Single `WHEN [NOT] MATCHED [BY SOURCE] [AND cond] THEN ...` arm of a `MERGE`."""

    match_kind: str  # "matched" | "not_matched" | "not_matched_by_source"
    action: str  # "update" | "insert" | "delete" | "do_nothing"
    condition: ExprBase | None = None
    assignments: tuple[tuple[str, object], ...] = ()
    by_name: bool = False
    exclude: tuple[str, ...] = ()
    target_ref_keys: frozenset[str] = frozenset()


def check_merge_target_col(
    table: type[Table],
    t_cols: Mapping[str, ColBase],
    col_name: str,
    *,
    context: str,
    is_insert: bool,
) -> None:
    if col_name not in t_cols:
        raise QueryBuildError(f"Unknown target column '{col_name}' on {table.__name__}")
    col = t_cols[col_name]
    if col.generated is not None:
        raise QueryBuildError(f"Cannot write generated column '{col_name}' on {table.__name__}")
    if not is_insert:
        _check_assign_column(table, col_name, context=context, allow_stamps=True)


type MergeSource = AnyTableLike | AnyCte | ReadQuery[object]


def check_merge_value_source(
    value: object,
    *,
    table: type[Table],
    source: MergeSource | None,
    src_cte_name: str | None,
    forbid_source: bool,
    context: str,
) -> None:
    if not forbid_source:
        return
    ctx = context.removeprefix("Merge.")
    if (
        isinstance(value, (NamedExpr, ColBase))
        and src_cte_name is not None
        and isinstance(value.node, ColNode)
        and value.node.table == src_cte_name
        and not (isinstance(value, ColBase) and value.owner is table)
    ):
        raise QueryBuildError(f"{ctx} cannot reference source column '{src_cte_name}.{value.name}'")
    if (
        isinstance(value, ColBase)
        and is_concrete_table(source)
        and value.owner is unwrap_table_cls(source)
        and unwrap_table_cls(source) is not table
    ):
        raise QueryBuildError(f"{ctx} cannot reference source column '{value.name}'")


def _extract_select_proj_entry(item: object) -> tuple[str, str]:
    if isinstance(item, ColBase):
        return item.name, item.pg_type
    if isinstance(item, (AliasedExpr, NamedExpr)):
        return item.name, item._pg_type or "text"
    raise QueryBuildError("Merge Select source expression in .columns(...) requires .alias(...)")


def _validate_select_source_cols(source: ReadQuery[object]) -> dict[str, str]:
    sel = as_select_like(source)
    exp_cols: Sequence[object] = sel.explicit_columns if sel is not None else ()
    src_inner = sel.source if sel is not None else None
    joins = sel.joins if sel is not None else ()
    needs_cols = (
        joins or src_inner is None or isinstance(src_inner, (Cte, WriteCte, RecursiveCte, CteRef))
    )
    if not exp_cols and needs_cols:
        raise QueryBuildError("Merge Select source for by_name=True needs .columns(...)")
    if exp_cols:
        out: dict[str, str] = {}
        for item in exp_cols:
            cname, pg_t = _extract_select_proj_entry(item)
            if cname in out:
                raise QueryBuildError(f"Duplicate source column '{cname}' in Merge Select source")
            out[cname] = pg_t
        return out
    proj = infer_projected_cols(source)
    if not proj:
        raise QueryBuildError("Merge Select source for by_name=True needs .columns(...)")
    return dict(proj)


def resolve_merge_source_col_types(
    source: MergeSource | None,
    source_rows: tuple[object, ...],
    source_row_type: type[object] | None,
) -> dict[str, str]:
    if source is None and not source_rows:
        raise QueryBuildError("Merge by_name=True requires .using(...) or .using_rows(...) first")
    if isinstance(source, (Cte, WriteCte, RecursiveCte, CteRef)):
        if not source._projected_cols:
            raise QueryBuildError(
                f"CTE '{source.name}' must project named columns for by_name=True in Merge"
            )
        return dict(source._projected_cols)
    if is_concrete_table(source):
        return {c: col.pg_type for c, col in unwrap_table_cls(source).__pg_meta__.columns.items()}
    if isinstance(source, ReadQuery):
        return _validate_select_source_cols(source)
    if source_row_type is not None and is_concrete_table(source_row_type):
        return {c: col.pg_type for c, col in TableInfo.of(source_row_type).columns.items()}
    return {}


def _check_one_merge_col_type(
    table: type[Table],
    t_cols: Mapping[str, ColBase],
    cname: str,
    s_pg: str,
    *,
    is_table_source: bool,
) -> None:
    t_col = t_cols.get(cname)
    if t_col is None or t_col.generated is not None:
        if is_table_source:
            return
        raise QueryBuildError(
            f"Source column '{cname}' does not match a writable column on {table.__name__}"
        )
    if t_col.identity:
        return
    a = PgType.parse(t_col.pg_type).canonical
    b = PgType.parse(s_pg).canonical
    if not _pg_types_compatible(a, b):
        raise QueryBuildError(
            f"Incompatible column type for Merge by_name on '{cname}': "
            f"target {t_col.pg_type!r} vs source {s_pg!r}"
        )


def validate_merge_by_name_types(
    table: type[Table],
    src_types: Mapping[str, str],
    *,
    exclude: set[str] | frozenset[str] = frozenset(),
    is_table_source: bool = False,
) -> None:
    t_cols = table.__pg_meta__.columns
    for cname, s_pg in src_types.items():
        if cname not in exclude:
            _check_one_merge_col_type(table, t_cols, cname, s_pg, is_table_source=is_table_source)


def _extract_merge_source_col_name(s_col: object, src_cte: AnyCte | None) -> str:
    if isinstance(s_col, NamedExpr):
        tbl_ref = s_col.node.table if isinstance(s_col.node, ColNode) else None
        if src_cte is None or tbl_ref != src_cte.name:
            raise QueryBuildError(f"Column '{tbl_ref}.{s_col.name}' does not belong to source CTE")
        return s_col.name
    if isinstance(s_col, ColBase):
        return s_col.name
    raise QueryBuildError(f"Unsupported Merge.on() source column: {s_col!r}")


def _resolve_single_merge_key(
    table: type[Table],
    src_tbl: type[Table | TypeTable] | None,
    src_cte: AnyCte | None,
    key: ColBase,
) -> tuple[str, str]:
    if key.owner is not None and not issubclass(table, key.owner):
        raise QueryBuildError(f"Column '{key.name}' does not belong to {table.__name__}")
    if src_cte is not None and src_cte._projected_cols and key.name not in src_cte._projected_cols:
        raise QueryBuildError(f"Column '{key.name}' is not projected by CTE '{src_cte.name}'")
    if src_tbl is not None and key.name not in src_tbl.__pg_meta__.columns:
        raise QueryBuildError(
            f"Column '{key.name}' does not exist on source table {src_tbl.__name__}"
        )
    return (key.name, key.name)


def _resolve_pair_merge_key(
    table: type[Table],
    src_tbl: type[Table | TypeTable] | None,
    src_cte: AnyCte | None,
    t_col: object,
    s_col: object,
) -> tuple[str, str]:
    if not isinstance(t_col, ColBase):
        raise QueryBuildError("Merge.on((target, source)) expects target Col")
    if t_col.owner is not None and not issubclass(table, t_col.owner):
        raise QueryBuildError(
            f"Merge.on() left column '{t_col.name}' does not belong to {table.__name__}"
        )
    if (
        isinstance(s_col, ColBase)
        and src_tbl is not None
        and s_col.owner is not None
        and not issubclass(src_tbl, s_col.owner)
    ):
        raise QueryBuildError(
            f"Merge.on() right column '{s_col.name}' does not belong to source table "
            f"{src_tbl.__name__}"
        )
    return (t_col.name, _extract_merge_source_col_name(s_col, src_cte))


def _resolve_one_merge_key(
    table: type[Table], source: MergeSource | None, src_cte: AnyCte | None, key: object
) -> tuple[str, str]:
    src_tbl = unwrap_table_cls(source) if is_concrete_table(source) else None
    if isinstance(key, ColBase):
        return _resolve_single_merge_key(table, src_tbl, src_cte, key)
    if isinstance(key, tuple) and len(key) == 2:
        return _resolve_pair_merge_key(table, src_tbl, src_cte, key[0], key[1])
    raise QueryBuildError(
        f"Unsupported Merge.on() key {key!r}; use .on(Target.col) or .on((Target.col, Source.col))"
    )


def check_merge_update_not_empty(
    table: type[Table],
    on_pairs: tuple[tuple[str, str], ...],
    src_names: tuple[str, ...],
    excl: tuple[str, ...],
    pairs: tuple[tuple[str, object], ...],
) -> None:
    if pairs:
        return
    t_cols = table.__pg_meta__.columns
    on_set, excl_set = {tc for tc, _ in on_pairs}, set(excl)
    matched = [
        c
        for c in src_names
        if c in t_cols
        and c not in on_set
        and c not in excl_set
        and not t_cols[c].immutable
        and not t_cols[c].is_discriminator
        and not t_cols[c].identity
        and t_cols[c].generated is None
        and not t_cols[c].is_created_at
        and not t_cols[c].is_updated_at
    ]
    if not matched:
        raise QueryBuildError("Merge.when_matched_update(by_name=True) matched 0 columns")


def _sti_disc_info(table: type[Table]) -> tuple[str, object] | None:
    meta = table.__pg_meta__
    inh = meta.inheritance
    if inh is None or inh.discriminator_col is None or meta.variant is None:
        return None
    return inh.discriminator_col, meta.variant


def _is_matching_disc_value(val: object, expected: object) -> bool:
    if isinstance(val, AliasedExpr):
        val = val.inner
    if isinstance(val, ExprBase):
        node = val.to_expr_node()
        return isinstance(node, LitNode) and node.value == expected
    if isinstance(val, ExprNode):
        return isinstance(val, LitNode) and val.value == expected
    return val == expected


def _validate_sti_disc_assignments(
    table: type[Table],
    pairs: tuple[tuple[str, object], ...],
    *,
    context: str,
) -> None:
    meta = table.__pg_meta__
    inh = meta.inheritance
    if inh is None or inh.discriminator_col is None:
        return
    disc_col = inh.discriminator_col
    for k, v in pairs:
        if k != disc_col:
            continue
        if meta.variant is None or not _is_matching_disc_value(v, meta.variant):
            raise QueryBuildError(
                f"{context} cannot assign a different value to STI discriminator column "
                f"{disc_col!r} on {table.__name__}"
                + (f" (expected {meta.variant!r})" if meta.variant is not None else "")
            )


def check_merge_insert_required(
    table: type[Table],
    src_names: tuple[str, ...],
    excl: tuple[str, ...],
    pairs: tuple[tuple[str, object], ...],
) -> None:
    t_cols = table.__pg_meta__.columns
    provided = (set(src_names) - set(excl)) | {k for k, _ in pairs}
    disc_info = _sti_disc_info(table)
    if disc_info is not None:
        provided.add(disc_info[0])
    missing = [
        c
        for c, col in t_cols.items()
        if not col.nullable
        and not col.identity
        and col.generated is None
        and not col.server_managed
        and not col.is_created_at
        and not col.is_updated_at
        and not col.is_public_id
        and col.default_sql is None
        and col.default_factory is None
        and isinstance(col.default, UnsetType)
        and c not in provided
    ]
    if missing:
        raise QueryBuildError(
            f"Merge.when_not_matched_insert(by_name=True) missing required cols {missing}"
        )


def resolve_merge_on_pairs(
    table: type[Table],
    source: MergeSource | None,
    keys: Sequence[object],
) -> tuple[tuple[str, str], ...]:
    src_cte = source if isinstance(source, (Cte, WriteCte, RecursiveCte, CteRef)) else None
    return tuple(_resolve_one_merge_key(table, source, src_cte, k) for k in keys)


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, eq=False, match_args=False)
class Merge[T, S](_ReturningMixin, Executable[T]):
    """Immutable `MERGE INTO target USING source ON ... WHEN ... [RETURNING ...]` AST."""

    table: type[Table]
    source: MergeSource | None = None
    source_rows: tuple[object, ...] = ()
    source_row_type: type[object] | None = None
    on_pairs: tuple[tuple[str, str], ...] = ()
    on_pred: ExprBase | None = None
    on_never_flag: bool = False
    when_clauses: tuple[MergeWhenClause, ...] = ()
    allow_full_table_reason: str | None = None
    unfiltered_reason: str | None = None
    op_tag: str | None = None
    timeout_ms: int | None = None
    allow_seq_scan_reason: str | None = None
    unprobeable_ack_reason: str | None = None

    def children(self) -> StmtChildren:
        sources: list[object] = [self.table]
        stmts: tuple[Executable[object], ...] = ()
        if isinstance(self.source, Executable):
            stmts = (self.source,)
        elif self.source is not None:
            sources.append(self.source)
        exprs: list[object] = []
        if self.on_pred is not None:
            exprs.append(self.on_pred)
        for wc in self.when_clauses:
            if wc.condition is not None:
                exprs.append(wc.condition)
            exprs.extend(v for _, v in wc.assignments if isinstance(v, (ExprBase, ExprNode)))
        return StmtChildren(sources=tuple(sources), stmts=stmts, exprs=tuple(exprs))

    def allow_full_table(self, *, reason: str) -> Merge[T, S]:
        return replace(
            self, allow_full_table_reason=validate_reason(reason, exc_type=QueryBuildError)
        )

    def unfiltered(self, *, reason: str) -> Merge[T, S]:
        return replace(self, unfiltered_reason=validate_reason(reason, exc_type=QueryBuildError))

    @overload
    def using[SrcT](self, source: type[SrcT]) -> Merge[T, SrcT]: ...
    @overload
    def using[SrcT](self, source: ReadQuery[SrcT]) -> Merge[T, SrcT]: ...
    @overload
    def using(self, source: AnyCte) -> Merge[T, object]: ...
    def using[SrcT](self, source: MergeSource) -> Merge[T, SrcT]:
        if isinstance(
            source, (Cte, WriteCte, RecursiveCte, CteRef, ReadQuery)
        ) or is_concrete_table(source):
            return retype_replace(self, source=source, source_rows=(), source_row_type=None)
        raise QueryBuildError(
            f"Merge.using(...) expects a pg.Table subclass, Select, or CTE, "
            f"got {type(source).__name__}"
        )

    def using_rows[RowT](self, rows: Sequence[RowT]) -> Merge[T, RowT]:
        if isinstance(rows, (str, bytes)) or not isinstance(rows, Sequence):
            raise TypeError("Merge.using_rows() expects a sequence of rows")
        if not rows:
            raise QueryBuildError("Merge.using_rows() requires at least 1 row")
        first_cls = type(rows[0])
        for r in rows[1:]:
            if type(r) is not first_cls:
                raise TypeError(
                    f"Merge.using_rows() expected homogeneous {first_cls.__name__} rows, "
                    f"got {type(r).__name__}"
                )
        return retype_replace(
            self,
            source=first_cls if is_concrete_table(first_cls) else None,
            source_rows=tuple(rows),
            source_row_type=first_cls,
        )

    def on(self, *keys: ColBase | tuple[ColBase, ColBase | NamedExprBase]) -> Merge[T, S]:
        if self.on_never_flag:
            raise QueryBuildError("Merge.on() and Merge.on_never() cannot be combined")
        if not keys:
            raise QueryBuildError("Merge.on() requires at least one join key")
        if len(keys) == 1 and isinstance(keys[0], ExprBase) and not isinstance(keys[0], ColBase):
            raise QueryBuildError(
                "Merge.on() does not accept arbitrary boolean expressions; "
                "use .on(Target.col) or .on((Target.col, Source.col))"
            )
        return replace(
            self, on_pairs=resolve_merge_on_pairs(self.table, self.source, keys), on_pred=None
        )

    def on_never(self) -> Merge[T, S]:
        if self.on_pairs or self.on_pred is not None:
            raise QueryBuildError("Merge.on() and Merge.on_never() cannot be combined")
        return replace(self, on_never_flag=True)

    def _source_col_names(self, *, exclude: Sequence[str] = ()) -> tuple[str, ...]:
        src_types = resolve_merge_source_col_types(
            self.source, self.source_rows, self.source_row_type
        )
        t_cols = self.table.__pg_meta__.columns
        excl_set = set(exclude)
        for ex in exclude:
            if ex not in t_cols and ex not in src_types:
                raise QueryBuildError(f"Unknown exclude column '{ex}' on {self.table.__name__}")
        is_tbl_src = is_concrete_table(self.source) or (
            self.source_row_type is not None and is_concrete_table(self.source_row_type)
        )
        validate_merge_by_name_types(
            self.table, src_types, exclude=excl_set, is_table_source=is_tbl_src
        )
        return tuple(src_types.keys())

    def _validate_clause_assignments(
        self,
        assigns: Sequence[object],
        kwargs: Mapping[str, object],
        *,
        context: str,
        is_insert: bool,
        forbid_source: bool = False,
    ) -> tuple[tuple[str, object], ...]:
        t_cols = self.table.__pg_meta__.columns
        src_cte_name = (
            self.source.name
            if isinstance(self.source, (Cte, WriteCte, RecursiveCte, CteRef))
            else None
        )
        pairs: list[tuple[str, object]] = []
        for item in assigns:
            if not isinstance(item, Assign):
                raise TypeError(
                    f"{context} positional args must be Col.to(...), got {type(item).__name__}"
                )
            col = item.col
            assert isinstance(col, ColBase)
            if col.owner is not None and not issubclass(self.table, col.owner):
                raise QueryBuildError(
                    f"Column '{col.name}' does not belong to {self.table.__name__}"
                )
            if isinstance(item.value, UnsetType):
                raise QueryBuildError(
                    f"{context} requires a source column or value (got UNSET for '{col.name}')"
                )
            check_merge_target_col(
                self.table, t_cols, col.name, context=context, is_insert=is_insert
            )
            check_merge_value_source(
                item.value,
                table=self.table,
                source=self.source,
                src_cte_name=src_cte_name,
                forbid_source=forbid_source,
                context=context,
            )
            pairs.append((col.name, item.value))
        for k, v in kwargs.items():
            if isinstance(v, UnsetType):
                continue
            if not isinstance(v, (ColBase, ExprBase)):
                raise QueryBuildError(
                    f"{context}({k}=...) requires a source column or SQL Expr "
                    "(wrap literals with pg.lit(...))"
                )
            check_merge_target_col(self.table, t_cols, k, context=context, is_insert=is_insert)
            check_merge_value_source(
                v,
                table=self.table,
                source=self.source,
                src_cte_name=src_cte_name,
                forbid_source=forbid_source,
                context=context,
            )
            pairs.append((k, v))
        return tuple(pairs)

    def _check_not_append_only(self, *, clause_name: str) -> None:
        if TableInfo.of(self.table).append_only:
            raise UnsafeDmlError(
                f"Cannot use {clause_name}() on append-only table '{self.table.__name__}' "
                "(append_only=True)"
            )

    def when_matched_update(
        self,
        *assigns: Assign[T],
        by_name: bool = False,
        exclude: Sequence[ColBase | str] | None = None,
        where: BoolPredicate | None = None,
        **kwargs: ColBase | ExprBase | UnsetType,
    ) -> Merge[T, S]:
        self._check_not_append_only(clause_name="when_matched_update")
        excl = _normalize_exclude(exclude, by_name=by_name)
        pairs = self._validate_clause_assignments(
            assigns, kwargs, context="Merge.when_matched_update", is_insert=False
        )
        _validate_sti_disc_assignments(self.table, pairs, context="Merge.when_matched_update")
        if by_name:
            src_names = self._source_col_names(exclude=excl)
            if not self.on_pairs and not self.on_never_flag and self.on_pred is None:
                raise QueryBuildError("Merge.when_matched_update(by_name=True) requires .on(...)")
            check_merge_update_not_empty(self.table, self.on_pairs, src_names, excl, pairs)
        elif not pairs:
            raise QueryBuildError(
                "Merge.when_matched_update() requires at least one column mapping"
            )
        cond = (
            coerce_bool_predicate(where, context="when_matched_update(where=...)")
            if where is not None
            else None
        )
        kw_override = {k for k, v in kwargs.items() if not isinstance(v, UnsetType)}
        target_refs = (
            frozenset(a.col.name for a in assigns if isinstance(a.col, ColBase)) - kw_override
        )
        clause = MergeWhenClause(
            match_kind="matched",
            action="update",
            condition=cond,
            assignments=pairs,
            by_name=by_name,
            exclude=excl,
            target_ref_keys=target_refs,
        )
        return replace(self, when_clauses=(*self.when_clauses, clause))

    def when_matched_delete(self, *, where: BoolPredicate | None = None) -> Merge[T, S]:
        self._check_not_append_only(clause_name="when_matched_delete")
        cond = (
            coerce_bool_predicate(where, context="when_matched_delete(where=...)")
            if where is not None
            else None
        )
        return replace(
            self,
            when_clauses=(
                *self.when_clauses,
                MergeWhenClause(match_kind="matched", action="delete", condition=cond),
            ),
        )

    def when_matched_do_nothing(self, *, where: BoolPredicate | None = None) -> Merge[T, S]:
        cond = (
            coerce_bool_predicate(where, context="when_matched_do_nothing(where=...)")
            if where is not None
            else None
        )
        return replace(
            self,
            when_clauses=(
                *self.when_clauses,
                MergeWhenClause(match_kind="matched", action="do_nothing", condition=cond),
            ),
        )

    def when_not_matched_insert(
        self,
        *assigns: Assign[T],
        by_name: bool = False,
        exclude: Sequence[ColBase | str] | None = None,
        where: BoolPredicate | None = None,
        **kwargs: ColBase | ExprBase | UnsetType,
    ) -> Merge[T, S]:
        _check_not_sti_root(self.table, op="MERGE")
        excl = _normalize_exclude(exclude, by_name=by_name)
        pairs = self._validate_clause_assignments(
            assigns, kwargs, context="Merge.when_not_matched_insert", is_insert=True
        )
        _validate_sti_disc_assignments(self.table, pairs, context="Merge.when_not_matched_insert")
        if by_name:
            src_names = self._source_col_names(exclude=excl)
            check_merge_insert_required(self.table, src_names, excl, pairs)
        elif not pairs:
            raise QueryBuildError(
                "Merge.when_not_matched_insert() requires at least one column mapping"
            )
        cond = (
            coerce_bool_predicate(where, context="when_not_matched_insert(where=...)")
            if where is not None
            else None
        )
        clause = MergeWhenClause(
            match_kind="not_matched",
            action="insert",
            condition=cond,
            assignments=pairs,
            by_name=by_name,
            exclude=excl,
        )
        return replace(self, when_clauses=(*self.when_clauses, clause))

    def when_not_matched_do_nothing(self, *, where: BoolPredicate | None = None) -> Merge[T, S]:
        cond = (
            coerce_bool_predicate(where, context="when_not_matched_do_nothing(where=...)")
            if where is not None
            else None
        )
        return replace(
            self,
            when_clauses=(
                *self.when_clauses,
                MergeWhenClause(match_kind="not_matched", action="do_nothing", condition=cond),
            ),
        )

    def when_not_matched_by_source_update(
        self,
        *assigns: Assign[T],
        where: BoolPredicate | None = None,
        **kwargs: ColBase | ExprBase | UnsetType,
    ) -> Merge[T, S]:
        self._check_not_append_only(clause_name="when_not_matched_by_source_update")
        pairs = self._validate_clause_assignments(
            assigns,
            kwargs,
            context="Merge.when_not_matched_by_source_update",
            is_insert=False,
            forbid_source=True,
        )
        _validate_sti_disc_assignments(
            self.table, pairs, context="Merge.when_not_matched_by_source_update"
        )
        if not pairs:
            raise QueryBuildError(
                "Merge.when_not_matched_by_source_update() requires at least one assignment"
            )
        cond = (
            coerce_bool_predicate(where, context="when_not_matched_by_source_update(where=...)")
            if where is not None
            else None
        )
        clause = MergeWhenClause(
            match_kind="not_matched_by_source",
            action="update",
            condition=cond,
            assignments=pairs,
        )
        return replace(self, when_clauses=(*self.when_clauses, clause))

    def when_not_matched_by_source_delete(
        self, *, where: BoolPredicate | None = None
    ) -> Merge[T, S]:
        self._check_not_append_only(clause_name="when_not_matched_by_source_delete")
        cond = (
            coerce_bool_predicate(where, context="when_not_matched_by_source_delete(where=...)")
            if where is not None
            else None
        )
        return replace(
            self,
            when_clauses=(
                *self.when_clauses,
                MergeWhenClause(
                    match_kind="not_matched_by_source", action="delete", condition=cond
                ),
            ),
        )

    def when_not_matched_by_source_do_nothing(
        self, *, where: BoolPredicate | None = None
    ) -> Merge[T, S]:
        cond = (
            coerce_bool_predicate(where, context="when_not_matched_by_source_do_nothing(where=...)")
            if where is not None
            else None
        )
        return replace(
            self,
            when_clauses=(
                *self.when_clauses,
                MergeWhenClause(
                    match_kind="not_matched_by_source", action="do_nothing", condition=cond
                ),
            ),
        )


def merge[T](table: type[T]) -> Merge[T, Any]:  # typing-boundary: source unbound until .using()
    """Start a typed `MERGE INTO <table>` statement."""
    meta = TableInfo.try_of(table)
    if meta is not None and meta.external_partition is not None:
        tname = table.__name__ if isinstance(table, type) else str(table)
        raise UnsafeDmlError(f"Cannot MERGE directly into external partition '{tname}'")
    tbl = _check_writable_table(table, op="MERGE")
    return Merge(table=tbl)
