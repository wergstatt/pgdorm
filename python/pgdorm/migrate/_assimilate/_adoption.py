import builtins
import keyword
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from pgdorm._pgdorm import is_pg_keyword
from pgdorm.enums import _require_enum
from pgdorm.migrate._assimilate._audit import (
    TypeTableCandidate,
    is_legacy_migration_table,
    is_likely_plural,
)
from pgdorm.migrate._catalog import (
    PG_MAX_IDENT_BYTES,
    FkSnapshot,
    SchemaSnapshot,
    TableSnapshot,
    clamp_pg_ident,
    dataclass_to_json_dict,
)
from pgdorm.migrate._plan import MigrationPlan
from pgdorm.migrate.enums import PkStrategy, ScaffoldMode, SurrogatePkType
from pgdorm.model import JsonObject, ServerDefault

_SURROGATE_PK_TYPES: frozenset[str] = frozenset({"smallint", "integer", "bigint", "uuid"})

_LEGACY_UUID_FN_PREFIXES: tuple[str, ...] = (
    "gen_random_uuid(",
    "uuid_generate_v4(",
    "uuid_generate_v1(",
    "uuid_generate_v1mc(",
)

_CAMEL_1 = re.compile(r"(.)([A-Z][a-z]+)")

_CAMEL_2 = re.compile(r"([a-z0-9])([A-Z])")

_NON_ALNUM_RE = re.compile(r"[^a-z0-9_]+")

_MULTI_UNDER_RE = re.compile(r"_+")

_IES_DROP_S_ONLY: frozenset[str] = frozenset(
    {"movies", "cookies", "zombies", "calories", "brownies", "goalies", "aunties"}
)

_SES_TO_SIS_STEMS: frozenset[str] = frozenset(
    {"analy", "ba", "cri", "diagno", "hypothe", "synthe", "the"}
)


def is_legacy_uuid_default(default_sql: str | None) -> bool:
    """Return True when `default_sql` invokes a pre-UUIDv7 UUID generator function."""
    if default_sql is None:
        return False
    low = default_sql.strip().lower()
    if "." in low.split("(", 1)[0]:
        low = low.split(".", 1)[1]
    return low.startswith(_LEGACY_UUID_FN_PREFIXES)


def is_serial_pk(tbl: TableSnapshot) -> bool:
    pks = [c for c in tbl.columns if c.primary_key]
    return (
        len(pks) == 1
        and not pks[0].identity
        and pks[0].default_sql is not None
        and pks[0].default_sql.strip().lower().startswith("nextval(")
    )


def is_legacy_uuid_pk(tbl: TableSnapshot) -> bool:
    pks = [c for c in tbl.columns if c.primary_key]
    return len(pks) == 1 and pks[0].pg_type == "uuid" and is_legacy_uuid_default(pks[0].default_sql)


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


_BUILTIN_NAMES: frozenset[str] = frozenset(dir(builtins))


def is_builtin_class_name(snake: str) -> bool:
    """Return True when the PascalCase class name for `snake` shadows a Python builtin."""
    pascal = "".join(part.capitalize() for part in snake.split("_") if part)
    return pascal in _BUILTIN_NAMES


def _strip_table_prefix(snake: str, strip_prefixes: Sequence[str]) -> str:
    for pfx in sorted(strip_prefixes, key=len, reverse=True):
        clean = pfx.strip().lower().strip("_")
        if clean and snake.startswith(f"{clean}_") and len(snake) > len(clean) + 1:
            return snake[len(clean) + 1 :]
    return snake


def assimilate_table_name(
    raw: str,
    *,
    as_type_table: bool = False,
    strip_prefixes: Sequence[str] = (),
) -> str:
    """Compute a compliant singular `snake_case` target table name for full assimilation."""
    s = singularize_ident(_strip_table_prefix(_to_snake_ident(raw), strip_prefixes))
    if as_type_table:
        base = singularize_ident(s.removesuffix("_type"))
        if keyword.iskeyword(base):
            base = f"{base}_val"
        return f"{base}_type"
    if s == "type":
        return "kind_record"
    if s.endswith("_type"):
        return f"{singularize_ident(s.removesuffix('_type'))}_kind"
    if keyword.iskeyword(s) or is_pg_keyword(s) or is_builtin_class_name(s):
        s = f"{s}_record"
    return s


def assimilate_column_name(raw: str) -> str:
    """Compute a compliant `snake_case` Python identifier for a column."""
    s = _to_snake_ident(raw)
    if keyword.iskeyword(s) or is_pg_keyword(s):
        return f"{s}_val"
    return s


def choose_pk_strategy(tbl: TableSnapshot, target_name: str) -> PkStrategy:
    if any(tc.is_primary_key for tc in tbl.temporal_constraints):
        return PkStrategy.KEEP
    pk_cols = [c for c in tbl.columns if c.primary_key]
    expected_pk = f"{target_name}_id"
    if tbl.partition_by is not None:
        if len(pk_cols) >= 2:
            part_cols = frozenset(tbl.partition_by.columns)
            non_part_pks = [c for c in pk_cols if c.name not in part_cols]
            if len(non_part_pks) == 1 and non_part_pks[0].pg_type in _SURROGATE_PK_TYPES:
                return PkStrategy.KEEP if non_part_pks[0].name == expected_pk else PkStrategy.RENAME
        return PkStrategy.ADD_SURROGATE
    if len(pk_cols) != 1 or pk_cols[0].pg_type not in _SURROGATE_PK_TYPES:
        return PkStrategy.ADD_SURROGATE
    return PkStrategy.RENAME


@dataclass(frozen=True, kw_only=True, slots=True)
class TableMapping:
    """Explicit assimilation rule mapping one existing table to its `pgdorm` target shape."""

    target: str
    columns: Mapping[str, str] = frozendict()
    as_type_table: bool = False
    pk_strategy: PkStrategy = PkStrategy.RENAME
    migrate_serial_to_identity: bool = False
    migrate_serial_to: ServerDefault | None = None
    migrate_uuid_to_uuidv7: bool = False
    surrogate_pk: SurrogatePkType = SurrogatePkType.BIGINT

    def __post_init__(self) -> None:
        _require_enum(self.pk_strategy, PkStrategy, param="pk_strategy")
        _require_enum(self.surrogate_pk, SurrogatePkType, param="surrogate_pk")
        if self.migrate_serial_to_identity and self.migrate_serial_to is not None:
            raise ValueError(
                "TableMapping cannot set both migrate_serial_to_identity and migrate_serial_to."
            )
        if self.migrate_serial_to is not None and (
            self.migrate_serial_to.is_identity or not self.migrate_serial_to.sql
        ):
            raise ValueError(
                "TableMapping.migrate_serial_to requires a non-identity ServerDefault with SQL."
            )
        if not isinstance(self.columns, frozendict):
            object.__setattr__(self, "columns", frozendict(self.columns))


@dataclass(frozen=True, kw_only=True, slots=True)
class AdoptionMap:
    """Bijective source->target mapping guaranteeing exact table/column targeting."""

    tables: Mapping[str, TableMapping] = frozendict()
    ignore_tables: frozenset[str] = frozenset()
    drop_tables: frozenset[str] = frozenset()
    enum_types: Mapping[str, tuple[str, ...]] = frozendict()

    def __post_init__(self) -> None:
        if not isinstance(self.tables, frozendict):
            object.__setattr__(self, "tables", frozendict(self.tables))
        if not isinstance(self.enum_types, frozendict):
            object.__setattr__(
                self,
                "enum_types",
                frozendict({k: tuple(v) for k, v in self.enum_types.items()}),
            )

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
    """Complete verified assimilation plan with compiled PostgreSQL steps and impact warnings."""

    plan: MigrationPlan
    adoption: AdoptionMap
    impact_warnings: tuple[AdoptionImpactWarning, ...] = ()
    ignored_tables: frozenset[str] = frozenset()
    preserved_unmanaged_count: int = 0

    def to_dict(self) -> JsonObject:
        return {
            "version": self.plan.version,
            "title": self.plan.title,
            "slug": self.plan.slug,
            "checksum": str(self.plan.checksum),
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


def _unique_target_name(
    src: str,
    *,
    is_tt: bool,
    used_targets: set[str],
    strip_prefixes: Sequence[str] = (),
) -> str:
    base_target = clamp_pg_ident(
        assimilate_table_name(src, as_type_table=is_tt, strip_prefixes=strip_prefixes)
    )
    target = base_target
    suffix = 2
    while target in used_targets:
        raw = (
            f"{base_target.removesuffix('_type')}_v{suffix}_type"
            if is_tt
            else f"{base_target}_v{suffix}"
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


def _pk_will_claim(
    tbl: TableSnapshot, strat: PkStrategy, pk_target: str, part_cols: frozenset[str]
) -> bool:
    if strat is PkStrategy.RENAME:
        return any(
            c.primary_key and c.name not in part_cols and c.name != pk_target for c in tbl.columns
        )
    if strat is PkStrategy.ADD_SURROGATE:
        return any(assimilate_column_name(c.name) == pk_target for c in tbl.columns)
    return False


def _suggest_column_renames(
    tbl: TableSnapshot,
    *,
    target: str,
    strat: PkStrategy,
    code_column: str | None,
) -> dict[str, str]:
    pk_target = clamp_pg_ident(f"{target}_id")
    part_cols = frozenset(tbl.partition_by.columns) if tbl.partition_by is not None else frozenset()
    pk_will_claim = _pk_will_claim(tbl, strat, pk_target, part_cols)
    taken = {assimilate_column_name(c.name) for c in tbl.columns}
    if pk_will_claim:
        taken.add(pk_target)
    cmap: dict[str, str] = {}
    for col in tbl.columns:
        new_c = assimilate_column_name(col.name)
        if strat is PkStrategy.RENAME and col.primary_key and col.name not in part_cols:
            new_c = pk_target
        elif (
            pk_will_claim
            and (strat is PkStrategy.ADD_SURROGATE or not col.primary_key)
            and new_c == pk_target
        ):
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


def _align_single_fk(
    fk: FkSnapshot,
    cmap: dict[str, str],
    ref_cmap: Mapping[str, str],
    *,
    locked_pks: frozenset[str],
    is_type_table: bool,
    taken: set[str],
) -> bool:
    changed = False
    for fk_col, ref_col in zip(fk.columns, fk.ref_columns, strict=True):
        if fk_col in locked_pks:
            continue
        proj_ref_col = ref_cmap.get(ref_col, ref_col)
        cur_col = cmap.get(fk_col, fk_col)
        desired = _suggest_fk_col_name(
            cur_col,
            fk_col,
            fk.ref_table,
            proj_ref_col,
            is_type_table=is_type_table,
            taken=taken,
        )
        if desired is not None and desired != cur_col:
            taken.discard(cur_col)
            cmap[fk_col] = desired
            taken.add(desired)
            changed = True
    return changed


def _align_table_fks(
    tbl: TableSnapshot,
    schema: str,
    cmap: dict[str, str],
    col_maps: dict[str, dict[str, str]],
    target_by_src: dict[str, str],
    type_tables: frozenset[str],
    strat: PkStrategy,
    *,
    is_multi: bool = False,
) -> bool:
    changed = False
    tbl_schema = tbl.schema or schema
    locked_pks = (
        frozenset(c.name for c in tbl.columns if c.primary_key)
        if strat is PkStrategy.RENAME
        else frozenset()
    )
    taken = {cmap.get(c.name, c.name) for c in tbl.columns}
    # Prefer exact/singular name matches before fallback renames when multiple FKs exist.
    for fk in sorted(tbl.foreign_keys, key=_fk_sort_key):
        ref_schema = fk.ref_schema or tbl_schema
        ref_key = f"{ref_schema}.{fk.ref_table}" if is_multi else fk.ref_table
        if (not is_multi and ref_schema != tbl_schema) or ref_key not in target_by_src:
            continue
        if _align_single_fk(
            fk,
            cmap,
            col_maps[ref_key],
            locked_pks=locked_pks,
            is_type_table=(ref_key in type_tables and len(fk.columns) == 1),
            taken=taken,
        ):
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
    pk_strategy_by_src: Mapping[str, PkStrategy],
    *,
    is_multi: bool = False,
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
                pk_strategy_by_src[src],
                is_multi=is_multi,
            ):
                changed = True
        if not changed:
            break


@dataclass(frozen=True, kw_only=True, slots=True)
class SuggestOptions:
    """Configuration bundle for `suggest_adoption_with_options`."""

    candidates: Sequence[TypeTableCandidate] = ()
    type_tables: frozenset[str] = frozenset()
    promote_type_tables: bool = False
    ignore_tables: frozenset[str] = frozenset()
    enum_types: Mapping[str, Sequence[str]] = frozendict()
    modernize: bool = False
    surrogate_pk: SurrogatePkType = SurrogatePkType.BIGINT
    mode: ScaffoldMode = ScaffoldMode.ASSIMILATE
    strip_prefixes: Sequence[str] = ()


def _effective_type_tables(snapshot: SchemaSnapshot, opts: SuggestOptions) -> frozenset[str]:
    eff = set(opts.type_tables)
    if opts.promote_type_tables:
        eff.update(
            c.table
            for c in opts.candidates
            if c.table.rsplit(".", 1)[-1].endswith(("_type", "_types"))
            and c.table in snapshot.tables
            and len(snapshot.tables[c.table].columns) <= 4
        )
    return frozenset(eff)


def suggest_adoption_with_options(
    snapshot: SchemaSnapshot,
    options: SuggestOptions | None = None,
) -> AdoptionMap:
    """Propose an `AdoptionMap` normalizing legacy names and primary keys."""
    opts = options if options is not None else SuggestOptions()
    _require_enum(opts.surrogate_pk, SurrogatePkType, param="surrogate_pk")
    _require_enum(opts.mode, ScaffoldMode, param="mode")
    auto_ignore = set(opts.ignore_tables) | {
        t for t in snapshot.tables if is_legacy_migration_table(t.rsplit(".", 1)[-1])
    }
    is_multi = len(snapshot.schemas) > 1 or any("." in k for k in snapshot.tables)
    cand_by_table = {c.table: c for c in opts.candidates}
    frozen_type_tables = _effective_type_tables(snapshot, opts)
    used_targets_by_schema: dict[str, set[str]] = {}
    target_by_src: dict[str, str] = {}
    pk_strategy_by_src: dict[str, PkStrategy] = {}
    col_maps: dict[str, dict[str, str]] = {}

    for src in sorted(snapshot.tables):
        if src in auto_ignore:
            continue
        tbl = snapshot.tables[src]
        tbl_schema = tbl.schema or snapshot.schema
        is_tt = src in frozen_type_tables
        used_targets = used_targets_by_schema.setdefault(tbl_schema, set())
        target_bare = _unique_target_name(
            tbl.name, is_tt=is_tt, used_targets=used_targets, strip_prefixes=opts.strip_prefixes
        )
        target_by_src[src] = f"{tbl_schema}.{target_bare}" if is_multi else target_bare
        strat = choose_pk_strategy(tbl, target_bare)
        pk_strategy_by_src[src] = strat
        code_col = cand_by_table[src].code_column if (is_tt and src in cand_by_table) else None
        col_maps[src] = _suggest_column_renames(
            tbl, target=target_bare, strat=strat, code_column=code_col
        )

    _align_all_table_fks(
        snapshot,
        col_maps,
        target_by_src,
        frozen_type_tables,
        pk_strategy_by_src,
        is_multi=is_multi,
    )

    mappings: dict[str, TableMapping] = {}
    for src, target in target_by_src.items():
        tm = _build_table_mapping(
            src,
            target,
            snapshot.tables[src],
            strat=pk_strategy_by_src[src],
            is_tt=src in frozen_type_tables,
            cmap=col_maps[src],
            modernize=opts.modernize,
            surrogate_pk=opts.surrogate_pk,
        )
        if tm is not None:
            mappings[src] = tm

    return AdoptionMap(
        tables=mappings,
        ignore_tables=frozenset(auto_ignore),
        enum_types=frozendict({k: tuple(v) for k, v in sorted(opts.enum_types.items())}),
    )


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
    return suggest_adoption_with_options(
        snapshot,
        SuggestOptions(
            candidates=candidates,
            type_tables=type_tables,
            promote_type_tables=promote_type_tables,
            ignore_tables=ignore_tables,
            enum_types=enum_types,
            modernize=modernize,
            surrogate_pk=surrogate_pk,
            mode=mode,
        ),
    )
