"""Read-only upgrade dry-run planner (`plan_upgrade`) with zero locks and zero DDL."""

from collections.abc import Sequence
from dataclasses import dataclass

from pgdorm.migrate._catalog import MigrationHazard, MigrationStep
from pgdorm.migrate._exec._policy import (
    DEFAULT_POLICY,
    MigrationPolicy,
    TargetSource,
    resolve_target,
)
from pgdorm.migrate._exec._runner_steps import prepare_pending_plans
from pgdorm.migrate._exec._step_groups import group_steps
from pgdorm.migrate._plan import Migration, MigrationPlan
from pgdorm.runtime import ReadPool

__all__ = [
    "PlannedMigrationUpgrade",
    "UpgradeDryRunPlan",
    "UpgradeStepGroup",
    "plan_upgrade",
]

_DEFAULT_POLICY = DEFAULT_POLICY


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


async def plan_upgrade(
    pool: ReadPool,
    migrations: Sequence[Migration],
    *,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    tables: TargetSource = (),
    to: str | None = None,
    policy: MigrationPolicy = _DEFAULT_POLICY,
) -> UpgradeDryRunPlan:
    """Preview pending migrations, TX groups, lock modes, hazards, and SQL without mutating PG."""
    resolved_target = resolve_target(tables, schema=schema, schemas=schemas)
    target_schema, _, _, _, compiled = await prepare_pending_plans(
        pool,
        migrations,
        target=resolved_target,
        to=to,
        policy=policy,
        dry_run=True,
    )
    planned = tuple(
        PlannedMigrationUpgrade(
            migration=mig,
            plan=plan,
            groups=tuple(
                UpgradeStepGroup(transactional=is_tx, steps=tuple(step for _, step in grp))
                for is_tx, grp in group_steps(plan.steps)
            ),
        )
        for mig, plan in compiled
    )
    return UpgradeDryRunPlan(schema=target_schema, migrations=planned)
