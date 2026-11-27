from dataclasses import dataclass
from typing import Any, Literal, Protocol

from pgdorm.schema import Col, Expr, ResolvedForeignKey, Table

JoinKind = Literal["inner", "left"]


class CteTarget(Protocol):
    """Structural protocol satisfied by `Cte` and `CteRef` for pure-ORM CTE queries & joins."""

    @property
    def __pg_is_cte__(self) -> bool: ...

    @property
    def name(self) -> str: ...

    def col(self, col_name: str) -> Expr: ...


class JoinLintError(ValueError):
    """Raised on unindexed FKs, violated `require_using=True`, or ambiguous FKs."""


@dataclass(frozen=True, kw_only=True, slots=True)
class TableSource:
    table: type[Table]
    alias: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class CteSource:
    name: str


@dataclass(frozen=True, kw_only=True, slots=True)
class ScalarSource:
    pass


type FromSource = TableSource | CteSource | ScalarSource
type JoinTarget = TableSource | CteSource


@dataclass(frozen=True, kw_only=True, slots=True)
class UsingJoin:
    cols: tuple[str, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class OnJoin:
    pairs: tuple[tuple[str, str, str, str], ...]


type JoinPredicate = UsingJoin | OnJoin


@dataclass(frozen=True, kw_only=True, slots=True)
class JoinSpec:
    kind: JoinKind
    target: JoinTarget
    predicate: JoinPredicate
    lint_warning: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class _FkCandidate:
    left_table: str
    left_cols: tuple[str, ...]
    target_table: str
    target_cols: tuple[str, ...]
    fk_owner: str
    fk_local_cols: tuple[str, ...]
    lint_msg: str | None

    def describe(self) -> str:
        if self.fk_owner == self.target_table:
            return (
                f"{self.target_table}({', '.join(self.target_cols)}) -> "
                f"{self.left_table}({', '.join(self.left_cols)})"
            )
        return (
            f"{self.left_table}({', '.join(self.left_cols)}) -> "
            f"{self.target_table}({', '.join(self.target_cols)})"
        )


def _is_fk_indexed(table: type[Table], fk: ResolvedForeignKey) -> bool:
    if fk.auto_index:
        return True
    fk_cols = fk.columns
    pk_cols = tuple(n for n in table.__pg_column_order__ if table.__pg_columns__[n].primary_key)
    if len(fk_cols) <= len(pk_cols) and pk_cols[: len(fk_cols)] == fk_cols:
        return True
    for uq in table.__pg_resolved_uniques__:
        if len(fk_cols) <= len(uq.columns) and uq.columns[: len(fk_cols)] == fk_cols:
            return True
    return len(fk_cols) == 1 and table.__pg_columns__[fk_cols[0]].unique


def _qualifier_of(table_like: type[Table]) -> str:
    return getattr(table_like, "__pg_alias__", None) or table_like.__pg_table__


def _base_table(table_like: Any) -> type[Table]:
    return getattr(table_like, "__pg_alias_target__", table_like)


def resolve_join(
    existing_tables: tuple[type[Table], ...],
    target: type[Table],
    *,
    kind: JoinKind,
    on: Col[Any] | tuple[Col[Any], ...] | None = None,
    require_using: bool,
) -> JoinSpec:
    target_alias: str | None = getattr(target, "__pg_alias__", None)
    target_base = _base_table(target)
    target_qual = _qualifier_of(target)

    # Explicit 2-column cross-table predicate `on=(left_col, right_col)` for self-joins & aliases.
    if (
        isinstance(on, tuple)
        and len(on) == 2
        and isinstance(on[0], Col)
        and isinstance(on[1], Col)
        and on[0].qualifier != on[1].qualifier
    ):
        left_col, right_col = on
        if left_col.qualifier == target_qual:
            left_col, right_col = right_col, left_col
        if right_col.qualifier != target_qual:
            raise JoinLintError(
                f"join(on=({left_col.qualifier}.{left_col.name}, "
                f"{right_col.qualifier}.{right_col.name})) does not reference "
                f"target {target_qual!r}"
            )
        # Verify an FK backs this join pair and check FK index hygiene.
        lint_msg: str | None = None
        left_base_tbl = _base_table(left_col.owner)
        for fk in left_base_tbl.__pg_resolved_fks__:
            if fk.columns == (left_col.name,) and fk.ref_table == target_base.__pg_table__:
                if not _is_fk_indexed(left_base_tbl, fk):
                    lint_msg = (
                        f"JoinLint: joining {left_col.qualifier!r} -> {target_qual!r} "
                        f"on unindexed FK ({left_col.name}). Enable auto_index=True or "
                        "call .allow_seq_scan(reason=...)."
                    )
                break
        if require_using:
            raise JoinLintError(
                f"JoinLint(require_using=True): explicit aliased/self-join on "
                f"{left_col.qualifier}.{left_col.name} = {right_col.qualifier}.{right_col.name} "
                "cannot use USING"
            )
        return JoinSpec(
            kind=kind,
            target=TableSource(table=target_base, alias=target_alias),
            predicate=OnJoin(
                pairs=((left_col.qualifier, left_col.name, right_col.qualifier, right_col.name),)
            ),
            lint_warning=lint_msg,
        )

    candidates: list[_FkCandidate] = []
    for left in existing_tables:
        left_base = _base_table(left)
        left_qual = _qualifier_of(left)
        for fk in target_base.__pg_resolved_fks__:
            if fk.ref_table == left_base.__pg_table__:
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
                        fk_owner=target_base.__pg_table__,
                        fk_local_cols=fk.columns,
                        lint_msg=lint_msg,
                    )
                )

        for fk in left_base.__pg_resolved_fks__:
            if fk.ref_table == target_base.__pg_table__:
                candidates.append(
                    _FkCandidate(
                        left_table=left_qual,
                        left_cols=fk.columns,
                        target_table=target_qual,
                        target_cols=fk.ref_columns,
                        fk_owner=left_base.__pg_table__,
                        fk_local_cols=fk.columns,
                        lint_msg=None,
                    )
                )

    if on is not None:
        on_cols = (on,) if isinstance(on, Col) else tuple(on)
        if not on_cols or not all(isinstance(c, Col) for c in on_cols):
            raise TypeError("join(on=...) expects a Col or non-empty tuple of Col references")
        owners = {c.owner.__pg_table__ for c in on_cols}
        if len(owners) != 1:
            raise JoinLintError("join(on=...) columns must belong to a single table")
        on_owner = next(iter(owners))
        on_names = tuple(c.name for c in on_cols)
        candidates = [
            c for c in candidates if c.fk_owner == on_owner and c.fk_local_cols == on_names
        ]
        if not candidates:
            raise JoinLintError(
                f"No foreign key matching on={on_owner}({', '.join(on_names)}) found between "
                f"{[_qualifier_of(t) for t in existing_tables]} and {target_qual!r}"
            )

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
            "Disambiguate with .join(..., on=<Col>)."
        )

    chosen = candidates[0]
    if target_alias is None and chosen.left_cols == chosen.target_cols:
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
            f"{chosen.target_table}({', '.join(chosen.target_cols)}) — column names differ"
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
