"""`MigrationApp`: single-source app binding models, schemas, migrations, and policy."""

from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Protocol, runtime_checkable

from pgdorm._compat import frozendict
from pgdorm.migrate._catalog import (
    DriftReport,
    HistoryDivergenceError,
    MigrationError,
    MigrationPlan,
    NamedProto,
    SchemaSnapshot,
)
from pgdorm.migrate._exec._baseline import baseline_schema
from pgdorm.migrate._exec._ledger_models import MigrationRecord
from pgdorm.migrate._exec._ledger_queries import migration_history
from pgdorm.migrate._exec._policy import (
    LockPolicy,
    MigrationPolicy,
    MigrationTablesArg,
    UpgradeDryRunPlan,
    read_only_ignore_tables,
)
from pgdorm.migrate._exec._runner import sync_schema
from pgdorm.migrate._exec._tx_batch import _validate_migration_entries
from pgdorm.migrate._exec._upgrade import upgrade_schema
from pgdorm.migrate._exec._verify import (
    RenameOverrides,
    _check_drift_core,
    _collect_table_fk_violations,
    _plan_migration_core,
    _unpack_tables_arg,
    plan_upgrade,
)
from pgdorm.migrate._exec._verify_queries import (
    ManifestSource,
    QueryCompatReport,
    verify_queries_against_pool,
)
from pgdorm.migrate._plan import (
    Migration,
    discover_migrations,
    full_role_revocation_hazards,
    verify_migration_chain,
)
from pgdorm.model import (
    RESERVED_INTERNAL_SCHEMAS,
    AnyTable,
    Extension,
    FrozenRegistry,
    Grant,
    Registry,
    Role,
    Table,
    TableInfo,
    TypeTable,
    validate_schema_set,
)
from pgdorm.runtime import Pool, ReadPool


@runtime_checkable
class _HasSchemas(Protocol):
    def schemas(self) -> Sequence[str]: ...


@runtime_checkable
class _HasReadOnly(Protocol):
    @property
    def read_only(self) -> object: ...


@runtime_checkable
class _HasSourceDir(Protocol):
    source_dir: Path | None


def _resolve_migrations_dir(
    migrations: Sequence[Migration], migrations_dir: Path | None
) -> Path | None:
    if migrations_dir is not None:
        return _validate_migrations_dir(migrations_dir)
    if isinstance(migrations, _HasSourceDir):
        return _validate_migrations_dir(migrations.source_dir)
    return None


def _resolve_registry_schemas(registry: object) -> tuple[str, ...]:
    if not isinstance(registry, _HasSchemas):
        return ()
    return tuple(str(s) for s in registry.schemas())


def _clean_app_schemas(raw_schemas: Sequence[str]) -> tuple[str, ...]:
    cleaned: list[str] = []
    for s in raw_schemas:
        cs = s.strip()
        if not cs:
            raise ValueError("MigrationApp.schemas entries must be non-empty strings")
        if cs in RESERVED_INTERNAL_SCHEMAS or cs.startswith("pg_"):
            raise ValueError(f"Schema '{cs}' is reserved and cannot be managed by MigrationApp")
        if cs not in cleaned:
            cleaned.append(cs)
    if not cleaned:
        raise ValueError(
            "MigrationApp requires at least one explicit schema (pass schema=, schemas=, "
            "or a pg.Registry)"
        )
    return tuple(cleaned)


def _validate_app_tables(tables: Sequence[type], managed: tuple[str, ...], prim: str) -> None:
    for tbl in tables:
        meta = TableInfo.try_of(tbl)
        if meta is not None and (meta.abstract or meta.temp_mode is not None or meta.read_only):
            continue
        tsch = (meta.schema if meta is not None and meta.schema else None) or prim
        if tsch not in managed:
            tname = meta.table if meta is not None and meta.table else tbl.__name__
            raise MigrationError(f"Table {tsch}.{tname} is outside MigrationApp.schemas {managed}")


def _validate_table_cls(item: object) -> AnyTable:
    if not (isinstance(item, type) and issubclass(item, (Table, TypeTable))):
        raise TypeError(
            "MigrationApp(tables=...) entries must be concrete Table or TypeTable subclasses, "
            f"got {item!r}"
        )
    meta = TableInfo.try_of(item)
    if meta is None or meta.abstract:
        raise TypeError(
            "MigrationApp(tables=...) entries must be concrete Table or TypeTable subclasses, "
            f"got abstract {item.__name__}"
        )
    return item


def _coerce_extra_tables(tables: Sequence[AnyTable] | AnyTable) -> tuple[AnyTable, ...]:
    if isinstance(tables, (str, bytes)):
        raise TypeError(
            "MigrationApp(tables=...) expects a Table/TypeTable subclass or sequence of them, "
            f"not {type(tables).__name__}"
        )
    if isinstance(tables, type) and issubclass(tables, (Table, TypeTable)):
        return (_validate_table_cls(tables),)
    if not isinstance(tables, Sequence):
        raise TypeError(
            "MigrationApp(tables=...) expects a Table/TypeTable subclass or sequence of them, "
            f"got {type(tables).__name__}"
        )
    return tuple(_validate_table_cls(item) for item in tables)


def _validate_migrations_dir(migrations_dir: Path | None) -> Path | None:
    if migrations_dir is not None and not isinstance(migrations_dir, Path):
        raise TypeError(
            f"migrations_dir must be a pathlib.Path, got {type(migrations_dir).__name__}"
        )
    return migrations_dir


class MigrationApp:
    """Single-source migration app binding models/Registry, schemas, migrations, and policy."""

    def __init__(
        self,
        registry: Registry | FrozenRegistry | None = None,
        *,
        tables: Sequence[AnyTable] | AnyTable = (),
        schema: str | None = None,
        schemas: Sequence[str] = (),
        migrations: Sequence[Migration] = (),
        migrations_dir: Path | None = None,
        policy: MigrationPolicy | None = None,
        extensions: Sequence[Extension | str] = (),
    ) -> None:
        if policy is not None and not isinstance(policy, MigrationPolicy):
            raise TypeError(f"policy must be a MigrationPolicy, got {type(policy).__name__}")
        if registry is not None and not (
            hasattr(registry, "tables") and not isinstance(registry, type)
        ):
            raise TypeError(
                "MigrationApp positional argument must be a pg.Registry or FrozenRegistry; "
                f"pass tables=(...) as a keyword argument instead of {type(registry).__name__}"
            )
        validated_migs = _validate_migration_entries(migrations, caller="MigrationApp()")
        verify_migration_chain(validated_migs, check_hashes=False)
        reg_tbls, role_grants, grants, reg_exts = (
            _unpack_tables_arg(registry) if registry is not None else ((), frozendict(), (), ())
        )
        extra_tbls = _coerce_extra_tables(tables)
        tbls = tuple(dict.fromkeys((*reg_tbls, *extra_tbls)))
        self.tables = tbls
        self.role_grants: Mapping[Role, tuple[Grant, ...]] = role_grants
        self.roles = tuple(role_grants)
        self.grants = grants
        raw_exts = [
            (e.name if isinstance(e, NamedProto) else str(e)).strip()
            for e in (*reg_exts, *extensions)
        ]
        self.extensions = tuple(dict.fromkeys(e for e in raw_exts if e))
        self.migrations = validated_migs
        self.migrations_dir = _resolve_migrations_dir(migrations, migrations_dir)

        explicit_schemas = (
            *schemas,
            *(policy.schemas if policy else ()),
            *_resolve_registry_schemas(registry),
        )
        raw_schemas = explicit_schemas or ((schema,) if schema is not None else ())
        managed = _clean_app_schemas(raw_schemas)
        prim = schema.strip() if schema is not None else managed[0]
        if prim not in managed:
            raise ValueError(f"Primary schema '{prim}' must be listed in MigrationApp.schemas")
        _validate_app_tables(tbls, managed, prim)
        if tbls or role_grants:
            validate_schema_set(tbls, roles=role_grants)
        self.schema = prim
        self.schemas = managed
        self.policy = replace(policy or MigrationPolicy(), schemas=managed)

    @property
    def migrations_path(self) -> Path | None:
        return self.migrations_dir

    def _schema_source(self) -> MigrationTablesArg:
        if not self.role_grants and not self.extensions:
            return self.tables
        return Registry(
            *self.tables,
            roles=self.role_grants,
            extensions=self.extensions,
        )

    @staticmethod
    def _require_write_pool(pool: object) -> None:
        is_ro = isinstance(pool, _HasReadOnly) and pool.read_only is True
        if not (hasattr(pool, "transaction") and callable(pool.transaction)) or is_ro:
            raise TypeError(
                f"MigrationApp requires a read-write `pgdorm.Pool`, got {type(pool).__name__}"
            )

    @property
    def online(self) -> bool:
        return self.policy.online

    @property
    def ignore_tables(self) -> frozenset[str]:
        return self.policy.ignore_tables | read_only_ignore_tables(
            self.tables, primary_schema=self.schema
        )

    @property
    def lock_policy(self) -> LockPolicy:
        return self.policy.lock_policy

    def _effective_policy(self, override: MigrationPolicy | None = None) -> MigrationPolicy:
        if override is None:
            return self.policy
        return MigrationPolicy(
            online=override.online,
            verify_checksums=override.verify_checksums and self.policy.verify_checksums,
            allow_destructive=override.allow_destructive or self.policy.allow_destructive,
            allow_breaking=override.allow_breaking or self.policy.allow_breaking,
            allow_drift=override.allow_drift or self.policy.allow_drift,
            allow_newer_migrations=(
                override.allow_newer_migrations or self.policy.allow_newer_migrations
            ),
            accept_schema=override.accept_schema or self.policy.accept_schema,
            schemas=override.schemas or self.policy.schemas,
            ignore_tables=self.ignore_tables | override.ignore_tables,
            lock_policy=override.lock_policy,
        )

    def resolve_migrations(self, migrations_dir: Path | None = None) -> tuple[Migration, ...]:
        _validate_migrations_dir(migrations_dir)
        if migrations_dir is not None:
            if not migrations_dir.is_dir():
                raise MigrationError(f"Migrations directory does not exist: {migrations_dir}")
            return discover_migrations(migrations_dir)
        if self.migrations:
            return self.migrations
        if self.migrations_dir is not None and self.migrations_dir.is_dir():
            return discover_migrations(self.migrations_dir)
        return ()

    def _resolve_or_validate_migs(
        self, migrations: Sequence[Migration] | None, migrations_dir: Path | None, caller: str
    ) -> tuple[Migration, ...]:
        if migrations is not None:
            return _validate_migration_entries(migrations, caller=caller)
        return self.resolve_migrations(migrations_dir)

    def plan_offline(
        self,
        *,
        title: str = "migration",
        schema: str | None = None,
        migrations: Sequence[Migration] | None = None,
        migrations_dir: Path | None = None,
        from_empty: bool = False,
        online: bool | None = None,
        renames: Sequence[str] = (),
        rename_tables: Sequence[str] = (),
    ) -> MigrationPlan:
        """Compute a `MigrationPlan` offline by replaying migrations (or from empty) vs models."""
        from pgdorm.migrate._catalog import SchemaSnapshot, snapshot_from_tables  # noqa: PLC0415
        from pgdorm.migrate._plan import (  # noqa: PLC0415
            compile_plan,
            diff_snapshots_with_renames,
            replay_migrations_to_snapshot,
        )

        prim = schema or self.schema
        desired = snapshot_from_tables(
            *self.tables,
            schema=prim,
            schemas=self.schemas,
            roles=self.role_grants,
            grants=self.grants,
            extensions=self.extensions,
        )
        violations: list[str] = []
        seen: set[tuple[str, str, str, str, str]] = set()
        managed_set = set(self.schemas)
        for tbl in desired.tables.values():
            _collect_table_fk_violations(tbl, managed_set, prim, violations, seen)
        if violations:
            raise MigrationError(
                f"Closed-world FK boundary violation across managed schemas {self.schemas}: "
                + "; ".join(violations)
            )
        current = SchemaSnapshot(schema=prim, tables={})
        if not from_empty:
            resolved_migs = self._resolve_or_validate_migs(
                migrations, migrations_dir, "MigrationApp.plan_offline()"
            )
            verify_migration_chain(resolved_migs)
            current = replay_migrations_to_snapshot(resolved_migs, schema=prim)
        ops = diff_snapshots_with_renames(
            current,
            desired,
            renames=renames,
            rename_tables=rename_tables,
        )
        plan = compile_plan(
            ops,
            schema=prim,
            title=title,
            online=self.policy.online if online is None else online,
            current_snapshot=None,
            target_snapshot=None,
        )
        rev_hazards = full_role_revocation_hazards(current, desired)
        if rev_hazards:
            plan = replace(plan, hazards=(*plan.hazards, *rev_hazards))
        return plan

    def _resolve_plan_migrations(self, migrations_dir: Path | None) -> tuple[Migration, ...]:
        _validate_migrations_dir(migrations_dir)
        if migrations_dir is not None and migrations_dir.is_dir():
            return self.resolve_migrations(migrations_dir)
        return self.resolve_migrations()

    async def _plan_with_live(
        self,
        pool: Pool,
        *,
        schema: str | None = None,
        title: str = "migration",
        policy: MigrationPolicy | None = None,
        migrations_dir: Path | None = None,
        renames: Sequence[str] = (),
        rename_tables: Sequence[str] = (),
    ) -> tuple[MigrationPlan, SchemaSnapshot]:
        self._require_write_pool(pool)
        migs = self._resolve_plan_migrations(migrations_dir)
        verify_migration_chain(migs)
        ov = (
            RenameOverrides(columns=tuple(renames), tables=tuple(rename_tables))
            if (renames or rename_tables)
            else None
        )
        plan, live, _, _ = await _plan_migration_core(
            pool,
            self._schema_source(),
            schema=schema or self.schema,
            title=title,
            policy=self._effective_policy(policy),
            migrations=migs,
            renames=ov,
        )
        return plan, live

    async def plan(
        self,
        pool: Pool,
        *,
        schema: str | None = None,
        title: str = "migration",
        policy: MigrationPolicy | None = None,
        migrations_dir: Path | None = None,
        renames: Sequence[str] = (),
        rename_tables: Sequence[str] = (),
    ) -> MigrationPlan:
        plan, _ = await self._plan_with_live(
            pool,
            schema=schema,
            title=title,
            policy=policy,
            migrations_dir=migrations_dir,
            renames=renames,
            rename_tables=rename_tables,
        )
        return plan

    async def sync(
        self,
        pool: Pool,
        *,
        schema: str | None = None,
        title: str = "sync",
        policy: MigrationPolicy | None = None,
    ) -> MigrationRecord | None:
        self._require_write_pool(pool)
        return await sync_schema(
            pool,
            self._schema_source(),
            schema=schema or self.schema,
            title=title,
            policy=self._effective_policy(policy),
        )

    async def upgrade(
        self,
        pool: Pool,
        *,
        schema: str | None = None,
        migrations: Sequence[Migration] | None = None,
        migrations_dir: Path | None = None,
        to: str | None = None,
        target_version: str | None = None,
        accept_schema: str | None = None,
        policy: MigrationPolicy | None = None,
    ) -> list[MigrationRecord]:
        if to is not None and target_version is not None and to != target_version:
            raise ValueError(
                f"Cannot pass conflicting to={to!r} and target_version={target_version!r}"
            )
        self._require_write_pool(pool)
        migs = self._resolve_or_validate_migs(migrations, migrations_dir, "MigrationApp.upgrade()")
        verify_migration_chain(migs)
        eff_pol = self._effective_policy(policy)
        if accept_schema is not None:
            eff_pol = replace(eff_pol, accept_schema=accept_schema)
        return await upgrade_schema(
            pool,
            migs,
            schema=schema or self.schema,
            tables=self._schema_source(),
            target_version=to if to is not None else target_version,
            policy=eff_pol,
        )

    async def plan_upgrade(
        self,
        pool: Pool,
        *,
        schema: str | None = None,
        migrations: Sequence[Migration] | None = None,
        migrations_dir: Path | None = None,
        to: str | None = None,
        target_version: str | None = None,
        policy: MigrationPolicy | None = None,
    ) -> UpgradeDryRunPlan:
        self._require_write_pool(pool)
        migs = self._resolve_or_validate_migs(
            migrations, migrations_dir, "MigrationApp.plan_upgrade()"
        )
        return await plan_upgrade(
            pool,
            migs,
            schema=schema or self.schema,
            tables=self._schema_source(),
            to=to if to is not None else target_version,
            policy=self._effective_policy(policy),
        )

    async def check_drift(
        self,
        pool: Pool,
        *,
        schema: str | None = None,
        ignore_tables: frozenset[str] = frozenset(),
    ) -> DriftReport:
        self._require_write_pool(pool)
        return await _check_drift_core(
            pool,
            tables=self._schema_source(),
            schema=schema or self.schema,
            schemas=self.schemas,
            ignore_tables=self.ignore_tables | ignore_tables,
            migrations=self.resolve_migrations(),
        )

    async def baseline(
        self,
        pool: Pool,
        *,
        schema: str | None = None,
        as_of: str | Migration | None = None,
        title: str = "baseline",
        policy: MigrationPolicy | None = None,
    ) -> MigrationRecord:
        as_of_ver = as_of.version if isinstance(as_of, Migration) else as_of
        resolved_mig: Migration | None = as_of if isinstance(as_of, Migration) else None
        if as_of_ver is not None:
            migs = self.resolve_migrations()
            matched = next((m for m in migs if m.version == as_of_ver), None)
            if matched is None:
                raise HistoryDivergenceError(
                    f"Baseline version '{as_of_ver}' not found in app.migrations"
                )
            if resolved_mig is None:
                resolved_mig = matched
        self._require_write_pool(pool)
        return await baseline_schema(
            pool,
            self._schema_source(),
            schema=schema or self.schema,
            version=as_of_ver,
            as_of=resolved_mig,
            title=title,
            policy=self._effective_policy(policy),
        )

    async def history(self, pool: ReadPool, *, schema: str | None = None) -> list[MigrationRecord]:
        return await migration_history(pool, schema=schema or self.schema)

    async def verify_queries(self, pool: ReadPool, *, against: ManifestSource) -> QueryCompatReport:
        """Verify queries in `against` via zero-execution PG `Describe` against `pool`."""
        return await verify_queries_against_pool(pool, against)
