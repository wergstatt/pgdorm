from collections.abc import Mapping
from dataclasses import dataclass
from uuid import UUID

from pgdorm.migrate._catalog import HazardLevel, MigrationHazard, MigrationStep, SchemaSnapshot
from pgdorm.migrate._plan._objects import LegacyRoutineLike, plan_programmable_objects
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

    def __post_init__(self) -> None:
        if not self.version:
            raise ValueError(f"Migration {self.title!r} must declare a non-empty `version`")
        validate_migration_title(self.title)

    @property
    def slug(self) -> str:
        return format_migration_slug(self.version, self.title)


@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationApp:
    """Typed application manifest pointed to by `[tool.pgdorm] app = "module:attr"`."""

    tables: tuple[AnyTable, ...]
    views: tuple[type[View], ...] = ()
    routines: tuple[SqlFunction[object] | LegacyRoutineLike, ...] = ()
    migrations: tuple[Migration, ...] = ()
    schema: str = "public"
    ignore_tables: frozenset[str] = frozenset()
    online: bool = True
    lock_timeout: str = "2s"
    statement_timeout: str = "30s"
    lock_retries: int = 3
    lock_retry_delay: float = 0.2
    comments: Mapping[str, str] = frozendict()
    comment_policy: CommentPolicy = CommentPolicy.IGNORE_UNDECLARED

    def __post_init__(self) -> None:
        validate_migration_versions([m.version for m in self.migrations])

    @property
    def schemas(self) -> tuple[str, ...]:
        found = {
            t.__pg_schema__ or self.schema
            for t in self.tables
            if not t.__pg_abstract__ and not t.__pg_read_only__ and t.__pg_temp_mode__ is None
        }
        found.update(v.__pg_schema__ or self.schema for v in self.views)
        for r in self.routines:
            if isinstance(r, SqlFunction):
                found.update(var.schema for var in r.variants)
        return tuple(sorted(found)) if found else (self.schema,)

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
            existing_views=existing_views,
            existing_functions=existing_functions,
            existing_triggers=existing_triggers,
            canonical_views=canonical_views,
            canonical_functions=canonical_functions,
            canonical_triggers=canonical_triggers,
        )
