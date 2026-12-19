from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from typing import Protocol, overload, runtime_checkable

from pgdorm._pgdorm import RustExpr, RustPgType
from pgdorm.enums import JoinKind
from pgdorm.model import (
    AnyTable,
    BoolPredicate,
    Col,
    ColBase,
    Expr,
    ExprBase,
    NamedExpr,
    OrderSpec,
    PgValue,
    QueryBuildError,
    ResolvedForeignKey,
    StiVariantInfo,
    coerce_bool_predicate,
    lit,
    unwrap_table_alias,
)


def normalize_order_spec(item: OrderSpec | ColBase | ExprBase) -> OrderSpec:
    match item:
        case OrderSpec():
            return item
        case ColBase() | ExprBase():
            return item.asc()
        case _:
            raise QueryBuildError(
                f"order_by(...) expects OrderSpec, Col, or Expr, got {type(item).__name__}"
            )


def opt_bool_pred(pred: BoolPredicate | None, *, context: str) -> Expr[bool] | None:
    return None if pred is None else coerce_bool_predicate(pred, context=context)


def pairs_expr(pairs: tuple[tuple[str, str, str, str], ...]) -> Expr[bool]:
    exprs = [
        Expr[bool](RustExpr.binary(RustExpr.column(rc, rt), "=", RustExpr.column(lc, lt)))
        for lt, lc, rt, rc in pairs
    ]
    acc = exprs[0]
    for e in exprs[1:]:
        acc = acc & e
    return acc


@dataclass(frozen=True, kw_only=True, slots=True)
class UnnestCompileSpec:
    alias: str
    columns: list[str]
    column_types: list[RustPgType]
    column_arrays: list[list[PgValue]]


@dataclass(frozen=True, kw_only=True, slots=True)
class UnnestSource:
    """Typed inline `unnest($1::T[], ...) WITH ORDINALITY AS <alias>(..., ord)` relation."""

    alias: str = "u"
    columns: tuple[str, ...]
    column_types: tuple[RustPgType, ...]
    column_arrays: tuple[tuple[PgValue, ...], ...]

    def _to_compile_spec(self) -> UnnestCompileSpec:
        return UnnestCompileSpec(
            alias=self.alias,
            columns=list(self.columns),
            column_types=list(self.column_types),
            column_arrays=[list(arr) for arr in self.column_arrays],
        )

    def as_(self, alias: str) -> UnnestSource:
        if not alias.strip():
            raise QueryBuildError("UnnestSource.as_(alias) requires a non-empty alias")
        return replace(self, alias=alias)

    @property
    def ord(self) -> NamedExpr[int]:
        return NamedExpr(
            RustExpr.column("ord", self.alias), pg_type="int8", col_ref=(self.alias, "ord")
        )

    @overload
    def col[R: PgValue](self, col_name: str, py_type: type[R]) -> NamedExpr[R]: ...

    @overload
    def col(self, col_name: str, py_type: None = None) -> NamedExpr[PgValue]: ...

    def _named_col(self, col_name: str) -> NamedExpr[PgValue]:
        pg_type = (
            "int8"
            if col_name == "ord"
            else self.column_types[self.columns.index(col_name)].canonical
        )
        return NamedExpr(
            RustExpr.column(col_name, self.alias),
            pg_type=pg_type,
            col_ref=(self.alias, col_name),
        )

    def col[R: PgValue](
        self, col_name: str, _py_type: type[R] | None = None
    ) -> NamedExpr[R] | NamedExpr[PgValue]:
        if col_name != "ord" and col_name not in self.columns:
            raise QueryBuildError(
                f"Unknown column {col_name!r} on UnnestSource {self.alias!r}; "
                f"available columns: {(*self.columns, 'ord')}"
            )
        return self._named_col(col_name)

    def __getattr__(self, name: str) -> NamedExpr[PgValue]:
        if name in self.columns:
            return self._named_col(name)
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")


def _infer_col_type(col_name: str, values: Sequence[PgValue]) -> RustPgType:
    for v in values:
        if v is not None:
            pg_type = lit(v)._pg_type
            if pg_type is None:  # pragma: no cover - lit() always assigns _pg_type
                raise QueryBuildError(
                    f"Cannot infer PostgreSQL type for pg.unnest() column {col_name!r}"
                )
            return RustPgType.parse(pg_type)
    return RustPgType.parse("text")


def unnest(**cols: Sequence[PgValue]) -> UnnestSource:
    if not cols:
        raise QueryBuildError("pg.unnest(...) requires at least one column sequence")
    col_names, col_types, col_arrays = [], [], []
    expected_len: int | None = None
    for name, raw_vals in cols.items():
        if isinstance(raw_vals, (str, bytes, bytearray)) or not isinstance(raw_vals, Sequence):
            raise QueryBuildError(
                f"pg.unnest() column {name!r} expects a sequence of values, "
                f"got {type(raw_vals).__name__}"
            )
        vals = tuple(raw_vals)
        if expected_len is None:
            expected_len = len(vals)
        elif len(vals) != expected_len:
            raise QueryBuildError(
                f"pg.unnest() column {name!r} has length {len(vals)}, expected {expected_len}"
            )
        col_names.append(name)
        col_types.append(_infer_col_type(name, vals))
        col_arrays.append(vals)
    return UnnestSource(
        columns=tuple(col_names), column_types=tuple(col_types), column_arrays=tuple(col_arrays)
    )


@runtime_checkable
class CteTarget(Protocol):
    """Structural protocol satisfied by `Cte` and `CteRef` for pure-ORM CTE queries & joins."""

    @property
    def __pg_is_cte__(self) -> bool: ...

    @property
    def name(self) -> str: ...

    def __getitem__[T](self, key: Col[T] | NamedExpr[T]) -> NamedExpr[T]: ...


class JoinLintError(QueryBuildError):
    """Raised on unindexed FKs, violated `require_using=True`, or ambiguous FKs."""


@dataclass(frozen=True, kw_only=True, slots=True)
class TableSource:
    table: AnyTable
    alias: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class CteSource:
    name: str
    target: CteTarget | None = None


@runtime_checkable
class SelectSubquery(Protocol):
    """Structural protocol satisfied by `Select` for typed `LATERAL` subqueries."""

    @property
    def _source(self) -> FromSource: ...

    @property
    def _projection(self) -> object: ...


@dataclass(frozen=True, kw_only=True, slots=True)
class AsofLateralSpec:
    target: TableSource
    predicate: Expr[bool]
    order_col: str
    descending: bool


@dataclass(frozen=True, kw_only=True, slots=True)
class NearestLateralSpec:
    target: TableSource
    le_predicate: Expr[bool]
    gt_predicate: Expr[bool]
    le_dist: RustExpr
    gt_dist: RustExpr
    order_col: str
    k: int


@dataclass(frozen=True, kw_only=True, slots=True)
class LateralSource:
    subquery: SelectSubquery | AsofLateralSpec | NearestLateralSpec
    alias: str


@dataclass(frozen=True, kw_only=True, slots=True)
class FuncSource:
    """Typed `FROM func(...) AS <alias>` set-returning function relation."""

    func_expr: ExprBase
    alias: str = "f"


@dataclass(frozen=True, kw_only=True, slots=True)
class ScalarSource:
    pass


type FromSource = TableSource | CteSource | ScalarSource | UnnestSource | FuncSource

type JoinTarget = TableSource | CteSource | LateralSource | UnnestSource


@dataclass(frozen=True, kw_only=True, slots=True)
class UsingJoin:
    cols: tuple[str, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class OnJoin:
    pairs: tuple[tuple[str, str, str, str], ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class OnExprJoin:
    expr: Expr[bool]


@dataclass(frozen=True, kw_only=True, slots=True)
class CrossJoin:
    pass


type JoinPredicate = UsingJoin | OnJoin | OnExprJoin | CrossJoin


@dataclass(frozen=True, kw_only=True, slots=True)
class JoinSpec:
    kind: JoinKind
    target: JoinTarget
    predicate: JoinPredicate
    lint_warning: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class SemiJoinSpec:
    negated: bool
    target: TableSource
    predicate: Expr[bool]
    lint_warning: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class IncludeSpec:
    """Typed 1:N or M:N nested collection lowered to `LEFT JOIN LATERAL (... jsonb_agg ...)`."""

    name: str
    lat_alias: str
    child: TableSource
    correlation: Expr[bool]
    through: TableSource | None = None
    through_join: JoinSpec | None = None
    where: Expr[bool] | None = None
    order_by: tuple[OrderSpec, ...] = ()
    limit: int | None = None
    projected_cols: tuple[str, ...] | None = None
    lint_warning: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class _FkCandidate:
    left_table: str
    left_cols: tuple[str, ...]
    target_table: str
    target_cols: tuple[str, ...]
    fk_owner_qual: str
    fk_local_cols: tuple[str, ...]
    lint_msg: str | None

    def describe(self) -> str:
        a, ac, b, bc = (
            (self.target_table, self.target_cols, self.left_table, self.left_cols)
            if self.fk_owner_qual == self.target_table
            else (self.left_table, self.left_cols, self.target_table, self.target_cols)
        )
        return f"{a}({', '.join(ac)}) -> {b}({', '.join(bc)})"


def _is_fk_indexed(table: AnyTable, fk: ResolvedForeignKey) -> bool:
    if fk.auto_index:
        return True
    fk_cols = fk.columns
    n = len(fk_cols)
    pk = tuple(c for c in table.__pg_column_order__ if table.__pg_columns__[c].primary_key)
    return (
        pk[:n] == fk_cols
        or any(uq.columns[:n] == fk_cols for uq in table.__pg_resolved_uniques__)
        or any(
            idx.where_sql is None and idx.columns[:n] == fk_cols
            for idx in table.__pg_resolved_indexes__
        )
        or (n == 1 and table.__pg_columns__[fk_cols[0]].unique)
    )


def _qualifier_of(table_like: AnyTable) -> str:
    return getattr(table_like, "__pg_alias__", None) or table_like.__pg_table__


def _base_table(table_like: AnyTable) -> AnyTable:
    return unwrap_table_alias(table_like)[0]


def has_fk_relation(existing_tables: tuple[AnyTable, ...], target: AnyTable) -> bool:
    """Whether any foreign key links `target` with one of `existing_tables` (either direction)."""
    return bool(_fk_candidates(existing_tables, target))


def _child_fk_candidates(
    left_base: AnyTable, left_qual: str, owner_base: AnyTable, owner_qual: str
) -> list[_FkCandidate]:
    left_key = (left_base.__pg_schema__, left_base.__pg_table__)
    return [
        _FkCandidate(
            left_table=left_qual,
            left_cols=fk.ref_columns,
            target_table=owner_qual,
            target_cols=fk.columns,
            fk_owner_qual=owner_qual,
            fk_local_cols=fk.columns,
            lint_msg=None
            if _is_fk_indexed(owner_base, fk)
            else (
                f"JoinLint: joining {left_qual!r} -> {owner_qual!r} on unindexed FK "
                f"({', '.join(fk.columns)}). Enable auto_index=True or call "
                ".allow_seq_scan(reason=...)."
            ),
        )
        for fk in (*owner_base.__pg_resolved_fks__, *owner_base.__pg_logical_fks__)
        if (fk.ref_schema, fk.ref_table) == left_key
    ]


def _fk_candidates(existing_tables: tuple[AnyTable, ...], target: AnyTable) -> list[_FkCandidate]:
    target_base, target_alias = unwrap_table_alias(target)
    target_qual = target_alias or target_base.__pg_table__
    target_key = (target_base.__pg_schema__, target_base.__pg_table__)
    candidates: list[_FkCandidate] = []
    for left in existing_tables:
        left_base = _base_table(left)
        left_qual = _qualifier_of(left)
        candidates.extend(_child_fk_candidates(left_base, left_qual, target_base, target_qual))
        candidates.extend(
            _FkCandidate(
                left_table=left_qual,
                left_cols=fk.columns,
                target_table=target_qual,
                target_cols=fk.ref_columns,
                fk_owner_qual=left_qual,
                fk_local_cols=fk.columns,
                lint_msg=None,
            )
            for fk in (*left_base.__pg_resolved_fks__, *left_base.__pg_logical_fks__)
            if (fk.ref_schema, fk.ref_table) == target_key
        )
    return candidates


def _via_parent_hint(
    candidates: list[_FkCandidate], via_qual: str, via_names: tuple[str, ...]
) -> str:
    hits = [
        c
        for c in candidates
        if (
            (c.target_table == via_qual and c.target_cols == via_names)
            if c.fk_owner_qual == c.left_table
            else (c.left_table == via_qual and c.left_cols == via_names)
        )
    ]
    if not hits:
        return ""
    owner_opts = ", ".join(
        f"{c.fk_owner_qual}.{c.fk_local_cols[0]}" for c in hits if len(c.fk_local_cols) == 1
    )
    suffix = f"; try omitting via= or passing via={owner_opts}" if owner_opts else ""
    return f" (via= expects the child FK column, not the referenced PK{suffix})"


def _filter_via_candidates(
    candidates: list[_FkCandidate],
    via: ColBase | tuple[ColBase, ...],
    existing_tables: tuple[AnyTable, ...],
    target_qual: str,
) -> list[_FkCandidate]:
    via_cols = (via,) if isinstance(via, ColBase) else tuple(via)
    if not via_cols or not all(isinstance(c, ColBase) for c in via_cols):
        raise TypeError("join(via=...) expects a Col or non-empty tuple of Col references")
    qualifiers = {c.qualifier for c in via_cols}
    if len(qualifiers) != 1:
        raise JoinLintError("join(via=...) columns must belong to a single table")
    via_qual = next(iter(qualifiers))
    via_names = tuple(c.name for c in via_cols)
    matched = [
        c for c in candidates if c.fk_owner_qual == via_qual and c.fk_local_cols == via_names
    ]
    if not matched:
        hint = _via_parent_hint(candidates, via_qual, via_names)
        raise JoinLintError(
            f"No foreign key matching via={via_qual}({', '.join(via_names)}) found between "
            f"{[_qualifier_of(t) for t in existing_tables]} and {target_qual!r}{hint}"
        )
    return matched


def _physical_columns(table: AnyTable) -> Collection[str]:
    return table.__pg_columns__


def _using_cols_unambiguous(
    existing_tables: tuple[AnyTable, ...],
    cols: tuple[str, ...],
    coalesced_using_cols: tuple[str, ...] = (),
) -> bool:
    return all(
        sum(1 for t in existing_tables if c in _physical_columns(_base_table(t)))
        - coalesced_using_cols.count(c)
        == 1
        for c in cols
    )


def resolve_join(
    existing_tables: tuple[AnyTable, ...],
    target: AnyTable,
    *,
    kind: JoinKind,
    via: ColBase | tuple[ColBase, ...] | None = None,
    require_using: bool,
    prefer_using: bool = True,
    coalesced_using_cols: tuple[str, ...] = (),
) -> JoinSpec:
    target_alias: str | None = getattr(target, "__pg_alias__", None)
    target_base = _base_table(target)
    target_qual = _qualifier_of(target)
    candidates = _fk_candidates(existing_tables, target)
    if via is not None:
        candidates = _filter_via_candidates(candidates, via, existing_tables, target_qual)
    if not candidates:
        raise JoinLintError(
            f"No foreign key relationship found between "
            f"{[_qualifier_of(t) for t in existing_tables]} and {target_qual!r}"
        )
    if len(candidates) > 1:
        choices = ", ".join(c.describe() for c in candidates)
        raise JoinLintError(
            f"JoinLint: ambiguous join between {[_qualifier_of(t) for t in existing_tables]} "
            f"and {target_qual!r} — {len(candidates)} foreign keys match: {choices}. "
            "Disambiguate with .join(..., via=<Col>)."
        )

    chosen = candidates[0]
    has_relation_filter = isinstance(target_base.__pg_inheritance__, StiVariantInfo) or bool(
        target_base.__pg_filters__
    )
    if (
        prefer_using
        and target_alias is None
        and not has_relation_filter
        and chosen.target_table == target_qual
        and chosen.left_cols == chosen.target_cols
        and _using_cols_unambiguous(existing_tables, chosen.left_cols, coalesced_using_cols)
    ):
        return JoinSpec(
            kind=kind,
            target=TableSource(table=target_base),
            predicate=UsingJoin(cols=chosen.left_cols),
            lint_warning=chosen.lint_msg,
        )
    if require_using:
        raise JoinLintError(
            f"JoinLint(require_using=True): cannot use USING between "
            f"{chosen.left_table}({', '.join(chosen.left_cols)}) and "
            f"{chosen.target_table}({', '.join(chosen.target_cols)})"
        )
    pairs = tuple(
        (chosen.left_table, lc, chosen.target_table, tc)
        for lc, tc in zip(chosen.left_cols, chosen.target_cols, strict=True)
    )
    return JoinSpec(
        kind=kind,
        target=TableSource(table=target_base, alias=target_alias),
        predicate=OnJoin(pairs=pairs),
        lint_warning=chosen.lint_msg,
    )
