from collections.abc import Mapping, Sequence

from pgdorm.enums import _require_enum
from pgdorm.migrate._assimilate._adoption_impacts import detect_rename_impacts
from pgdorm.migrate._assimilate._adoption_models import (
    AdoptionImpactWarning,
    AdoptionMap,
    AdoptionPlan,
    TableMapping,
    assimilate_column_name,
    assimilate_table_name,
    choose_pk_strategy,
    is_legacy_uuid_default,
    is_legacy_uuid_pk,
    is_serial_pk,
    singularize_ident,
)
from pgdorm.migrate._assimilate._adoption_ops import build_adoption_ops, validate_adoption_map
from pgdorm.migrate._assimilate._audit import TypeTableCandidate, is_legacy_migration_table
from pgdorm.migrate._catalog import (
    PG_MAX_IDENT_BYTES,
    FkSnapshot,
    SchemaSnapshot,
    TableSnapshot,
    clamp_pg_ident,
)
from pgdorm.migrate.enums import PkStrategy, ScaffoldMode, SurrogatePkType

__all__ = [
    "AdoptionImpactWarning",
    "AdoptionMap",
    "AdoptionPlan",
    "TableMapping",
    "assimilate_column_name",
    "assimilate_table_name",
    "build_adoption_ops",
    "detect_rename_impacts",
    "is_legacy_uuid_default",
    "singularize_ident",
    "suggest_adoption_map",
    "validate_adoption_map",
]


def _unique_target_name(src: str, *, is_tt: bool, used_targets: set[str]) -> str:
    base_target = clamp_pg_ident(assimilate_table_name(src, as_type_table=is_tt))
    target = base_target
    suffix = 2
    while target in used_targets:
        raw = (
            f"{base_target.removesuffix('_type')}_{suffix}_type"
            if is_tt
            else f"{base_target}_{suffix}"
        )
        target = clamp_pg_ident(raw)
        suffix += 1
    used_targets.add(target)
    return target


def _disambiguate_legacy_col(pk_target: str, taken: set[str]) -> str:
    cand = clamp_pg_ident(f"legacy_{pk_target}")
    suffix = 2
    while cand in taken:
        cand = clamp_pg_ident(f"legacy_{pk_target}_{suffix}")
        suffix += 1
    taken.add(cand)
    return cand


def _suggest_column_renames(
    tbl: TableSnapshot,
    *,
    target: str,
    strat: PkStrategy,
    code_column: str | None,
) -> dict[str, str]:
    pk_target = clamp_pg_ident(f"{target}_id")
    pk_will_claim = (
        strat is PkStrategy.RENAME
        and any(c.primary_key and c.name != pk_target for c in tbl.columns)
    ) or (
        strat is PkStrategy.ADD_SURROGATE
        and any(assimilate_column_name(c.name) == pk_target for c in tbl.columns)
    )
    taken = {assimilate_column_name(c.name) for c in tbl.columns}
    if pk_will_claim:
        taken.add(pk_target)
    cmap: dict[str, str] = {}
    for col in tbl.columns:
        new_c = assimilate_column_name(col.name)
        if strat is PkStrategy.RENAME and col.primary_key:
            new_c = pk_target
        elif pk_will_claim and not col.primary_key and new_c == pk_target:
            new_c = _disambiguate_legacy_col(pk_target, taken)
        elif code_column is not None and col.name == code_column:
            new_c = "code"
        if new_c != col.name:
            cmap[col.name] = new_c
    return cmap


def _is_direct_fk_match(fk_col: str, ref_table: str) -> bool:
    return fk_col in (f"{ref_table}_id", f"{singularize_ident(ref_table)}_id")


def _fk_sort_key(fk: FkSnapshot) -> int:
    return 0 if len(fk.columns) == 1 and _is_direct_fk_match(fk.columns[0], fk.ref_table) else 1


def _dedup_fk_role(role: str, proj_ref_col: str) -> str:
    if not role:  # pragma: no cover - callers only pass non-empty roles
        return ""
    ref_stem = proj_ref_col.removesuffix("_id") if proj_ref_col.endswith("_id") else proj_ref_col
    role_tokens = role.split("_")
    ref_tokens = ref_stem.split("_")
    for k in range(min(len(role_tokens), len(ref_tokens)), 0, -1):
        suffix_part = "_".join(role_tokens[-k:])
        prefix_part = "_".join(ref_tokens[:k])
        if suffix_part == prefix_part or singularize_ident(suffix_part) == prefix_part:
            return "_".join(role_tokens[:-k])
    return role


def _clamp_fk_ident(role: str, proj_ref_col: str) -> str:
    desired = f"{role}_{proj_ref_col}" if role else proj_ref_col
    if len(desired.encode("utf-8")) <= PG_MAX_IDENT_BYTES:
        return desired
    suffix_bytes = len(f"_{proj_ref_col}".encode())
    max_role = PG_MAX_IDENT_BYTES - suffix_bytes
    if max_role > 0:
        trimmed = role.encode("utf-8")[:max_role].decode("utf-8", errors="ignore").rstrip("_")
        if trimmed:  # pragma: no branch - non-empty role prefix
            return f"{trimmed}_{proj_ref_col}"
    return clamp_pg_ident(desired)


def _suggest_fk_col_name(
    cur_col: str,
    fk_col: str,
    ref_src: str,
    proj_ref_col: str,
    *,
    is_type_table: bool,
    taken: set[str],
) -> str | None:
    suffix = f"_{proj_ref_col}"
    if cur_col == proj_ref_col or (cur_col.endswith(suffix) and len(cur_col) > len(suffix)):
        return None
    if (is_type_table or _is_direct_fk_match(fk_col, ref_src)) and proj_ref_col not in taken:
        return proj_ref_col
    raw_role = (cur_col.removesuffix("_id") if proj_ref_col.endswith("_id") else cur_col).strip("_")
    role = _dedup_fk_role(raw_role, proj_ref_col)
    desired = _clamp_fk_ident(role, proj_ref_col)
    return None if desired in taken else desired


def _align_table_fks(
    tbl: TableSnapshot,
    schema: str,
    cmap: dict[str, str],
    col_maps: dict[str, dict[str, str]],
    target_by_src: dict[str, str],
    type_tables: frozenset[str],
) -> bool:
    changed = False
    taken = {cmap.get(c.name, c.name) for c in tbl.columns}
    # Prefer exact/singular name matches before fallback renames when multiple FKs exist.
    for fk in sorted(tbl.foreign_keys, key=_fk_sort_key):
        if (fk.ref_schema or schema) != schema or fk.ref_table not in target_by_src:
            continue
        ref_src = fk.ref_table
        ref_cmap = col_maps[ref_src]
        for fk_col, ref_col in zip(fk.columns, fk.ref_columns, strict=True):
            proj_ref_col = ref_cmap.get(ref_col, ref_col)
            cur_col = cmap.get(fk_col, fk_col)
            desired = _suggest_fk_col_name(
                cur_col,
                fk_col,
                ref_src,
                proj_ref_col,
                is_type_table=(ref_src in type_tables and len(fk.columns) == 1),
                taken=taken,
            )
            if desired is not None and desired != cur_col:
                taken.discard(cur_col)
                cmap[fk_col] = desired
                taken.add(desired)
                changed = True
    return changed


def _build_table_mapping(
    src: str,
    target: str,
    tbl: TableSnapshot,
    *,
    strat: PkStrategy,
    is_tt: bool,
    cmap: dict[str, str],
    modernize: bool,
    surrogate_pk: SurrogatePkType,
) -> TableMapping | None:
    mig_serial = not is_tt and strat is PkStrategy.RENAME and is_serial_pk(tbl)
    mig_uuid = modernize and not is_tt and strat is PkStrategy.RENAME and is_legacy_uuid_pk(tbl)
    eff_surrogate = surrogate_pk if strat is PkStrategy.ADD_SURROGATE else SurrogatePkType.BIGINT
    if not (
        target != src
        or cmap
        or is_tt
        or strat is PkStrategy.ADD_SURROGATE
        or mig_serial
        or mig_uuid
    ):
        return None
    return TableMapping(
        target=target,
        columns=cmap,
        as_type_table=is_tt,
        pk_strategy=strat,
        migrate_serial_to_identity=mig_serial,
        migrate_uuid_to_uuidv7=mig_uuid,
        surrogate_pk=eff_surrogate,
    )


def _align_all_table_fks(
    snapshot: SchemaSnapshot,
    col_maps: dict[str, dict[str, str]],
    target_by_src: dict[str, str],
    type_tables: frozenset[str],
) -> None:
    """Iteratively align FK columns until chained composite FKs converge."""
    for _ in range(len(target_by_src) + 1):
        changed = False
        for src in sorted(target_by_src):
            if _align_table_fks(
                snapshot.tables[src],
                snapshot.schema,
                col_maps[src],
                col_maps,
                target_by_src,
                type_tables,
            ):
                changed = True
        if not changed:
            break


def suggest_adoption_map(  # noqa: PLR0913
    snapshot: SchemaSnapshot,
    *,
    candidates: Sequence[TypeTableCandidate] = (),
    type_tables: frozenset[str] = frozenset(),
    promote_type_tables: bool = False,
    ignore_tables: frozenset[str] = frozenset(),
    enum_types: Mapping[str, Sequence[str]] = frozendict(),
    modernize: bool = False,
    surrogate_pk: SurrogatePkType = SurrogatePkType.BIGINT,
    mode: ScaffoldMode = ScaffoldMode.ASSIMILATE,
) -> AdoptionMap:
    """Propose an `AdoptionMap` normalizing legacy names and primary keys."""
    _require_enum(surrogate_pk, SurrogatePkType, param="surrogate_pk")
    _require_enum(mode, ScaffoldMode, param="mode")
    auto_ignore = set(ignore_tables) | {t for t in snapshot.tables if is_legacy_migration_table(t)}

    cand_by_table = {c.table: c for c in candidates}
    effective_type_tables = set(type_tables)
    if promote_type_tables:
        effective_type_tables.update(
            c.table
            for c in candidates
            if c.table.endswith(("_type", "_types"))
            and c.table in snapshot.tables
            and len(snapshot.tables[c.table].columns) <= 4
        )
    used_targets: set[str] = set()
    target_by_src: dict[str, str] = {}
    pk_strategy_by_src: dict[str, PkStrategy] = {}
    col_maps: dict[str, dict[str, str]] = {}

    for src in sorted(snapshot.tables):
        if src in auto_ignore:
            continue
        is_tt = src in effective_type_tables
        target = _unique_target_name(src, is_tt=is_tt, used_targets=used_targets)
        target_by_src[src] = target
        tbl = snapshot.tables[src]
        strat = choose_pk_strategy(tbl, target)
        pk_strategy_by_src[src] = strat
        code_col = cand_by_table[src].code_column if (is_tt and src in cand_by_table) else None
        col_maps[src] = _suggest_column_renames(
            tbl, target=target, strat=strat, code_column=code_col
        )

    frozen_type_tables = frozenset(effective_type_tables)
    _align_all_table_fks(snapshot, col_maps, target_by_src, frozen_type_tables)

    mappings: dict[str, TableMapping] = {}
    for src, target in target_by_src.items():
        tm = _build_table_mapping(
            src,
            target,
            snapshot.tables[src],
            strat=pk_strategy_by_src[src],
            is_tt=src in frozen_type_tables,
            cmap=col_maps[src],
            modernize=modernize,
            surrogate_pk=surrogate_pk,
        )
        if tm is not None:
            mappings[src] = tm

    return AdoptionMap(
        tables=mappings,
        ignore_tables=frozenset(auto_ignore),
        enum_types=frozendict({k: tuple(v) for k, v in sorted(enum_types.items())}),
    )
