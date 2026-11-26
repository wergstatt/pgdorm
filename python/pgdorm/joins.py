from dataclasses import dataclass
from typing import Any

from pgdorm.expr import JoinKind
from pgdorm.table import Table


class JoinLintError(ValueError):
    """Raised on unindexed FKs, violated `require_using=True`, or ambiguous FKs."""


@dataclass(frozen=True, slots=True)
class JoinSpec:
    kind: JoinKind
    target: type[Table]
    using_cols: tuple[str, ...] | None
    on_pairs: tuple[tuple[str, str, str, str], ...] | None
    lint_warning: str | None = None


def _is_fk_indexed(table: type[Table], fk: dict[str, Any]) -> bool:
    if fk.get("auto_index", True):
        return True
    fk_cols = fk["columns"]
    pk_cols = [n for n in table.__pg_column_order__ if table.__pg_columns__[n].primary_key]
    if len(fk_cols) <= len(pk_cols) and pk_cols[: len(fk_cols)] == fk_cols:
        return True
    return len(fk_cols) == 1 and table.__pg_columns__[fk_cols[0]].unique


def resolve_join(
    existing_tables: tuple[type[Table], ...],
    target: type[Table],
    *,
    kind: JoinKind,
    require_using: bool,
) -> JoinSpec:
    for left in existing_tables:
        for fk in target.__pg_resolved_fks__:
            if fk["ref_table"] == left.__pg_table__:
                t_cols: list[str] = fk["columns"]
                l_cols: list[str] = fk["ref_columns"]
                lint_msg = (
                    None
                    if _is_fk_indexed(target, fk)
                    else (
                        f"JoinLint: joining {left.__pg_table__!r} -> {target.__pg_table__!r} "
                        f"on unindexed FK ({', '.join(t_cols)}). Enable auto_index=True or call "
                        ".allow_seq_scan(reason=...)."
                    )
                )
                if t_cols == l_cols:
                    return JoinSpec(kind, target, tuple(t_cols), None, lint_msg)
                if require_using:
                    raise JoinLintError(
                        f"JoinLint(require_using=True): cannot use USING between "
                        f"{left.__pg_table__}({', '.join(l_cols)}) and "
                        f"{target.__pg_table__}({', '.join(t_cols)}) — column names differ"
                    )
                pairs = tuple(
                    (left.__pg_table__, lc, target.__pg_table__, tc)
                    for lc, tc in zip(l_cols, t_cols, strict=True)
                )
                return JoinSpec(kind, target, None, pairs, lint_msg)

        for fk in left.__pg_resolved_fks__:
            if fk["ref_table"] == target.__pg_table__:
                l_cols = fk["columns"]
                t_cols = fk["ref_columns"]
                if l_cols == t_cols:
                    return JoinSpec(kind, target, tuple(l_cols), None, None)
                if require_using:
                    raise JoinLintError(
                        f"JoinLint(require_using=True): cannot use USING between "
                        f"{left.__pg_table__}({', '.join(l_cols)}) and "
                        f"{target.__pg_table__}({', '.join(t_cols)}) — column names differ"
                    )
                pairs = tuple(
                    (left.__pg_table__, lc, target.__pg_table__, tc)
                    for lc, tc in zip(l_cols, t_cols, strict=True)
                )
                return JoinSpec(kind, target, None, pairs, None)

    raise JoinLintError(
        f"No foreign key relationship found between "
        f"{[t.__pg_table__ for t in existing_tables]} and {target.__pg_table__!r}"
    )
