from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from pgdorm.migrate._catalog import (
    DriftReport,
    LockPolicy,
    MigrationError,
    normalize_managed_schemas,
)
from pgdorm.migrate._exec._batch import MigrationPolicy
from pgdorm.migrate._exec._runner import (
    baseline_schema,
    check_drift,
    plan_migration,
    sync_schema,
    upgrade_schema,
)
from pgdorm.migrate._exec._schema import MigrationRecord
from pgdorm.migrate._plan import Migration, MigrationPlan, validate_migration_versions
from pgdorm.model import AnyTable, FrozenRegistry, Registry, Role
from pgdorm.runtime import Pool


def _check_member_schema(kind: str, sch: str, name: str, managed: frozenset[str]) -> None:
    if sch not in managed:
        raise MigrationError(
            f"{kind} {sch}.{name!r} is outside MigrationApp.schemas {sorted(managed)!r}."
        )


def _validate_app_schema_membership(
    managed: frozenset[str],
    default_schema: str,
    tables: Sequence[AnyTable],
) -> None:
    for tbl in tables:
        if not (tbl.__pg_abstract__ or tbl.__pg_read_only__ or tbl.__pg_temp_mode__ is not None):
            _check_member_schema(
                "Table", tbl.__pg_schema__ or default_schema, tbl.__pg_table__, managed
            )


def _infer_app_schemas(tables: Sequence[AnyTable], *, default_schema: str) -> tuple[str, ...]:
    found = {
        tbl.__pg_schema__ or default_schema
        for tbl in tables
        if not (tbl.__pg_abstract__ or tbl.__pg_read_only__ or tbl.__pg_temp_mode__ is not None)
    }
    return tuple(sorted(found)) if found else (default_schema,)


@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationApp:
    """Typed application manifest pointed to by `[tool.pgdorm] app = "module:attr"`."""

    registry: Registry | FrozenRegistry | None = field(
        default=None, kw_only=False, repr=False, compare=False
    )
    tables: tuple[AnyTable, ...] = ()
    roles: tuple[Role, ...] = ()
    schemas: Sequence[str] = ()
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

    def __post_init__(self) -> None:
        tables = tuple(self.tables)
        roles = tuple(self.roles)
        if self.registry is not None:
            if not isinstance(self.registry, (Registry, FrozenRegistry)):
                raise TypeError(
                    "MigrationApp positional argument must be a pg.Registry or FrozenRegistry, "
                    f"got {type(self.registry).__name__}."
                )
            tables = tuple(dict.fromkeys((*self.registry.tables, *tables)))
            roles = tuple(dict.fromkeys((*self.registry.roles, *roles)))
        object.__setattr__(self, "tables", tables)
        object.__setattr__(self, "roles", roles)

        raw_schemas = self.schemas
        if not raw_schemas and self.registry is not None:
            raw_schemas = _infer_app_schemas(tables, default_schema=self.schema or "public")
        norm_schemas = normalize_managed_schemas(raw_schemas)
        object.__setattr__(self, "schemas", norm_schemas)
        eff_schema = self.schema or norm_schemas[0]
        if eff_schema not in norm_schemas:
            raise ValueError(
                f"Default schema {eff_schema!r} must be listed in MigrationApp.schemas "
                f"{norm_schemas!r}."
            )
        object.__setattr__(self, "schema", eff_schema)
        object.__setattr__(self, "extensions", tuple(sorted(set(self.extensions))))
        _validate_app_schema_membership(frozenset(norm_schemas), eff_schema, tables)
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

    def _policy(self) -> MigrationPolicy:
        return MigrationPolicy(
            schemas=self.schemas,
            online=self.online,
            lock_policy=self.lock_policy,
            ignore_tables=self.ignore_tables,
        )

    def _schema_source(self) -> tuple[AnyTable, ...] | Registry:
        if self.roles:
            return Registry(*self.tables, roles=self.roles)
        return self.tables

    async def plan(
        self,
        pool: Pool,
        *,
        title: str = "plan",
        online: bool | None = None,
    ) -> MigrationPlan:
        return await plan_migration(
            pool,
            self._schema_source(),
            schema=self.schema,
            schemas=self.schemas,
            title=title,
            online=online,
            policy=self._policy(),
        )

    async def upgrade(
        self,
        pool: Pool,
        *,
        migrations: Sequence[Migration] | None = None,
        to: str | None = None,
        allow_destructive: bool = False,
        allow_breaking: bool = False,
    ) -> list[MigrationRecord]:
        return await upgrade_schema(
            pool,
            self.migrations if migrations is None else migrations,
            schema=self.schema,
            schemas=self.schemas,
            tables=self._schema_source(),
            to=to,
            allow_destructive=allow_destructive,
            allow_breaking=allow_breaking,
            policy=self._policy(),
        )

    async def sync(
        self,
        pool: Pool,
        *,
        title: str,
        allow_destructive: bool = False,
        allow_breaking: bool = False,
        allow_drift: bool = False,
    ) -> MigrationRecord | None:
        return await sync_schema(
            pool,
            self._schema_source(),
            title=title,
            schema=self.schema,
            schemas=self.schemas,
            allow_destructive=allow_destructive,
            allow_breaking=allow_breaking,
            allow_drift=allow_drift,
            policy=self._policy(),
        )

    async def baseline(
        self,
        pool: Pool,
        *,
        title: str = "baseline",
        as_of: Migration | None = None,
    ) -> MigrationRecord:
        return await baseline_schema(
            pool,
            self._schema_source(),
            schema=self.schema,
            schemas=self.schemas,
            title=title,
            as_of=as_of,
            ignore_tables=self.ignore_tables,
        )

    async def check_drift(self, pool: Pool) -> DriftReport:
        return await check_drift(
            pool,
            schema=self.schema,
            schemas=self.schemas,
            tables=self._schema_source(),
            ignore_tables=self.ignore_tables,
        )
