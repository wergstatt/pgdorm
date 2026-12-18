from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from pgdorm.migrate._catalog import (
    DriftReport,
    HistoryDivergenceError,
    LockPolicy,
    MigrationError,
    merge_extension_specs,
    normalize_managed_schemas,
)
from pgdorm.migrate._exec._batch import MigrationPolicy
from pgdorm.migrate._exec._runner import (
    baseline_schema,
    check_drift,
    plan_migration,
    sync_schema,
    upgrade_schema,
    validate_migrations,
)
from pgdorm.migrate._exec._schema import MigrationRecord
from pgdorm.migrate._plan import (
    Migration,
    MigrationPlan,
    discover_migrations,
    validate_migration_versions,
)
from pgdorm.model import AnyTable, Extension, FrozenRegistry, Registry, Role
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


def _has_migration_files(directory: Path) -> bool:
    return directory.is_dir() and any(not p.name.startswith("_") for p in directory.glob("*.py"))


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
    extensions: Sequence[Extension | str] = ()
    migrations_dir: str | Path = "migrations"
    schema: str = ""
    ignore_tables: frozenset[str] = frozenset()
    online: bool = True
    lock_timeout: str = "2s"
    statement_timeout: str = "30s"
    lock_retries: int = 3
    lock_retry_delay: float = 0.2
    _extension_specs: tuple[Extension, ...] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        tables = tuple(self.tables)
        roles = tuple(self.roles)
        reg_exts: tuple[Extension, ...] = ()
        if self.registry is not None:
            if not isinstance(self.registry, (Registry, FrozenRegistry)):
                raise TypeError(
                    "MigrationApp positional argument must be a pg.Registry or FrozenRegistry, "
                    f"got {type(self.registry).__name__}."
                )
            tables = tuple(dict.fromkeys((*self.registry.tables, *tables)))
            roles = tuple(dict.fromkeys((*self.registry.roles, *roles)))
            reg_exts = self.registry.extensions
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
        ext_specs = merge_extension_specs(reg_exts, self.extensions)
        object.__setattr__(self, "_extension_specs", ext_specs)
        object.__setattr__(self, "extensions", tuple(e.name for e in ext_specs))
        _validate_app_schema_membership(frozenset(norm_schemas), eff_schema, tables)
        validate_migrations(self.migrations, caller="MigrationApp")
        validate_migration_versions([m.version for m in self.migrations])

    @property
    def migrations_path(self) -> Path:
        return Path(self.migrations_dir)

    def resolve_migrations(self, migrations_dir: str | Path | None = None) -> tuple[Migration, ...]:
        if migrations_dir is not None:
            path = Path(migrations_dir)
            if not path.is_dir():
                raise MigrationError(f"Migrations directory does not exist: {path}")
            return discover_migrations(path)
        if self.migrations:
            return self.migrations
        if _has_migration_files(self.migrations_path):
            return discover_migrations(self.migrations_path)
        return ()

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
        if self.roles or self._extension_specs:
            return Registry(*self.tables, roles=self.roles, extensions=self._extension_specs)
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
        allow_newer_migrations: bool = False,
        verify_checksums: bool = True,
    ) -> list[MigrationRecord]:
        return await upgrade_schema(
            pool,
            self.resolve_migrations() if migrations is None else migrations,
            schema=self.schema,
            schemas=self.schemas,
            tables=self._schema_source(),
            to=to,
            policy=replace(
                self._policy(),
                allow_destructive=allow_destructive,
                allow_breaking=allow_breaking,
                allow_newer_migrations=allow_newer_migrations,
                verify_checksums=verify_checksums,
            ),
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
            policy=replace(
                self._policy(),
                allow_destructive=allow_destructive,
                allow_breaking=allow_breaking,
                allow_drift=allow_drift,
            ),
        )

    async def baseline(
        self,
        pool: Pool,
        *,
        title: str = "baseline",
        as_of: Migration | str | None = None,
    ) -> MigrationRecord:
        target_mig: Migration | None
        if isinstance(as_of, str):
            target_mig = next((m for m in self.resolve_migrations() if m.version == as_of), None)
            if target_mig is None:
                raise HistoryDivergenceError(
                    f"Baseline version {as_of!r} not found in app.migrations."
                )
        else:
            target_mig = as_of
        return await baseline_schema(
            pool,
            self._schema_source(),
            schema=self.schema,
            schemas=self.schemas,
            title=title,
            as_of=target_mig,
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
