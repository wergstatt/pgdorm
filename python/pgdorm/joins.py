from dataclasses import dataclass
from typing import Any

from pgdorm.columns import Col
from pgdorm.expr import JoinKind
from pgdorm.table import Table
from pgdorm.types import ResolvedForeignKey


class JoinLintError(ValueError):
    """Raised on unindexed FKs, violated `require_using=True`, or ambiguous FKs."""


@dataclass(frozen=True, kw_only=True, slots=True)
class JoinSpec:
    kind: JoinKind
    target: type[Table]
    using_cols: tuple[str, ...] | None = None
    on_pairs: tuple[tuple[str, str, str, str], ...] | None = None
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


def resolve_join(
    existing_tables: tuple[type[Table], ...],
    target: type[Table],
    *,
    kind: JoinKind,
    on: Col[Any] | tuple[Col[Any], ...] | None = None,
    require_using: bool,
) -> JoinSpec:
    candidates: list[_FkCandidate] = []
    for left in existing_tables:
        for fk in target.__pg_resolved_fks__:
            if fk.ref_table == left.__pg_table__:
                lint_msg = (
                    None
                    if _is_fk_indexed(target, fk)
                    else (
                        f"JoinLint: joining {left.__pg_table__!r} -> {target.__pg_table__!r} "
                        f"on unindexed FK ({', '.join(fk.columns)}). Enable auto_index=True or "
                        "call .allow_seq_scan(reason=...)."
                    )
                )
                candidates.append(
                    _FkCandidate(
                        left_table=left.__pg_table__,
                        left_cols=fk.ref_columns,
                        target_table=target.__pg_table__,
                        target_cols=fk.columns,
                        fk_owner=target.__pg_table__,
                        fk_local_cols=fk.columns,
                        lint_msg=lint_msg,
                    )
                )

        for fk in left.__pg_resolved_fks__:
            if fk.ref_table == target.__pg_table__:
                candidates.append(
                    _FkCandidate(
                        left_table=left.__pg_table__,
                        left_cols=fk.columns,
                        target_table=target.__pg_table__,
                        target_cols=fk.ref_columns,
                        fk_owner=left.__pg_table__,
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
                f"{[t.__pg_table__ for t in existing_tables]} and {target.__pg_table__!r}"
            )

    if not candidates:
        raise JoinLintError(
            f"No foreign key relationship found between "
            f"{[t.__pg_table__ for t in existing_tables]} and {target.__pg_table__!r}"
        )

    if len(candidates) > 1:
        choices = ", ".join(c.describe() for c in candidates)
        raise JoinLintError(
            f"JoinLint: ambiguous join between {[t.__pg_table__ for t in existing_tables]} "
            f"and {target.__pg_table__!r} — {len(candidates)} foreign keys match: {choices}. "
            "Disambiguate with .join(..., on=<Col>)."
        )

    chosen = candidates[0]
    if chosen.left_cols == chosen.target_cols:
        return JoinSpec(
            kind=kind,
            target=target,
            using_cols=chosen.left_cols,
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
    return JoinSpec(kind=kind, target=target, on_pairs=pairs, lint_warning=chosen.lint_msg)
