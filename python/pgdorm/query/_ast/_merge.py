"""Immutable `Merge[T, S]` SQL MERGE AST builder (PostgreSQL 17/18/19)."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any, overload

from pgdorm.model import (
    Assign,
    BoolPredicate,
    ColBase,
    Expr,
    ExprBase,
    QueryBuildError,
    Table,
    UnsetType,
    coerce_bool_predicate,
)
from pgdorm.query._ast._dml import Returning, _check_writable_table, _normalize_exclude
from pgdorm.query._ast._merge_helpers import (
    MergeWhenClause,
    check_merge_insert_required,
    check_merge_target_col,
    check_merge_update_not_empty,
    check_merge_value_source,
    resolve_merge_on_pairs,
    resolve_merge_source_col_types,
    validate_merge_by_name_types,
)
from pgdorm.query._ast._sources import (
    AnyCte,
    AnyTableLike,
    Cte,
    CteRef,
    Executable,
    ReadQuery,
    RecursiveCte,
    WriteCte,
    is_concrete_table,
)
from pgdorm.query._clauses import UnsafeDmlError, validate_reason, validate_timeout_ms


@dataclass(frozen=True, kw_only=True, slots=True)
class Merge[T, S](Executable[T]):
    """Immutable `MERGE INTO target USING source ON ... WHEN ... [RETURNING ...]` AST."""

    table: type[Table]
    source: AnyTableLike | AnyCte | ReadQuery[object] | None = None
    source_rows: tuple[object, ...] = ()
    source_row_type: type[object] | None = None
    on_pairs: tuple[tuple[str, str], ...] = ()
    on_pred: ExprBase | None = None
    on_never_flag: bool = False
    when_clauses: tuple[MergeWhenClause, ...] = ()
    allow_full_table_reason: str | None = None
    op_tag: str | None = None
    timeout_ms: int | None = None
    allow_seq_scan_reason: str | None = None
    unprobeable_ack_reason: str | None = None

    def allow_full_table(self, *, reason: str) -> Merge[T, S]:
        return replace(
            self, allow_full_table_reason=validate_reason(reason, exc_type=QueryBuildError)
        )

    def using[SrcT](self, source: object) -> Merge[T, SrcT]:
        if isinstance(
            source, (Cte, WriteCte, RecursiveCte, CteRef, ReadQuery)
        ) or is_concrete_table(source):
            return replace(self, source=source, source_rows=(), source_row_type=None)  # ty: ignore[invalid-explicit-return]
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
        return replace(
            self,
            source=first_cls if is_concrete_table(first_cls) else None,
            source_rows=tuple(rows),
            source_row_type=first_cls,
        )  # ty: ignore[invalid-explicit-return]

    def on(self, *keys: object) -> Merge[T, S]:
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
        t_cols: Mapping[str, ColBase] = getattr(self.table, "__pg_columns__", {})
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
        t_cols: Mapping[str, ColBase] = getattr(self.table, "__pg_columns__", {})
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
            owner = getattr(col, "owner", None)
            if owner is not None and not issubclass(self.table, owner):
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

    def when_matched_update(
        self,
        *assigns: Assign[object],
        by_name: bool = False,
        exclude: Sequence[object] | None = None,
        where: BoolPredicate | None = None,
        **kwargs: object,
    ) -> Merge[T, S]:
        excl = _normalize_exclude(exclude, by_name=by_name)
        pairs = self._validate_clause_assignments(
            assigns, kwargs, context="Merge.when_matched_update", is_insert=False
        )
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
        clause = MergeWhenClause(
            match_kind="matched",
            action="update",
            condition=cond,
            assignments=pairs,
            by_name=by_name,
            exclude=excl,
        )
        return replace(self, when_clauses=(*self.when_clauses, clause))

    def when_matched_delete(self, *, where: BoolPredicate | None = None) -> Merge[T, S]:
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
        *assigns: Assign[object],
        by_name: bool = False,
        exclude: Sequence[object] | None = None,
        where: BoolPredicate | None = None,
        **kwargs: object,
    ) -> Merge[T, S]:
        excl = _normalize_exclude(exclude, by_name=by_name)
        pairs = self._validate_clause_assignments(
            assigns, kwargs, context="Merge.when_not_matched_insert", is_insert=True
        )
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
        *assigns: Assign[object],
        where: BoolPredicate | None = None,
        **kwargs: object,
    ) -> Merge[T, S]:
        pairs = self._validate_clause_assignments(
            assigns,
            kwargs,
            context="Merge.when_not_matched_by_source_update",
            is_insert=False,
            forbid_source=True,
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

    @overload
    def returning[R](self, item: type[R], /) -> Returning[R]: ...

    @overload
    def returning[R1](self, c1: Expr[R1], /) -> Returning[R1]: ...

    @overload
    def returning[R1, R2](self, c1: Expr[R1], c2: Expr[R2], /) -> Returning[tuple[R1, R2]]: ...

    @overload
    def returning[R1, R2, R3](
        self, c1: Expr[R1], c2: Expr[R2], c3: Expr[R3], /
    ) -> Returning[tuple[R1, R2, R3]]: ...

    @overload
    def returning[R1, R2, R3, R4](
        self, c1: Expr[R1], c2: Expr[R2], c3: Expr[R3], c4: Expr[R4], /
    ) -> Returning[tuple[R1, R2, R3, R4]]: ...

    @overload
    def returning(
        self, *items: object
    ) -> Returning[Any]: ...  # typing-boundary: dynamic projection

    def returning(self, *items: object) -> Returning[Any]:  # typing-boundary: dynamic projection
        if not items:
            raise QueryBuildError("Merge.returning() requires at least one item")
        return Returning(
            stmt=self,
            returning_items=tuple(items),
            op_tag=self.op_tag,
            timeout_ms=self.timeout_ms,
            allow_seq_scan_reason=self.allow_seq_scan_reason,
            unprobeable_ack_reason=self.unprobeable_ack_reason,
        )

    def tag(self, op_tag: str) -> Merge[T, S]:
        if not isinstance(op_tag, str) or not op_tag.strip():
            raise QueryBuildError("tag() requires a non-empty operation name")
        return replace(self, op_tag=op_tag.strip())

    def timeout(self, duration: float | timedelta) -> Merge[T, S]:
        return replace(self, timeout_ms=validate_timeout_ms(duration))

    def allow_unprobeable(self, *, reason: str) -> Merge[T, S]:
        return replace(
            self, unprobeable_ack_reason=validate_reason(reason, exc_type=QueryBuildError)
        )


def merge[T](table: type[T]) -> Merge[T, Any]:  # typing-boundary: source unbound until .using()
    """Start a typed `MERGE INTO <table>` statement."""
    if getattr(table, "__pg_external_partition__", False):
        raise UnsafeDmlError(
            f"Cannot MERGE directly into external partition '{getattr(table, '__name__', table)}'"
        )
    tbl = _check_writable_table(table, op="MERGE")
    return Merge(table=tbl)
