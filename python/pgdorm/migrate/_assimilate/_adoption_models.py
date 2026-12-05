import builtins
import keyword
import re
from collections.abc import Mapping
from dataclasses import dataclass

from pgdorm._pgdorm import is_pg_keyword
from pgdorm.enums import _require_enum
from pgdorm.migrate._assimilate._audit import is_likely_plural
from pgdorm.migrate._catalog import TableSnapshot, dataclass_to_json_dict
from pgdorm.migrate._plan import MigrationPlan
from pgdorm.migrate.enums import PkStrategy, SurrogatePkType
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


def assimilate_table_name(raw: str, *, as_type_table: bool = False) -> str:
    """Compute a compliant singular `snake_case` target table name for full assimilation."""
    s = _to_snake_ident(raw)
    if as_type_table:
        base = singularize_ident(s.removesuffix("_type"))
        if keyword.iskeyword(base):
            base = f"{base}_val"
        return f"{base}_type"
    if s == "type":
        return "kind_record"
    if s.endswith("_type"):
        return f"{singularize_ident(s.removesuffix('_type'))}_kind"
    s = singularize_ident(s)
    if keyword.iskeyword(s) or is_pg_keyword(s) or s == "type" or is_builtin_class_name(s):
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
        if len(pk_cols) >= 2 and {c.name for c in pk_cols} == {
            expected_pk,
            *tbl.partition_by.columns,
        }:
            return PkStrategy.KEEP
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
