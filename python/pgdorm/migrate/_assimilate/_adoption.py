import keyword
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Literal

from pgdorm.migrate._assimilate._audit import CatalogExtras, TypeTableCandidate, is_likely_plural
from pgdorm.migrate._assimilate._rules import LEGACY_MIGRATION_TABLES
from pgdorm.migrate._catalog import (
    AdoptionTargetError,
    SchemaSnapshot,
    TableSnapshot,
    clamp_pg_ident,
    dataclass_to_json_dict,
)
from pgdorm.migrate._plan import (
    AddForeignKey,
    AddPrimaryKey,
    AddUnique,
    DropConstraint,
    MigrationOp,
    MigrationPlan,
    RenameColumn,
    RenameTable,
    apply_ops,
    diff_snapshots,
    expr_referenced_columns,
    order_ops_by_dependencies,
)
from pgdorm.model import JsonObject

type PkStrategy = Literal["rename", "add_surrogate", "keep"]
type SurrogatePkType = Literal["bigint", "uuidv7"]
type ScaffoldMode = Literal["assimilate", "bind"]

_SURROGATE_PK_TYPES: frozenset[str] = frozenset({"smallint", "integer", "bigint", "uuid"})
_LEGACY_UUID_FN_PREFIXES: tuple[str, ...] = (
    "gen_random_uuid(",
    "uuid_generate_v4(",
    "uuid_generate_v1(",
    "uuid_generate_v1mc(",
)


def is_legacy_uuid_default(default_sql: str | None) -> bool:
    """Return True when `default_sql` invokes a pre-UUIDv7 UUID generator function."""
    if default_sql is None:
        return False
    low = default_sql.strip().lower()
    if "." in low.split("(", 1)[0]:
        low = low.split(".", 1)[1]
    return low.startswith(_LEGACY_UUID_FN_PREFIXES)


def _is_serial_pk(tbl: TableSnapshot) -> bool:
    pks = [c for c in tbl.columns if c.primary_key]
    return (
        len(pks) == 1
        and not pks[0].identity
        and pks[0].default_sql is not None
        and pks[0].default_sql.strip().lower().startswith("nextval(")
    )


def _is_legacy_uuid_pk(tbl: TableSnapshot) -> bool:
    pks = [c for c in tbl.columns if c.primary_key]
    return len(pks) == 1 and pks[0].pg_type == "uuid" and is_legacy_uuid_default(pks[0].default_sql)


_CAMEL_1 = re.compile(r"(.)([A-Z][a-z]+)")
_CAMEL_2 = re.compile(r"([a-z0-9])([A-Z])")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9_]+")
_MULTI_UNDER_RE = re.compile(r"_+")


def _to_snake_ident(raw: str) -> str:
    s = _CAMEL_1.sub(r"\1_\2", raw.strip())
    s = _CAMEL_2.sub(r"\1_\2", s).lower()
    s = _NON_ALNUM_RE.sub("_", s)
    s = _MULTI_UNDER_RE.sub("_", s).strip("_")
    if not s:
        return "item"
    if s[0].isdigit():
        s = f"t_{s}"
    return s


_IES_DROP_S_ONLY: frozenset[str] = frozenset(
    {"movies", "cookies", "zombies", "calories", "brownies", "goalies", "aunties"}
)
_SES_TO_SIS_STEMS: frozenset[str] = frozenset(
    {"analy", "ba", "cri", "diagno", "hypothe", "synthe", "the"}
)


def singularize_ident(snake: str) -> str:
    """Deterministically singularize the trailing token of a snake_case identifier."""
    if not is_likely_plural(snake):
        return snake
    prefix, sep, tail = snake.rpartition("_")
    if tail in _IES_DROP_S_ONLY:
        sing = tail[:-1]
    elif tail.endswith("ies") and len(tail) > 4:
        sing = tail[:-3] + "y"
    elif tail.endswith("ses") and tail[:-3] in _SES_TO_SIS_STEMS:
        sing = tail[:-2] + "is"
    elif (
        tail.endswith(("sses", "xes", "ches", "shes", "zes", "aliases", "atlases"))
        and len(tail) > 4
    ) or tail.endswith("statuses"):
        sing = tail[:-2]
    else:
        sing = tail[:-1]
    return f"{prefix}{sep}{sing}" if sep else sing


def assimilate_table_name(raw: str, *, as_type_table: bool = False) -> str:
    """Compute a compliant singular `snake_case` target table name for full assimilation."""
    s = _to_snake_ident(raw)
    if as_type_table:
        base = s.removesuffix("_type")
        base = singularize_ident(base)
        if keyword.iskeyword(base):
            base = f"{base}_val"
        return f"{base}_type"
    if s == "type":
        return "kind_record"
    if s.endswith("_type"):
        stem = singularize_ident(s.removesuffix("_type"))
        return f"{stem}_kind"
    s = singularize_ident(s)
    if keyword.iskeyword(s) or s == "type":
        s = f"{s}_record"
    return s


def assimilate_column_name(raw: str) -> str:
    """Compute a compliant `snake_case` Python identifier for a column."""
    s = _to_snake_ident(raw)
    if keyword.iskeyword(s):
        return f"{s}_val"
    return s


@dataclass(frozen=True, kw_only=True, slots=True)
class TableMapping:
    """Explicit assimilation rule mapping one existing table to its `pgdorm` target shape."""

    target: str
    columns: Mapping[str, str] = frozendict()
    as_type_table: bool = False
    pk_strategy: PkStrategy = "rename"
    migrate_serial_to_identity: bool = False
    migrate_uuid_to_uuidv7: bool = False
    surrogate_pk: SurrogatePkType = "bigint"

    def __post_init__(self) -> None:
        if not isinstance(self.columns, frozendict):
            object.__setattr__(self, "columns", frozendict(self.columns))


@dataclass(frozen=True, kw_only=True, slots=True)
class AdoptionMap:
    """Bijective source->target mapping guaranteeing exact table/column targeting."""

    tables: Mapping[str, TableMapping] = frozendict()
    ignore_tables: frozenset[str] = frozenset()
    drop_tables: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if not isinstance(self.tables, frozendict):
            object.__setattr__(self, "tables", frozendict(self.tables))

    def target_for(self, source_table: str) -> str:
        mapping = self.tables.get(source_table)
        return mapping.target if mapping is not None else source_table


@dataclass(frozen=True, kw_only=True, slots=True)
class AdoptionImpactWarning:
    """Warning when a planned rename/PK change impacts an unmanaged or dependent DB object."""

    object_kind: str
    object_name: str
    table: str | None
    referenced_old: str
    detail: str
    definition: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class AdoptionPlan:
    """Complete verified assimilation plan with compiled PG 18 steps and impact warnings."""

    plan: MigrationPlan
    adoption: AdoptionMap
    impact_warnings: tuple[AdoptionImpactWarning, ...] = ()
    ignored_tables: frozenset[str] = frozenset()
    preserved_unmanaged_count: int = 0

    def to_dict(self) -> JsonObject:
        return {
            "version": self.plan.version,
            "name": self.plan.name,
            "checksum": self.plan.checksum,
            "ignored_tables": sorted(self.ignored_tables),
            "preserved_unmanaged_count": self.preserved_unmanaged_count,
            "steps": [
                {
                    "description": s.description,
                    "sql": s.sql,
                    "lock_mode": s.lock_mode.label,
                    "transactional": s.transactional,
                    "separate_tx": s.separate_tx,
                }
                for s in self.plan.steps
            ],
            "hazards": [
                {"level": h.level.label, "code": h.code, "message": h.message}
                for h in self.plan.hazards
            ],
            "impact_warnings": [dataclass_to_json_dict(w) for w in self.impact_warnings],
        }


def _choose_pk_strategy(tbl: TableSnapshot, target_name: str) -> PkStrategy:
    if any(tc.is_primary_key for tc in tbl.temporal_constraints):
        return "keep"
    pk_cols = [c for c in tbl.columns if c.primary_key]
    expected_pk = f"{target_name}_id"
    if tbl.partition_by is not None:
        if len(pk_cols) >= 2 and set(c.name for c in pk_cols) == {
            expected_pk,
            *tbl.partition_by.columns,
        }:
            return "keep"
        return "add_surrogate"
    if len(pk_cols) != 1:
        return "add_surrogate"
    if pk_cols[0].pg_type not in _SURROGATE_PK_TYPES:
        return "add_surrogate"
    return "rename"


def suggest_adoption_map(
    snapshot: SchemaSnapshot,
    *,
    candidates: Sequence[TypeTableCandidate] = (),
    type_tables: frozenset[str] = frozenset(),
    ignore_tables: frozenset[str] = frozenset(),
    modernize: bool = False,
    surrogate_pk: SurrogatePkType = "bigint",
    mode: ScaffoldMode = "assimilate",
) -> AdoptionMap:
    """Propose an `AdoptionMap` (`assimilate` normalizes names/PKs; `bind` keeps live schema)."""
    auto_ignore = set(ignore_tables)
    for tname in snapshot.tables:
        if tname in LEGACY_MIGRATION_TABLES:
            auto_ignore.add(tname)

    if mode == "bind":
        bind_mappings: dict[str, TableMapping] = {}
        for src in sorted(snapshot.tables):
            if src in auto_ignore:
                continue
            if src in type_tables:
                bind_mappings[src] = TableMapping(
                    target=src,
                    as_type_table=True,
                    pk_strategy="keep",
                )
        return AdoptionMap(tables=bind_mappings, ignore_tables=frozenset(auto_ignore))

    cand_by_table = {c.table: c for c in candidates}
    used_targets: set[str] = set()
    target_by_src: dict[str, str] = {}
    pk_strategy_by_src: dict[str, PkStrategy] = {}
    col_maps: dict[str, dict[str, str]] = {}

    for src in sorted(snapshot.tables):
        if src in auto_ignore:
            continue
        is_tt = src in type_tables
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
        target_by_src[src] = target

        tbl = snapshot.tables[src]
        strat = _choose_pk_strategy(tbl, target)
        pk_strategy_by_src[src] = strat
        cmap: dict[str, str] = {}
        used_cols: set[str] = set()

        for col in tbl.columns:
            new_c = assimilate_column_name(col.name)
            if strat == "rename" and col.primary_key:
                new_c = f"{target}_id"
            elif is_tt and src in cand_by_table and col.name == cand_by_table[src].code_column:
                new_c = "code"
            if new_c != col.name:
                cmap[col.name] = new_c
            used_cols.add(new_c)
        col_maps[src] = cmap

    # Second pass: align single-column FKs pointing to renamed PKs so `JOIN ... USING` fires.
    for src in sorted(target_by_src):
        tbl = snapshot.tables[src]
        cmap = col_maps[src]
        taken = {cmap.get(c.name, c.name) for c in tbl.columns}
        for fk in tbl.foreign_keys:
            if (fk.ref_schema or snapshot.schema) != snapshot.schema or len(fk.columns) != 1:
                continue
            ref_src = fk.ref_table
            if ref_src not in target_by_src or pk_strategy_by_src[ref_src] != "rename":
                continue
            fk_col = fk.columns[0]
            if fk_col in cmap:
                continue
            desired_fk_col = f"{target_by_src[ref_src]}_id"
            if fk_col == desired_fk_col or desired_fk_col in taken:
                continue
            if fk_col in (f"{ref_src}_id", f"{singularize_ident(ref_src)}_id"):
                cmap[fk_col] = desired_fk_col
                taken.add(desired_fk_col)

    mappings: dict[str, TableMapping] = {}
    for src, target in target_by_src.items():
        tbl = snapshot.tables[src]
        strat = pk_strategy_by_src[src]
        is_tt = src in type_tables
        cmap = col_maps[src]
        mig_serial = modernize and not is_tt and strat == "rename" and _is_serial_pk(tbl)
        mig_uuid = modernize and not is_tt and strat == "rename" and _is_legacy_uuid_pk(tbl)
        eff_surrogate: SurrogatePkType = surrogate_pk if strat == "add_surrogate" else "bigint"
        if target != src or cmap or is_tt or strat == "add_surrogate" or mig_serial or mig_uuid:
            mappings[src] = TableMapping(
                target=target,
                columns=cmap,
                as_type_table=is_tt,
                pk_strategy=strat,
                migrate_serial_to_identity=mig_serial,
                migrate_uuid_to_uuidv7=mig_uuid,
                surrogate_pk=eff_surrogate,
            )

    return AdoptionMap(tables=mappings, ignore_tables=frozenset(auto_ignore))


def validate_adoption_map(
    live: SchemaSnapshot,
    desired: SchemaSnapshot,
    adoption: AdoptionMap,
    *,
    allow_unmapped_drops: bool = False,
) -> None:
    """Strictly verify bijection, live existence, and zero-implicit-drop invariants."""
    overlap_ig = (
        (set(adoption.tables) & adoption.ignore_tables)
        | (set(adoption.tables) & adoption.drop_tables)
        | (adoption.ignore_tables & adoption.drop_tables)
    )
    if overlap_ig:
        raise AdoptionTargetError(
            f"AdoptionMap classifies table(s) in multiple sets: {sorted(overlap_ig)}"
        )

    for src in sorted(adoption.tables):
        if src not in live.tables:
            raise AdoptionTargetError(
                f"AdoptionMap source table {src!r} does not exist in live schema {live.schema!r}."
            )
    for dt in sorted(adoption.drop_tables):
        if dt not in live.tables:
            raise AdoptionTargetError(
                f"AdoptionMap drop_table {dt!r} does not exist in live schema {live.schema!r}."
            )

    seen_targets: dict[str, str] = {}
    for src, tm in sorted(adoption.tables.items()):
        if tm.target in seen_targets:
            raise AdoptionTargetError(
                f"AdoptionMap target collision: {seen_targets[tm.target]!r} and {src!r} "
                f"both map to {tm.target!r}."
            )
        seen_targets[tm.target] = src
        if tm.target not in desired.tables:
            raise AdoptionTargetError(
                f"AdoptionMap maps {src!r} -> {tm.target!r}, which is not in desired models."
            )
        live_cols = live.tables[src].column_map()
        des_cols = desired.tables[tm.target].column_map()
        seen_col_targets: dict[str, str] = {}
        for old_c, new_c in sorted(tm.columns.items()):
            if old_c not in live_cols:
                raise AdoptionTargetError(
                    f"AdoptionMap source column {src}.{old_c} does not exist in live schema."
                )
            if new_c not in des_cols:
                raise AdoptionTargetError(
                    f"AdoptionMap maps {src}.{old_c} -> {tm.target}.{new_c}, "
                    "which is not in desired model."
                )
            if new_c in seen_col_targets:
                raise AdoptionTargetError(
                    f"AdoptionMap column collision on {src!r}: {seen_col_targets[new_c]!r} "
                    f"and {old_c!r} both map to {new_c!r}."
                )
            seen_col_targets[new_c] = old_c

    # Check unmapped live tables for collisions or forbidden implicit drops.
    for live_t in sorted(live.tables):
        if live_t in adoption.tables or live_t in adoption.ignore_tables:
            continue
        if live_t in adoption.drop_tables:
            continue
        if live_t in seen_targets:
            raise AdoptionTargetError(
                f"Unmapped live table {live_t!r} collides with mapped target of "
                f"{seen_targets[live_t]!r}."
            )
        if live_t not in desired.tables and not allow_unmapped_drops:
            raise AdoptionTargetError(
                f"Live table {live_t!r} is missing from desired models and not listed in "
                "AdoptionMap.ignore_tables or drop_tables (implicit drops are blocked)."
            )


def _sequence_renames(pairs: dict[str, str]) -> list[tuple[str, str]]:
    """Order rename pairs `(old -> new)` deterministically, breaking cycles via temp names."""
    pending = {k: v for k, v in pairs.items() if k != v}
    steps: list[tuple[str, str]] = []
    swap_idx = 0
    while pending:
        sources = set(pending)
        free = sorted(old for old, new in pending.items() if new not in sources)
        if free:
            for old in free:
                new = pending.pop(old)
                steps.append((old, new))
            continue
        # Break cycle via a deterministic temporary name.
        old = min(pending)
        new = pending.pop(old)
        tmp = clamp_pg_ident(f"_pgdorm_swap_{swap_idx}_{old}")
        swap_idx += 1
        steps.append((old, tmp))
        pending[tmp] = new
    return steps


def detect_rename_impacts(
    adoption: AdoptionMap,
    live: SchemaSnapshot,
    extras: CatalogExtras,
) -> tuple[AdoptionImpactWarning, ...]:
    """Identify views, triggers, routines, CHECKs, and FKs affected by planned renames."""
    renamed_tables: dict[str, str] = {
        src: tm.target for src, tm in adoption.tables.items() if tm.target != src
    }
    renamed_cols_by_table: dict[str, dict[str, str]] = {
        src: {old: new for old, new in tm.columns.items() if old != new}
        for src, tm in adoption.tables.items()
        if any(old != new for old, new in tm.columns.items())
    }
    demoted_pk_tables = {
        src
        for src, tm in adoption.tables.items()
        if tm.pk_strategy == "add_surrogate"
        and src in live.tables
        and any(c.primary_key for c in live.tables[src].columns)
    }
    warnings: list[AdoptionImpactWarning] = []

    for trg in extras.triggers:
        if trg.table in renamed_tables or trg.table in renamed_cols_by_table:
            warnings.append(
                AdoptionImpactWarning(
                    object_kind="trigger",
                    object_name=trg.name,
                    table=trg.table,
                    referenced_old=trg.table,
                    detail=(
                        f"Trigger {trg.name!r} on {trg.table!r} calls {trg.function_name}(); "
                        "verify trigger body against renamed table/columns."
                    ),
                    definition=trg.definition,
                )
            )

    for view in extras.views:
        hit_tables = sorted(
            t for t in view.depends_on_tables if t in renamed_tables or t in renamed_cols_by_table
        )
        if hit_tables:
            kind_lbl = "materialized_view" if view.materialized else "view"
            warnings.append(
                AdoptionImpactWarning(
                    object_kind=kind_lbl,
                    object_name=view.name,
                    table=hit_tables[0],
                    referenced_old=", ".join(hit_tables),
                    detail=(
                        f"{kind_lbl.replace('_', ' ').title()} {view.name!r} depends on "
                        f"renamed table(s) {', '.join(hit_tables)}; recreate in external TX if "
                        "column types or definitions change."
                    ),
                    definition=view.definition,
                )
            )

    watched_idents = set(renamed_tables) | {
        old_c for cmap in renamed_cols_by_table.values() for old_c in cmap
    }
    if watched_idents:
        for rt in extras.routines:
            hits = sorted(expr_referenced_columns(rt.source, watched_idents))
            if hits:
                warnings.append(
                    AdoptionImpactWarning(
                        object_kind=rt.kind,
                        object_name=rt.name,
                        table=None,
                        referenced_old=", ".join(hits),
                        detail=(
                            f"{rt.kind.title()} {rt.name!r} body references renamed "
                            f"identifier(s) {', '.join(hits)}; update routine SQL manually."
                        ),
                        definition=rt.definition,
                    )
                )

    for src, cmap in sorted(renamed_cols_by_table.items()):
        tbl = live.tables.get(src)
        if tbl is None:
            continue
        old_set = set(cmap)
        for chk in tbl.checks:
            hits = sorted(expr_referenced_columns(chk.expr_sql, old_set))
            if hits:
                warnings.append(
                    AdoptionImpactWarning(
                        object_kind="check",
                        object_name=chk.name,
                        table=src,
                        referenced_old=", ".join(hits),
                        detail=(
                            f"CHECK {chk.name!r} on {src!r} references renamed column(s) "
                            f"{', '.join(hits)}."
                        ),
                    )
                )

    if demoted_pk_tables:
        for tname, tbl in sorted(live.tables.items()):
            for fk in tbl.foreign_keys:
                if (
                    fk.ref_schema or live.schema
                ) == live.schema and fk.ref_table in demoted_pk_tables:
                    warnings.append(
                        AdoptionImpactWarning(
                            object_kind="foreign_key",
                            object_name=fk.name,
                            table=tname,
                            referenced_old=f"{fk.ref_table}({', '.join(fk.ref_columns)})",
                            detail=(
                                f"FK {fk.name!r} on {tname!r} references demoted PK of "
                                f"{fk.ref_table!r}; ensure UNIQUE constraint exists before "
                                "dropping old PK."
                            ),
                        )
                    )

    return tuple(warnings)


def build_adoption_ops(
    live: SchemaSnapshot,
    desired: SchemaSnapshot,
    adoption: AdoptionMap,
    *,
    canonical_desired: SchemaSnapshot | None = None,
    allow_unmapped_drops: bool = False,
) -> tuple[MigrationOp, ...]:
    """Validate `adoption`, emit cycle-safe renames + PK assimilation, and diff remaining gaps."""
    validate_adoption_map(live, desired, adoption, allow_unmapped_drops=allow_unmapped_drops)

    # Exclude ignored tables from the live snapshot before projecting & diffing.
    live_managed = SchemaSnapshot(
        schema=live.schema,
        tables={k: v for k, v in live.tables.items() if k not in adoption.ignore_tables},
    )

    rename_ops: list[MigrationOp] = []
    table_renames = {src: tm.target for src, tm in adoption.tables.items() if tm.target != src}
    for old_t, new_t in _sequence_renames(table_renames):
        rename_ops.append(RenameTable(old_name=old_t, new_name=new_t))

    for _src, tm in sorted(adoption.tables.items()):
        col_renames = {old: new for old, new in tm.columns.items() if old != new}
        for old_c, new_c in _sequence_renames(col_renames):
            rename_ops.append(RenameColumn(table=tm.target, old_name=old_c, new_name=new_c))

    projected = apply_ops(live_managed, rename_ops)

    # Plan PK changes (demote composite/natural PK or add surrogate PK) before standard diff.
    pk_ops: list[MigrationOp] = []
    demoted_pk_targets: dict[str, tuple[str, ...]] = {}
    proj_tables = dict(projected.tables)
    for src, tm in sorted(adoption.tables.items()):
        if tm.pk_strategy != "add_surrogate":
            continue
        cur_t = proj_tables[tm.target]
        des_t = desired.tables[tm.target]
        cur_pk_cols = cur_t.pk_columns()
        des_pk_cols = des_t.pk_columns()
        if cur_pk_cols != des_pk_cols:
            if cur_pk_cols:
                pk_name = cur_t.primary_key_name or clamp_pg_ident(f"{src}_pkey")
                pk_ops.append(DropConstraint(table=tm.target, name=pk_name, constraint_kind="pk"))
                demoted_pk_targets[tm.target] = cur_pk_cols
                cur_t = replace(
                    cur_t,
                    primary_key_columns=(),
                    primary_key_name=None,
                    columns=tuple(replace(c, primary_key=False) for c in cur_t.columns),
                )
            if des_pk_cols:  # pragma: no branch - assimilated targets always declare a PK
                pk_ops.append(
                    AddPrimaryKey(
                        table=tm.target,
                        name=clamp_pg_ident(f"{tm.target}_pkey"),
                        columns=des_pk_cols,
                    )
                )
                proj_tables[tm.target] = cur_t

    # Re-bind FKs referencing a demoted PK so PostgreSQL accepts DROP CONSTRAINT <old_pkey> (V3).
    fk_rebind_drops: list[MigrationOp] = []
    fk_rebind_adds: list[MigrationOp] = []
    transactional_uq_targets: set[tuple[str, tuple[str, ...]]] = set()
    if demoted_pk_targets:
        for child_name, child_tbl in sorted(proj_tables.items()):
            remaining_fks = []
            for fk in child_tbl.foreign_keys:
                ref_schema = fk.ref_schema or desired.schema
                demoted_cols = (
                    demoted_pk_targets.get(fk.ref_table) if ref_schema == desired.schema else None
                )
                if demoted_cols is not None and set(fk.ref_columns) == set(demoted_cols):
                    fk_rebind_drops.append(
                        DropConstraint(table=child_name, name=fk.name, constraint_kind="fk")
                    )
                    fk_rebind_adds.append(AddForeignKey(table=child_name, fk=fk))
                    transactional_uq_targets.add((fk.ref_table, demoted_cols))
                else:
                    remaining_fks.append(fk)
            if len(remaining_fks) != len(child_tbl.foreign_keys):
                proj_tables[child_name] = replace(child_tbl, foreign_keys=tuple(remaining_fks))

    projected_for_diff = SchemaSnapshot(schema=projected.schema, tables=proj_tables)
    raw_diff_ops = list(
        diff_snapshots(projected_for_diff, desired, canonical_desired=canonical_desired)
    )
    diff_ops: list[MigrationOp] = []
    for op in raw_diff_ops:
        if isinstance(op, AddUnique) and (op.table, op.unique.columns) in transactional_uq_targets:
            diff_ops.append(replace(op, transactional_only=True))
        else:
            diff_ops.append(op)
    # Remove any duplicate AddForeignKey already emitted by diff_snapshots for re-bound FKs.
    diff_add_fk_keys = {
        (op.table, op.fk.columns, op.fk.ref_table, op.fk.ref_columns)
        for op in diff_ops
        if isinstance(op, AddForeignKey)
    }
    extra_rebind_adds = [
        op
        for op in fk_rebind_adds
        if isinstance(op, AddForeignKey)
        and (op.table, op.fk.columns, op.fk.ref_table, op.fk.ref_columns) not in diff_add_fk_keys
    ]
    post_rename = order_ops_by_dependencies(
        [*fk_rebind_drops, *diff_ops, *pk_ops, *extra_rebind_adds],
        schema=desired.schema,
        current=projected,
    )
    return tuple([*rename_ops, *post_rename])
