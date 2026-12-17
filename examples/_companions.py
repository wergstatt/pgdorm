from dataclasses import dataclass
from enum import StrEnum


class CompanionCategory(StrEnum):
    MIGRATION_STATE = "migration_state"
    LEGACY = "legacy"
    COUNTER_EXAMPLE = "counter_example"
    TYPE_DEMO = "type_demo"
    DML_ARCHIVE = "dml_archive"


@dataclass(frozen=True, kw_only=True, slots=True)
class CompanionEntry:
    example_slug: str
    class_name: str
    category: CompanionCategory
    reason: str


COMPANIONS: tuple[CompanionEntry, ...] = (
    CompanionEntry(
        example_slug="asof_and_knn_joins",
        class_name="TariffQuote",
        category=CompanionCategory.TYPE_DEMO,
        reason="Composite-indexed tariff quote series for asof_join and knn_join demo.",
    ),
    CompanionEntry(
        example_slug="asof_and_knn_joins",
        class_name="UnindexedQuote",
        category=CompanionCategory.COUNTER_EXAMPLE,
        reason="Counter-example missing (dormitory_id, effective_at) index for JoinLintError.",
    ),
    CompanionEntry(
        example_slug="cookbook_bulk_reconciliation_staging",
        class_name="ReconciliationBatch",
        category=CompanionCategory.TYPE_DEMO,
        reason=(
            "Reconciliation audit table showcasing PG 18 NOT ENFORCED CHECK/FK "
            "and AlterConstraintEnforced."
        ),
    ),
    CompanionEntry(
        example_slug="cookbook_operational_doctor_and_types",
        class_name="DoorGateway",
        category=CompanionCategory.TYPE_DEMO,
        reason=(
            "Operational gateway table showcasing TypeDecorator, CustomType(macaddr), "
            "and Registry.freeze()."
        ),
    ),
    CompanionEntry(
        example_slug="cookbook_operational_doctor_and_types",
        class_name="GatewaySubnet",
        category=CompanionCategory.TYPE_DEMO,
        reason=(
            "Network subnet table showcasing pg.Inet, pg.Cidr, inet_contained_by, "
            "and pg.PgInfinity range bounds."
        ),
    ),
    CompanionEntry(
        example_slug="extensions_and_jsonb",
        class_name="CabanaHold",
        category=CompanionCategory.TYPE_DEMO,
        reason="TemporalForeignKey and partial Exclude constraint demo table.",
    ),
    CompanionEntry(
        example_slug="extensions_and_jsonb",
        class_name="CabanaWindow",
        category=CompanionCategory.TYPE_DEMO,
        reason="TemporalUnique parent window referenced by CabanaHold PERIOD foreign key.",
    ),
    CompanionEntry(
        example_slug="extensions_and_jsonb",
        class_name="ExternalOrder",
        category=CompanionCategory.TYPE_DEMO,
        reason=(
            "Managed table showcasing pg.logical_fk, write-once immutable columns, "
            "and client-supplied public_id."
        ),
    ),
    CompanionEntry(
        example_slug="extensions_and_jsonb",
        class_name="GuestPreference",
        category=CompanionCategory.TYPE_DEMO,
        reason="Typed pg.jsonb() discriminated union and custom extension index demo table.",
    ),
    CompanionEntry(
        example_slug="extensions_and_jsonb",
        class_name="LegacyCustomer",
        category=CompanionCategory.LEGACY,
        reason="Read-only external customer stub referenced via pg.logical_fk.",
    ),
    CompanionEntry(
        example_slug="extensions_and_jsonb",
        class_name="StageNodeRoot",
        category=CompanionCategory.TYPE_DEMO,
        reason=(
            "Keyed pg_temp state table showcasing tx.iterate_keyed() pure-SQL fixpoint "
            "and Table.alias() DML."
        ),
    ),
    CompanionEntry(
        example_slug="extensions_and_jsonb",
        class_name="TelemetryReading",
        category=CompanionCategory.TYPE_DEMO,
        reason="ExternalPartition demo table showcasing extension-managed partitioning.",
    ),
    CompanionEntry(
        example_slug="mig_advanced_pg_evolution",
        class_name="RoomCategoryType",
        category=CompanionCategory.MIGRATION_STATE,
        reason="Evolved TypeTable state for advanced PostgreSQL migration demo.",
    ),
    CompanionEntry(
        example_slug="mig_advanced_pg_evolution",
        class_name="FrontDeskNote",
        category=CompanionCategory.MIGRATION_STATE,
        reason="RLS-enabled FrontDeskNote state matching the applied policy migration.",
    ),
    CompanionEntry(
        example_slug="mig_backfills_expand_contract",
        class_name="Guest",
        category=CompanionCategory.MIGRATION_STATE,
        reason="Expand/contract Guest states (AfterExpand, AfterContract).",
    ),
    CompanionEntry(
        example_slug="mig_blueprints_and_sync",
        class_name="Dormitory",
        category=CompanionCategory.MIGRATION_STATE,
        reason="Target Dormitory blueprint state for schema sync demo.",
    ),
    CompanionEntry(
        example_slug="mig_blueprints_and_sync",
        class_name="MaintenanceNote",
        category=CompanionCategory.MIGRATION_STATE,
        reason="Added table in blueprint sync demonstration.",
    ),
    CompanionEntry(
        example_slug="mig_blueprints_and_sync",
        class_name="ScratchTempLog",
        category=CompanionCategory.MIGRATION_STATE,
        reason="Temporary table excluded from permanent schema diff.",
    ),
    CompanionEntry(
        example_slug="mig_cli_and_ci_gates",
        class_name="UnmanagedNote",
        category=CompanionCategory.MIGRATION_STATE,
        reason="Drift-detection table for CLI and CI migration gate demo.",
    ),
    CompanionEntry(
        example_slug="mig_locks_pgbouncer_recovery",
        class_name="Booking",
        category=CompanionCategory.MIGRATION_STATE,
        reason="Evolved Booking state for lock-timeout and recovery demo.",
    ),
    CompanionEntry(
        example_slug="mig_locks_pgbouncer_recovery",
        class_name="Guest",
        category=CompanionCategory.MIGRATION_STATE,
        reason="Evolved Guest state for lock-timeout and recovery demo.",
    ),
    CompanionEntry(
        example_slug="mig_online_ddl_and_hazards",
        class_name="Room",
        category=CompanionCategory.MIGRATION_STATE,
        reason="Online DDL hazard states (OnlineHardened, RewriteBlocked, DropOutOfService).",
    ),
    CompanionEntry(
        example_slug="mig_versioned_migrations",
        class_name="Guest",
        category=CompanionCategory.MIGRATION_STATE,
        reason="Versioned migration target state for Guest.",
    ),
    CompanionEntry(
        example_slug="online_migrations",
        class_name="Guest",
        category=CompanionCategory.MIGRATION_STATE,
        reason="V2 Guest state for online migration demonstration.",
    ),
    CompanionEntry(
        example_slug="rbac_and_rls",
        class_name="DormWing",
        category=CompanionCategory.TYPE_DEMO,
        reason="Multi-wing tenant anchor for declarative RBAC, correlated RLS, and ScopedPool.",
    ),
    CompanionEntry(
        example_slug="rbac_and_rls",
        class_name="WingJournal",
        category=CompanionCategory.TYPE_DEMO,
        reason="Declarative pg.Policy table with correlated EXISTS subquery and FORCE RLS.",
    ),
    CompanionEntry(
        example_slug="rbac_and_rls",
        class_name="WingStaff",
        category=CompanionCategory.TYPE_DEMO,
        reason="Indexed membership table queried inside correlated EXISTS RLS policy.",
    ),
    CompanionEntry(
        example_slug="schema_guardrails",
        class_name="AccessZoneType",
        category=CompanionCategory.TYPE_DEMO,
        reason="TypeTable showcasing multi-role auto-FKs and read-only DML guardrails.",
    ),
    CompanionEntry(
        example_slug="schema_guardrails",
        class_name="Keycard",
        category=CompanionCategory.TYPE_DEMO,
        reason="Guardrails demo table with UniqueNulls, on_delete, and multi-role TypeTable FKs.",
    ),
    CompanionEntry(
        example_slug="schema_guardrails",
        class_name="KeycardBatch",
        category=CompanionCategory.TYPE_DEMO,
        reason="All-defaults parent table demonstrating default-only INSERT and topological DDL.",
    ),
    CompanionEntry(
        example_slug="type_table_evolution",
        class_name="Room",
        category=CompanionCategory.MIGRATION_STATE,
        reason="V2 Room referencing evolved RoomCategoryType.",
    ),
    CompanionEntry(
        example_slug="type_table_evolution",
        class_name="RoomCategoryType",
        category=CompanionCategory.MIGRATION_STATE,
        reason="V2 RoomCategoryType with added enum member.",
    ),
)
