from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from pgdorm.migrate._catalog import (
    HazardLevel,
    LockPolicy,
    MigrationError,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
    normalize_managed_schemas,
)
from pgdorm.migrate._plan._objects import (
    LegacyRoutineLike,
    ProgrammableDefs,
    plan_programmable_objects,
)
from pgdorm.migrate._plan._ops import MigrationOp
from pgdorm.migrate._plan._version import (
    format_migration_slug,
    validate_migration_title,
    validate_migration_versions,
)
from pgdorm.migrate.enums import CommentPolicy
from pgdorm.model import AnyTable
from pgdorm.routine import SqlFunction
from pgdorm.view import View

__all__ = [
    "LegacyRoutineLike",
    "Migration",
    "MigrationApp",
    "MigrationPlan",
]


@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationPlan:
    version: str
    title: str
    ops: tuple[MigrationOp, ...]
    steps: tuple[MigrationStep, ...]
    hazards: tuple[MigrationHazard, ...]
    checksum: UUID
    target_snapshot: SchemaSnapshot | None = None
    before_snapshot_hash: str | None = None
    after_snapshot_hash: str | None = None

    @property
    def slug(self) -> str:
        return format_migration_slug(self.version, self.title)

    @property
    def is_empty(self) -> bool:
        return not self.steps

    @property
    def has_destructive(self) -> bool:
        return any(h.level is HazardLevel.DESTRUCTIVE for h in self.hazards)

    @property
    def has_breaking(self) -> bool:
        return any(h.level is HazardLevel.BREAKING for h in self.hazards)


@dataclass(frozen=True, kw_only=True, slots=True)
class Migration:
    """Pure immutable migration value (no subclassing ceremony required)."""

    version: str
    title: str
    ops: tuple[MigrationOp, ...]
    before_snapshot_hash: str | None = None
    after_snapshot_hash: str | None = None

    def __post_init__(self) -> None:
        if not self.version:
            raise ValueError(f"Migration {self.title!r} must declare a non-empty `version`")
        validate_migration_title(self.title)

    @property
    def slug(self) -> str:
        return format_migration_slug(self.version, self.title)


def _validate_table_schemas(
    managed: frozenset[str], default_schema: str, tables: Sequence[AnyTable]
) -> None:
    for tbl in tables:
        if tbl.__pg_abstract__ or tbl.__pg_read_only__ or tbl.__pg_temp_mode__ is not None:
            continue
        sch = tbl.__pg_schema__ or default_schema
        if sch not in managed:
            raise MigrationError(
                f"Table {sch}.{tbl.__pg_table__!r} is outside MigrationApp.schemas "
                f"{sorted(managed)!r}."
            )


def _validate_view_schemas(
    managed: frozenset[str], default_schema: str, views: Sequence[type[View]]
) -> None:
    for view in views:
        sch = view.__pg_schema__ or default_schema
        if sch not in managed:
            raise MigrationError(
                f"View {sch}.{view.__pg_table__!r} is outside MigrationApp.schemas "
                f"{sorted(managed)!r}."
            )


def _validate_routine_schemas(
    managed: frozenset[str], routines: Sequence[SqlFunction[object] | LegacyRoutineLike]
) -> None:
    for routine in routines:
        if not isinstance(routine, SqlFunction):
            continue
        for var in routine.variants:
            if var.schema not in managed:
                raise MigrationError(
                    f"Function {var.schema}.{var.name!r} is outside MigrationApp.schemas "
                    f"{sorted(managed)!r}."
                )


def _validate_app_schema_membership(
    managed: frozenset[str],
    default_schema: str,
    tables: Sequence[AnyTable],
    views: Sequence[type[View]],
    routines: Sequence[SqlFunction[object] | LegacyRoutineLike],
) -> None:
    _validate_table_schemas(managed, default_schema, tables)
    _validate_view_schemas(managed, default_schema, views)
    _validate_routine_schemas(managed, routines)


@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationApp:
    """Typed application manifest pointed to by `[tool.pgdorm] app = "module:attr"`."""

    tables: tuple[AnyTable, ...]
    schemas: Sequence[str]
    views: tuple[type[View], ...] = ()
    routines: tuple[SqlFunction[object] | LegacyRoutineLike, ...] = ()
    migrations: tuple[Migration, ...] = ()
    extensions: tuple[str, ...] = ()
    migrations_dir: str | Path = "migrations"
    schema: str = ""
    ignore_tables: frozenset[str] = frozenset()
    online: bool = True
    lock_timeout: str = "2s"
    statement_timeout: str = "30s"
    lock_retries: int = 3
    lock_retry_delay: float = 0.2
    comments: Mapping[str, str] = frozendict()
    comment_policy: CommentPolicy = CommentPolicy.IGNORE_UNDECLARED

    def __post_init__(self) -> None:
        norm_schemas = normalize_managed_schemas(self.schemas)
        object.__setattr__(self, "schemas", norm_schemas)
        eff_schema = self.schema or norm_schemas[0]
        if eff_schema not in norm_schemas:
            raise ValueError(
                f"Default schema {eff_schema!r} must be listed in MigrationApp.schemas "
                f"{norm_schemas!r}."
            )
        object.__setattr__(self, "schema", eff_schema)
        object.__setattr__(self, "extensions", tuple(sorted(set(self.extensions))))
        _validate_app_schema_membership(
            frozenset(norm_schemas), eff_schema, self.tables, self.views, self.routines
        )
        validate_migration_versions([m.version for m in self.migrations])

    @property
    def migrations_path(self) -> Path:
        return Path(self.migrations_dir)

    @property
    def lock_policy(self) -> LockPolicy:
        return LockPolicy(
            lock_timeout=self.lock_timeout,
            statement_timeout=self.statement_timeout,
            lock_retries=self.lock_retries,
            lock_retry_delay=self.lock_retry_delay,
        )

    def plan_objects(
        self,
        *,
        existing_views: Mapping[str, str] = frozendict(),
        existing_functions: Mapping[str, str] = frozendict(),
        existing_triggers: Mapping[str, str] = frozendict(),
        canonical_views: Mapping[str, str] = frozendict(),
        canonical_functions: Mapping[str, str] = frozendict(),
        canonical_triggers: Mapping[str, str] = frozendict(),
    ) -> tuple[tuple[MigrationStep, ...], tuple[MigrationHazard, ...]]:
        """Plan programmable objects in unified order: routines -> views/matviews -> triggers."""
        return plan_programmable_objects(
            tables=self.tables,
            views=self.views,
            routines=self.routines,
            default_schema=self.schema,
            existing=ProgrammableDefs(
                views=existing_views,
                functions=existing_functions,
                triggers=existing_triggers,
            ),
            canonical=ProgrammableDefs(
                views=canonical_views,
                functions=canonical_functions,
                triggers=canonical_triggers,
            ),
        )
