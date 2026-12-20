from collections.abc import Collection, Sequence
from dataclasses import dataclass

from pgdorm.enums import JoinKind
from pgdorm.model import (
    AnyTable,
    ColBase,
    ResolvedForeignKey,
    StiVariantInfo,
    unwrap_table_alias,
)
from pgdorm.query._clauses._joins import (
    JoinLintError,
    JoinSpec,
    OnJoin,
    TableSource,
    UsingJoin,
)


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
    via: ColBase | Sequence[ColBase],
    existing_tables: tuple[AnyTable, ...],
    target_qual: str,
) -> list[_FkCandidate]:
    via_cols = (via,) if isinstance(via, ColBase) else tuple(via)
    if not via_cols or not all(isinstance(c, ColBase) for c in via_cols):
        raise TypeError("join(via=...) expects a Col or non-empty sequence of Col references")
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
    via: ColBase | Sequence[ColBase] | None = None,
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
