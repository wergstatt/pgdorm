"""Join AST nodes, FK resolution, USING-collision detection, and index-coverage linting."""

from collections.abc import Sequence
from dataclasses import dataclass

from pgdorm.enums import AsofDirection, JoinKind, LateralJoinKind
from pgdorm.model import (
    ColBase,
    ExprBase,
    OrderSpec,
    Table,
    TableAlias,
    TypeTable,
    TypeTableAlias,
)
from pgdorm.query._ast._sources import (
    AnyCte,
    AnyTableLike,
    LateralSource,
    UnnestSource,
    is_concrete_table,
    source_alias_name,
    unwrap_table_cls,
)
from pgdorm.query._clauses import JoinLintError


@dataclass(frozen=True, kw_only=True, slots=True)
class ResolvedJoinPair:
    """Single resolved FK join condition between an existing source and target table."""

    left_alias: str
    left_cols: tuple[str, ...]
    right_alias: str
    right_cols: tuple[str, ...]
    use_using: bool
    fk_table: type[Table | TypeTable] | None = None
    fk_cols: tuple[str, ...] = ()
    fk_auto_index: bool = True


@dataclass(frozen=True, kw_only=True, slots=True)
class JoinSpec:
    """Standard `JOIN` / `LEFT JOIN` / `RIGHT JOIN` / `FULL JOIN` / `CROSS JOIN` AST node."""

    target: AnyTableLike | AnyCte | UnnestSource
    kind: JoinKind = JoinKind.INNER
    on_expr: ExprBase | None = None
    using_cols: tuple[str, ...] = ()
    resolved_pair: ResolvedJoinPair | None = None
    extra_on: tuple[ExprBase, ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class LateralJoinSpec:
    """`LEFT|INNER|CROSS JOIN LATERAL (...) AS alias [ON ...]` AST node."""

    source: LateralSource
    kind: LateralJoinKind = LateralJoinKind.LEFT
    on_expr: ExprBase | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class SemiAntiJoinSpec:
    """`semi_join` / `anti_join` / `every_join` existential predicate AST node."""

    target: AnyTableLike
    negated: bool = False
    universal: bool = False
    require_non_empty: bool = False
    where_expr: ExprBase | None = None
    on_expr: ExprBase | None = None
    resolved_pair: ResolvedJoinPair | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class AsofJoinSpec:
    """Temporal `asof_join` (`LEFT|INNER JOIN LATERAL (... ORDER BY ... LIMIT 1)`)."""

    target: AnyTableLike
    by_pairs: tuple[tuple[ExprBase, ColBase], ...]
    on_at_left: ExprBase
    on_at_right: ColBase
    direction: AsofDirection = AsofDirection.BACKWARD
    tolerance: object | None = None
    where_expr: ExprBase | None = None
    kind: LateralJoinKind = LateralJoinKind.LEFT


@dataclass(frozen=True, kw_only=True, slots=True)
class KnnJoinSpec:
    """Nearest-neighbor two-way `UNION ALL` lateral join (`knn_join`)."""

    target: AnyTableLike
    by_pairs: tuple[tuple[ExprBase, ColBase], ...]
    on_at_left: ExprBase
    on_at_right: ColBase
    k: int = 1
    max_distance: object | None = None
    where_expr: ExprBase | None = None
    kind: LateralJoinKind = LateralJoinKind.LEFT


@dataclass(frozen=True, kw_only=True, slots=True)
class IncludeSpec:
    """1:N or M:N `Select.include(...)` child-collection AST node."""

    target: AnyTableLike
    alias: str
    through: AnyTableLike | None = None
    on_expr: ExprBase | None = None
    where_expr: ExprBase | None = None
    order_by: tuple[OrderSpec, ...] = ()
    limit: int | None = None
    parent_alias: str | None = None
    parent_cols: tuple[str, ...] = ()
    child_cols: tuple[str, ...] = ()
    through_parent_cols: tuple[str, ...] = ()
    through_child_cols: tuple[str, ...] = ()
    through_target_cols: tuple[str, ...] = ()
    fk_table: type[Table | TypeTable] | None = None
    fk_cols: tuple[str, ...] = ()
    fk_auto_index: bool = True


def _table_schema_and_name(tbl: type[Table | TypeTable]) -> tuple[str | None, str]:
    if getattr(tbl, "__pg_temp_mode__", None):
        return ("pg_temp", str(getattr(tbl, "__pg_table__", tbl.__name__.lower())))
    return (
        getattr(tbl, "__pg_schema__", None),
        str(getattr(tbl, "__pg_table__", tbl.__name__.lower())),
    )


def _all_fks_of(tbl: type[Table | TypeTable]) -> tuple[object, ...]:
    resolved = tuple(getattr(tbl, "__pg_resolved_fks__", ()))
    logical = tuple(getattr(tbl, "__pg_logical_fks__", ()))
    return (*resolved, *logical)


def _fk_targets_table(fk: object, target_tbl: type[Table | TypeTable]) -> bool:
    t_schema, t_name = _table_schema_and_name(target_tbl)
    ref_table = str(getattr(fk, "ref_table", ""))
    if ref_table != t_name:
        return False
    ref_schema = getattr(fk, "ref_schema", None)
    return ref_schema == t_schema or (ref_schema is None and t_schema is None)


def _cols_have_prefix(candidate: tuple[str, ...], needed: tuple[str, ...]) -> bool:
    return len(candidate) >= len(needed) and candidate[: len(needed)] == needed


def _is_non_partial_btree_prefix(idx: object, needed: tuple[str, ...]) -> bool:
    if getattr(idx, "where_sql", None) is not None:
        return False
    method = str(getattr(idx, "using", "btree") or "btree").lower()
    return method == "btree" and _cols_have_prefix(tuple(getattr(idx, "columns", ())), needed)


def is_cols_indexed_btree(
    tbl: type[Table | TypeTable],
    cols: Sequence[str],
    *,
    auto_index: bool = False,
) -> bool:
    """Return True if `cols` is a leftmost prefix of a non-partial B-tree/PK/UNIQUE index."""
    needed = tuple(cols)
    if auto_index or not needed:
        return True
    pk_cols: tuple[str, ...] = tuple(getattr(tbl, "__pg_pk_order__", ()))
    if _cols_have_prefix(pk_cols, needed):
        return True
    if len(needed) == 1:
        col_obj = getattr(tbl, "__pg_columns__", {}).get(needed[0])
        if col_obj is not None and getattr(col_obj, "unique", False):
            return True
    if any(
        _cols_have_prefix(tuple(getattr(uq, "columns", ())), needed)
        for uq in getattr(tbl, "__pg_resolved_uniques__", ())
    ):
        return True
    return any(
        _is_non_partial_btree_prefix(idx, needed)
        for idx in getattr(tbl, "__pg_resolved_indexes__", ())
    )


def _find_fk_candidates(
    existing: Sequence[tuple[str, AnyTableLike]],
    target: AnyTableLike,
    via_cols: tuple[ColBase, ...] | None,
) -> list[ResolvedJoinPair]:
    target_tbl = unwrap_table_cls(target)
    target_alias = source_alias_name(target)
    is_aliased = isinstance(target, (TableAlias, TypeTableAlias))
    via_owner, via_alias, via_names = _parse_via(via_cols)
    matches: list[ResolvedJoinPair] = []
    for src_alias, src_obj in existing:
        if not is_concrete_table(src_obj):
            continue
        src_tbl = unwrap_table_cls(src_obj)
        src_aliased = isinstance(src_obj, (TableAlias, TypeTableAlias))
        _collect_directional_fks(
            matches,
            src_alias=src_alias,
            src_tbl=src_tbl,
            target_alias=target_alias,
            target_tbl=target_tbl,
            via_spec=(via_owner, via_alias, via_names),
            allow_using=not (is_aliased or src_aliased),
        )
    return matches


def _parse_via(
    via_cols: tuple[ColBase, ...] | None,
) -> tuple[type[Table | TypeTable] | None, str | None, tuple[str, ...] | None]:
    if via_cols is None:
        return None, None, None
    owners = {getattr(c, "owner", None) for c in via_cols}
    if len(owners) != 1:
        raise JoinLintError("join(via=...) columns must belong to a single table")
    aliases = {getattr(c, "table_alias", None) for c in via_cols}
    if len(aliases) != 1:
        raise JoinLintError("join(via=...) columns must share a single table alias")
    return next(iter(owners)), next(iter(aliases)), tuple(c.name for c in via_cols)


def _fk_matches_via(
    owner_tbl: type[Table | TypeTable],
    owner_alias: str,
    peer_tbl: type[Table | TypeTable],
    fk_cols: tuple[str, ...],
    via_spec: tuple[object | None, str | None, tuple[str, ...] | None],
) -> bool:
    via_owner, via_alias, via_names = via_spec
    if via_names is None:
        return True
    if via_owner is not owner_tbl or fk_cols != via_names:
        return False
    if via_alias is not None:
        return via_alias == owner_alias
    if owner_tbl is peer_tbl:
        default_alias = str(getattr(owner_tbl, "__pg_table__", owner_tbl.__name__.lower()))
        return owner_alias == default_alias
    return True


def _matching_fks(
    owner_tbl: type[Table | TypeTable],
    owner_alias: str,
    peer_tbl: type[Table | TypeTable],
    via_spec: tuple[object | None, str | None, tuple[str, ...] | None],
) -> list[tuple[tuple[str, ...], tuple[str, ...], bool]]:
    out: list[tuple[tuple[str, ...], tuple[str, ...], bool]] = []
    for fk in _all_fks_of(owner_tbl):
        if not _fk_targets_table(fk, peer_tbl):
            continue
        fk_cols = tuple(getattr(fk, "columns", ()))
        if not _fk_matches_via(owner_tbl, owner_alias, peer_tbl, fk_cols, via_spec):
            continue
        ref_cols = tuple(getattr(fk, "ref_columns", ()))
        out.append((fk_cols, ref_cols, bool(getattr(fk, "auto_index", True))))
    return out


def _collect_directional_fks(
    matches: list[ResolvedJoinPair],
    *,
    src_alias: str,
    src_tbl: type[Table | TypeTable],
    target_alias: str,
    target_tbl: type[Table | TypeTable],
    via_spec: tuple[object | None, str | None, tuple[str, ...] | None],
    allow_using: bool,
) -> None:
    for fk_cols, ref_cols, _ in _matching_fks(src_tbl, src_alias, target_tbl, via_spec):
        matches.append(
            ResolvedJoinPair(
                left_alias=src_alias,
                left_cols=fk_cols,
                right_alias=target_alias,
                right_cols=ref_cols,
                use_using=allow_using and fk_cols == ref_cols,
                fk_table=src_tbl,
                fk_cols=fk_cols,
                fk_auto_index=True,
            )
        )
    for fk_cols, ref_cols, auto_idx in _matching_fks(target_tbl, target_alias, src_tbl, via_spec):
        matches.append(
            ResolvedJoinPair(
                left_alias=src_alias,
                left_cols=ref_cols,
                right_alias=target_alias,
                right_cols=fk_cols,
                use_using=allow_using and fk_cols == ref_cols,
                fk_table=target_tbl,
                fk_cols=fk_cols,
                fk_auto_index=auto_idx,
            )
        )


def resolve_fk_join(
    existing: Sequence[tuple[str, AnyTableLike]],
    target: AnyTableLike,
    *,
    via: ColBase | Sequence[ColBase] | None = None,
    require_using: bool = False,
    uncoalesced_cols: set[str] | None = None,
) -> ResolvedJoinPair:
    """Resolve an unambiguous FK join pair between `existing` sources and `target`."""
    via_cols = _normalize_via_arg(via)
    matches = _find_fk_candidates(existing, target, via_cols)
    if not matches:
        _raise_no_fk_error(existing, target, via_cols)
    if len(matches) > 1:
        desc = ", ".join(
            f"{m.right_alias}({', '.join(m.right_cols)}) -> "
            f"{m.left_alias}({', '.join(m.left_cols)})"
            if m.fk_table is unwrap_table_cls(target)
            else f"{m.left_alias}({', '.join(m.left_cols)}) -> "
            f"{m.right_alias}({', '.join(m.right_cols)})"
            for m in matches
        )
        raise JoinLintError(f"ambiguous join to {source_alias_name(target)}: {desc}; pass via=...")
    pair = matches[0]
    use_using = pair.use_using
    if use_using and uncoalesced_cols and any(c in uncoalesced_cols for c in pair.right_cols):
        use_using = False
    if require_using and not use_using:
        raise JoinLintError(
            f"JoinLint(require_using=True): join to {source_alias_name(target)} cannot use USING "
            "(aliased, mismatched column names, or uncoalesced column collision)"
        )
    return ResolvedJoinPair(
        left_alias=pair.left_alias,
        left_cols=pair.left_cols,
        right_alias=pair.right_alias,
        right_cols=pair.right_cols,
        use_using=use_using,
        fk_table=pair.fk_table,
        fk_cols=pair.fk_cols,
        fk_auto_index=pair.fk_auto_index,
    )


def _normalize_via_arg(via: ColBase | Sequence[ColBase] | None) -> tuple[ColBase, ...] | None:
    if via is None:
        return None
    if isinstance(via, ColBase):
        return (via,)
    if isinstance(via, Sequence) and not isinstance(via, (str, bytes)) and len(via) > 0:
        cols = tuple(via)
        if all(isinstance(c, ColBase) for c in cols):
            return cols
    raise TypeError("join(via=...) expects a Col or non-empty sequence of Col descriptors")


def _raise_no_fk_error(
    existing: Sequence[tuple[str, AnyTableLike]],
    target: AnyTableLike,
    via_cols: tuple[ColBase, ...] | None,
) -> None:
    target_name = source_alias_name(target)
    if via_cols is not None:
        # Check if the caller accidentally passed the parent PK column instead of child FK column.
        all_candidates = _find_fk_candidates(existing, target, None)
        via_names = tuple(c.name for c in via_cols)
        for cand in all_candidates:
            if via_names in (cand.right_cols, cand.left_cols):
                fk_tbl = cand.fk_table
                fk_tbl_name = (
                    getattr(fk_tbl, "__pg_table__", "") if fk_tbl is not None else cand.left_alias
                )
                fk_hint = ", ".join(f"{fk_tbl_name}.{c}" for c in cand.fk_cols)
                raise JoinLintError(
                    f"No foreign key matching via={via_names}; join(via=...) expects the child "
                    f"FK column (try omitting via= or passing via={fk_hint})"
                )
        raise JoinLintError(f"No foreign key matching via={via_names} for join to {target_name}")
    raise JoinLintError(f"No foreign key relationship between existing sources and {target_name}")


def lint_join_pair_indexed(pair: ResolvedJoinPair, *, allow_seq_scan: bool) -> None:
    """Raise `JoinLintError` if joining on an unindexed child FK without `allow_seq_scan`."""
    if allow_seq_scan or pair.fk_table is None:
        return
    if not is_cols_indexed_btree(pair.fk_table, pair.fk_cols, auto_index=pair.fk_auto_index):
        tbl_name = getattr(pair.fk_table, "__pg_table__", pair.fk_table.__name__)
        cols = ", ".join(pair.fk_cols)
        raise JoinLintError(
            f"Join hits unindexed FK {tbl_name}({cols}); add an index or call "
            ".allow_seq_scan(reason=...)"
        )
