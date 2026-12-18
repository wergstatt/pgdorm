"""Read-only upgrade dry-run planner (`plan_upgrade`) with zero locks and zero DDL."""

from collections.abc import Sequence
from dataclasses import dataclass, replace

from pgdorm.migrate._catalog import (
    MigrationError,
    MigrationHazard,
    MigrationStep,
    enforce_closed_world_fks,
)
from pgdorm.migrate._exec._batch import MigrationPolicy, unpack_schema_source
from pgdorm.migrate._exec._ledger import list_applied
from pgdorm.migrate._exec._runner import resolve_pending_migrations, validate_migrations
from pgdorm.migrate._exec._step_exec import _group_steps
from pgdorm.migrate._exec._verify import (
    check_migration_ops_fk_closure,
    require_write_pool,
    resolve_managed_schemas,
    resolve_schema,
)
from pgdorm.migrate._plan import Migration, MigrationPlan, compile_plan
from pgdorm.model import AnyTable, FrozenRegistry, Registry
from pgdorm.runtime import Pool

__all__ = [
    "PlannedMigrationUpgrade",
    "UpgradeDryRunPlan",
    "UpgradeStepGroup",
    "plan_upgrade",
]

_DEFAULT_POLICY = MigrationPolicy()


@dataclass(frozen=True, kw_only=True, slots=True)
class UpgradeStepGroup:
    """One transactional batch or standalone non-transactional step in an upgrade preview."""

    transactional: bool
    steps: tuple[MigrationStep, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class PlannedMigrationUpgrade:
    """Compiled dry-run preview for one pending `Migration`."""

    migration: Migration
    plan: MigrationPlan
    groups: tuple[UpgradeStepGroup, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class UpgradeDryRunPlan:
    """Ordered read-only preview returned by `plan_upgrade()`."""

    schema: str
    migrations: tuple[PlannedMigrationUpgrade, ...]

    @property
    def is_empty(self) -> bool:
        return not self.migrations

    @property
    def total_steps(self) -> int:
        return sum(len(item.plan.steps) for item in self.migrations)

    @property
    def hazards(self) -> tuple[MigrationHazard, ...]:
        return tuple(h for item in self.migrations for h in item.plan.hazards)


def _filter_to_version(
    pending: list[Migration], migrations: Sequence[Migration], to: str | None
) -> list[Migration]:
    if to is None:
        return pending
    known_versions = {m.version for m in migrations}
    if to not in known_versions:
        raise MigrationError(
            f"Unknown target migration version {to!r}; available: {sorted(known_versions)!r}"
        )
    return [m for m in pending if m.version <= to]


async def plan_upgrade(
    pool: Pool,
    migrations: Sequence[Migration],
    *,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    tables: Sequence[AnyTable] | Registry | FrozenRegistry = (),
    to: str | None = None,
    policy: MigrationPolicy = _DEFAULT_POLICY,
) -> UpgradeDryRunPlan:
    """Preview pending migrations, TX groups, lock modes, hazards, and SQL without mutating PG."""
    require_write_pool(pool)
    validate_migrations(migrations, caller="plan_upgrade")
    phys_tables, _, _ = unpack_schema_source(tables)
    eff_schemas = schemas if schemas is not None else policy.schemas
    all_ops = tuple(op for m in migrations for op in m.ops)
    target_schema = resolve_schema(
        pool, schema, tables=phys_tables, schemas=eff_schemas, ops=all_ops
    )
    applied = await list_applied(pool, target_schema=target_schema)
    pending = _filter_to_version(
        resolve_pending_migrations(
            migrations,
            applied,
            verify_checksums=policy.verify_checksums,
            allow_newer_migrations=policy.allow_newer_migrations,
        ),
        migrations,
        to,
    )
    managed = resolve_managed_schemas(target_schema, phys_tables, eff_schemas, ops=all_ops)
    await enforce_closed_world_fks(pool, managed)

    planned: list[PlannedMigrationUpgrade] = []
    managed_set = frozenset(managed)
    for mig in pending:
        check_migration_ops_fk_closure(mig.ops, managed_set, target_schema)
        plan = replace(
            compile_plan(
                mig.ops,
                schema=target_schema,
                version=mig.version,
                title=mig.title,
                online=policy.online,
            ),
            before_snapshot_hash=mig.before_snapshot_hash,
            after_snapshot_hash=mig.after_snapshot_hash,
        )
        groups = tuple(
            UpgradeStepGroup(transactional=is_tx, steps=tuple(step for _, step in grp))
            for is_tx, grp in _group_steps(plan.steps)
        )
        planned.append(PlannedMigrationUpgrade(migration=mig, plan=plan, groups=groups))
    return UpgradeDryRunPlan(schema=target_schema, migrations=tuple(planned))
