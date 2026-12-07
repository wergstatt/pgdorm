from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from typing import Protocol, overload, runtime_checkable

from pgdorm._pgdorm import RustExpr, RustPgType
from pgdorm.enums import JoinKind
from pgdorm.model import (
    AnyTable,
    ColBase,
    CtiSubtypeInfo,
    Expr,
    PgValue,
    QueryBuildError,
    ResolvedForeignKey,
    StiVariantInfo,
    cti_qualifier,
    lit,
    unwrap_table_alias,
)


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
        if not alias or not alias.strip():
            raise QueryBuildError("UnnestSource.as_(alias) requires a non-empty alias")
        return replace(self, alias=alias)

    @property
    def ord(self) -> Expr[int]:
        return Expr(RustExpr.column("ord", self.alias), col_ref=(self.alias, "ord"))

    @overload
    def col[R: PgValue](self, col_name: str, py_type: type[R]) -> Expr[R]: ...

    @overload
    def col(self, col_name: str, py_type: None = None) -> Expr[PgValue]: ...

    def col[R: PgValue](
        self, col_name: str, py_type: type[R] | None = None
    ) -> Expr[R] | Expr[PgValue]:
        _ = py_type
        if col_name != "ord" and col_name not in self.columns:
            raise QueryBuildError(
                f"Unknown column {col_name!r} on UnnestSource {self.alias!r}; "
                f"available columns: {(*self.columns, 'ord')}"
            )
        return Expr(RustExpr.column(col_name, self.alias), col_ref=(self.alias, col_name))

    def __getattr__(self, name: str) -> Expr[PgValue]:
        if name in self.columns:
            return Expr(RustExpr.column(name, self.alias), col_ref=(self.alias, name))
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
    """Build a typed `unnest($1::T[], ...) WITH ORDINALITY` table source for `SELECT`/`JOIN`."""
    if not cols:
        raise QueryBuildError("pg.unnest(...) requires at least one column sequence")
    col_names: list[str] = []
    col_types: list[RustPgType] = []
    col_arrays: list[tuple[PgValue, ...]] = []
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
        columns=tuple(col_names),
        column_types=tuple(col_types),
        column_arrays=tuple(col_arrays),
    )


@runtime_checkable
class CteTarget(Protocol):
    """Structural protocol satisfied by `Cte` and `CteRef` for pure-ORM CTE queries & joins."""

    @property
    def __pg_is_cte__(self) -> bool: ...

    @property
    def name(self) -> str: ...

    def col(self, col_name: str) -> Expr: ...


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
class ScalarSource:
    pass


type FromSource = TableSource | CteSource | ScalarSource | UnnestSource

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
class _FkCandidate:
    left_table: str
    left_cols: tuple[str, ...]
    target_table: str
    target_cols: tuple[str, ...]
    fk_owner_qual: str
    fk_local_cols: tuple[str, ...]
    lint_msg: str | None

    def describe(self) -> str:
        if self.fk_owner_qual == self.target_table:
            return (
                f"{self.target_table}({', '.join(self.target_cols)}) -> "
                f"{self.left_table}({', '.join(self.left_cols)})"
            )
        return (
            f"{self.left_table}({', '.join(self.left_cols)}) -> "
            f"{self.target_table}({', '.join(self.target_cols)})"
        )


def _is_fk_indexed(table: AnyTable, fk: ResolvedForeignKey) -> bool:
    if fk.auto_index:
        return True
    fk_cols = fk.columns
    pk_cols = tuple(n for n in table.__pg_column_order__ if table.__pg_columns__[n].primary_key)
    if len(fk_cols) <= len(pk_cols) and pk_cols[: len(fk_cols)] == fk_cols:
        return True
    for uq in table.__pg_resolved_uniques__:
        if len(fk_cols) <= len(uq.columns) and uq.columns[: len(fk_cols)] == fk_cols:
            return True
    for idx in table.__pg_resolved_indexes__:
        if (
            idx.where_sql is None
            and len(fk_cols) <= len(idx.columns)
            and idx.columns[: len(fk_cols)] == fk_cols
        ):
            return True
    return len(fk_cols) == 1 and table.__pg_columns__[fk_cols[0]].unique


def _qualifier_of(table_like: AnyTable) -> str:
    return getattr(table_like, "__pg_alias__", None) or table_like.__pg_table__


def _base_table(table_like: AnyTable) -> AnyTable:
    base, _ = unwrap_table_alias(table_like)
    return base


def has_fk_relation(existing_tables: tuple[AnyTable, ...], target: AnyTable) -> bool:
    """Whether any foreign key links `target` with one of `existing_tables` (either direction)."""
    return bool(_fk_candidates(existing_tables, target))


def _fk_candidates(existing_tables: tuple[AnyTable, ...], target: AnyTable) -> list[_FkCandidate]:
    target_base = _base_table(target)
    target_qual = _qualifier_of(target)
    candidates: list[_FkCandidate] = []
    for left in existing_tables:
        candidates.extend(_ancestor_fk_candidates(left, target))
        left_base = _base_table(left)
        left_qual = _qualifier_of(left)
        for fk in target_base.__pg_resolved_fks__:
            if (fk.ref_schema, fk.ref_table) == (left_base.__pg_schema__, left_base.__pg_table__):
                lint_msg = (
                    None
                    if _is_fk_indexed(target_base, fk)
                    else (
                        f"JoinLint: joining {left_qual!r} -> {target_qual!r} "
                        f"on unindexed FK ({', '.join(fk.columns)}). Enable auto_index=True or "
                        "call .allow_seq_scan(reason=...)."
                    )
                )
                candidates.append(
                    _FkCandidate(
                        left_table=left_qual,
                        left_cols=fk.ref_columns,
                        target_table=target_qual,
                        target_cols=fk.columns,
                        fk_owner_qual=target_qual,
                        fk_local_cols=fk.columns,
                        lint_msg=lint_msg,
                    )
                )

        for fk in left_base.__pg_resolved_fks__:
            if (fk.ref_schema, fk.ref_table) == (
                target_base.__pg_schema__,
                target_base.__pg_table__,
            ):
                candidates.append(
                    _FkCandidate(
                        left_table=left_qual,
                        left_cols=fk.columns,
                        target_table=target_qual,
                        target_cols=fk.ref_columns,
                        fk_owner_qual=left_qual,
                        fk_local_cols=fk.columns,
                        lint_msg=None,
                    )
                )

    return candidates


def _ancestor_fk_candidates(left: AnyTable, target: AnyTable) -> list[_FkCandidate]:
    """Foreign keys a joined-table subtype inherits: they live on its ancestors' tables."""
    target_base, target_alias = unwrap_table_alias(target)
    left_base = _base_table(left)
    left_qual = _qualifier_of(left)
    out: list[_FkCandidate] = []
    cur = target_base
    while isinstance(cur.__pg_inheritance__, CtiSubtypeInfo):
        anc = cur = cur.__pg_inheritance__.parent
        if anc is left_base:
            continue
        anc_qual = cti_qualifier(target_alias, anc.__pg_table__, target_base.__pg_table__)
        for fk in anc.__pg_resolved_fks__:
            if (fk.ref_schema, fk.ref_table) != (left_base.__pg_schema__, left_base.__pg_table__):
                continue
            out.append(
                _FkCandidate(
                    left_table=left_qual,
                    left_cols=fk.ref_columns,
                    target_table=anc_qual,
                    target_cols=fk.columns,
                    fk_owner_qual=anc_qual,
                    fk_local_cols=fk.columns,
                    lint_msg=None
                    if _is_fk_indexed(anc, fk)
                    else (
                        f"JoinLint: joining {left_qual!r} -> {anc_qual!r} on unindexed FK "
                        f"({', '.join(fk.columns)}). Enable auto_index=True or call "
                        ".allow_seq_scan(reason=...)."
                    ),
                )
            )
    return out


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
    if isinstance(table.__pg_inheritance__, CtiSubtypeInfo):
        return table.__pg_own_columns__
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
