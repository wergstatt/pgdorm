"""`pgdorm.migrate._exec` facade: ledger tables, execution policies, runners, and `MigrationApp`."""

from pgdorm.migrate._exec._adopt import adopt_schema as adopt_schema
from pgdorm.migrate._exec._app import MigrationApp as MigrationApp
from pgdorm.migrate._exec._backfill import backfill_batches as backfill_batches
from pgdorm.migrate._exec._baseline import baseline_schema as baseline_schema
from pgdorm.migrate._exec._batch import _group_steps as _group_steps
from pgdorm.migrate._exec._batch import apply_ddl as apply_ddl
from pgdorm.migrate._exec._batch import execute_step as execute_step
from pgdorm.migrate._exec._batch import is_duplicate_role_error as is_duplicate_role_error
from pgdorm.migrate._exec._batch import run_idempotent_create_role as run_idempotent_create_role
from pgdorm.migrate._exec._ledger import acquire_running as acquire_running
from pgdorm.migrate._exec._ledger import ensure_pgdorm_schema as ensure_pgdorm_schema
from pgdorm.migrate._exec._ledger_models import PGDORM_LEDGER_TABLES as PGDORM_LEDGER_TABLES
from pgdorm.migrate._exec._ledger_models import HazardLevelType as HazardLevelType
from pgdorm.migrate._exec._ledger_models import LedgerLayout as LedgerLayout
from pgdorm.migrate._exec._ledger_models import LegacyMigrationRecord as LegacyMigrationRecord
from pgdorm.migrate._exec._ledger_models import LockModeType as LockModeType
from pgdorm.migrate._exec._ledger_models import MigrationEventRecord as MigrationEventRecord
from pgdorm.migrate._exec._ledger_models import MigrationEventType as MigrationEventType
from pgdorm.migrate._exec._ledger_models import MigrationMode as MigrationMode
from pgdorm.migrate._exec._ledger_models import MigrationRecord as MigrationRecord
from pgdorm.migrate._exec._ledger_models import MigrationStatus as MigrationStatus
from pgdorm.migrate._exec._ledger_models import MigrationStepRecord as MigrationStepRecord
from pgdorm.migrate._exec._ledger_queries import adopted_history as adopted_history
from pgdorm.migrate._exec._ledger_queries import complete_migration as complete_migration
from pgdorm.migrate._exec._ledger_queries import fail_migration as fail_migration
from pgdorm.migrate._exec._ledger_queries import latest_applied as latest_applied
from pgdorm.migrate._exec._ledger_queries import migration_events as migration_events
from pgdorm.migrate._exec._ledger_queries import migration_history as migration_history
from pgdorm.migrate._exec._ledger_queries import migration_steps as migration_steps
from pgdorm.migrate._exec._policy import AdoptOptions as AdoptOptions
from pgdorm.migrate._exec._policy import AdoptResult as AdoptResult
from pgdorm.migrate._exec._policy import LockPolicy as LockPolicy
from pgdorm.migrate._exec._policy import MigrationPolicy as MigrationPolicy
from pgdorm.migrate._exec._policy import MigrationTarget as MigrationTarget
from pgdorm.migrate._exec._policy import PlannedMigrationUpgrade as PlannedMigrationUpgrade
from pgdorm.migrate._exec._policy import StepRecordEvent as StepRecordEvent
from pgdorm.migrate._exec._policy import UpgradeDryRunPlan as UpgradeDryRunPlan
from pgdorm.migrate._exec._policy import UpgradeStepGroup as UpgradeStepGroup
from pgdorm.migrate._exec._policy import infer_target_schema as infer_target_schema
from pgdorm.migrate._exec._policy import resolve_managed_schemas as resolve_managed_schemas
from pgdorm.migrate._exec._policy import resolve_target as resolve_target
from pgdorm.migrate._exec._policy import roles_from_ops as roles_from_ops
from pgdorm.migrate._exec._runner import sync_schema as sync_schema
from pgdorm.migrate._exec._upgrade import upgrade_schema as upgrade_schema
from pgdorm.migrate._exec._verify import check_drift as check_drift
from pgdorm.migrate._exec._verify import introspect_schema as introspect_schema
from pgdorm.migrate._exec._verify import plan_migration as plan_migration
from pgdorm.migrate._exec._verify import plan_upgrade as plan_upgrade
from pgdorm.migrate._exec._verify_queries import ManifestSource as ManifestSource
from pgdorm.migrate._exec._verify_queries import QueryCompatFailure as QueryCompatFailure
from pgdorm.migrate._exec._verify_queries import QueryCompatReport as QueryCompatReport
from pgdorm.migrate._exec._verify_queries import QueryManifestEntry as QueryManifestEntry
from pgdorm.migrate._exec._verify_queries import load_query_manifest as load_query_manifest
from pgdorm.migrate._exec._verify_queries import (
    verify_queries_against_pool as verify_queries_against_pool,
)
