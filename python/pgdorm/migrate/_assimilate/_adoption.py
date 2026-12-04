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
from pgdorm.migrate._catalog import FkSnapshot, SchemaSnapshot, TableSnapshot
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
    base_target = assimilate_table_name(src, as_type_table=is_tt)
    target = base_target
    suffix = 2
    while target in used_targets:
        target = (
            f"{base_target.removesuffix('_type')}_{suffix}_type"
            if is_tt
            else f"{base_target}_{suffix}"
        )
        suffix += 1
    used_targets.add(target)
    return target


def _suggest_column_renames(
    tbl: TableSnapshot,
    *,
    target: str,
    strat: PkStrategy,
    code_column: str | None,
) -> dict[str, str]:
    cmap: dict[str, str] = {}
    for col in tbl.columns:
        new_c = assimilate_column_name(col.name)
        if strat is PkStrategy.RENAME and col.primary_key:
            new_c = f"{target}_id"
        elif code_column is not None and col.name == code_column:
            new_c = "code"
        if new_c != col.name:
            cmap[col.name] = new_c
    return cmap


def _is_direct_fk_match(fk_col: str, ref_table: str) -> bool:
    return fk_col in (f"{ref_table}_id", f"{singularize_ident(ref_table)}_id")


def _fk_sort_key(fk: FkSnapshot) -> int:
    return 0 if len(fk.columns) == 1 and _is_direct_fk_match(fk.columns[0], fk.ref_table) else 1


def _align_table_fks(
    tbl: TableSnapshot,
    schema: str,
    cmap: dict[str, str],
    target_by_src: dict[str, str],
    pk_strategy_by_src: dict[str, PkStrategy],
    type_tables: frozenset[str],
) -> None:
    taken = {cmap.get(c.name, c.name) for c in tbl.columns}
    # Prefer exact/singular name matches before fallback TypeTable FK renames when multiple exist.
    for fk in sorted(tbl.foreign_keys, key=_fk_sort_key):
        if (fk.ref_schema or schema) != schema or len(fk.columns) != 1:
            continue
        ref_src = fk.ref_table
        if ref_src not in target_by_src or pk_strategy_by_src[ref_src] is not PkStrategy.RENAME:
            continue
        fk_col = fk.columns[0]
        desired_fk_col = f"{target_by_src[ref_src]}_id"
        if fk_col in cmap or fk_col == desired_fk_col or desired_fk_col in taken:
            continue
        if ref_src in type_tables or _is_direct_fk_match(fk_col, ref_src):
            cmap[fk_col] = desired_fk_col
            taken.add(desired_fk_col)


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


def suggest_adoption_map(
    snapshot: SchemaSnapshot,
    *,
    candidates: Sequence[TypeTableCandidate] = (),
    type_tables: frozenset[str] = frozenset(),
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
    used_targets: set[str] = set()
    target_by_src: dict[str, str] = {}
    pk_strategy_by_src: dict[str, PkStrategy] = {}
    col_maps: dict[str, dict[str, str]] = {}

    for src in sorted(snapshot.tables):
        if src in auto_ignore:
            continue
        is_tt = src in type_tables
        target = _unique_target_name(src, is_tt=is_tt, used_targets=used_targets)
        target_by_src[src] = target
        tbl = snapshot.tables[src]
        strat = choose_pk_strategy(tbl, target)
        pk_strategy_by_src[src] = strat
        code_col = cand_by_table[src].code_column if (is_tt and src in cand_by_table) else None
        col_maps[src] = _suggest_column_renames(
            tbl, target=target, strat=strat, code_column=code_col
        )

    # Align single-column FKs pointing to renamed PKs / TypeTables so `JOIN ... USING` fires.
    for src in sorted(target_by_src):
        _align_table_fks(
            snapshot.tables[src],
            snapshot.schema,
            col_maps[src],
            target_by_src,
            pk_strategy_by_src,
            type_tables,
        )

    mappings: dict[str, TableMapping] = {}
    for src, target in target_by_src.items():
        tm = _build_table_mapping(
            src,
            target,
            snapshot.tables[src],
            strat=pk_strategy_by_src[src],
            is_tt=src in type_tables,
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
