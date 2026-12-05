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
        example_slug="assimilating_legacy_hostel",
        class_name="BunkStay",
        category=CompanionCategory.LEGACY,
        reason="Legacy hostel stay table snapshots (V1/V2) during assimilation.",
    ),
    CompanionEntry(
        example_slug="hall_of_shame",
        class_name="ConciergeItem",
        category=CompanionCategory.COUNTER_EXAMPLE,
        reason="Hall-of-shame counter-example table for schema/query anti-patterns.",
    ),
    CompanionEntry(
        example_slug="hall_of_shame",
        class_name="DispatchArchive",
        category=CompanionCategory.COUNTER_EXAMPLE,
        reason="Hall-of-shame counter-example archive table.",
    ),
    CompanionEntry(
        example_slug="hall_of_shame",
        class_name="DispatchJob",
        category=CompanionCategory.COUNTER_EXAMPLE,
        reason="Hall-of-shame counter-example queue table.",
    ),
    CompanionEntry(
        example_slug="hall_of_shame",
        class_name="DormEvent",
        category=CompanionCategory.COUNTER_EXAMPLE,
        reason="Hall-of-shame counter-example event table.",
    ),
    CompanionEntry(
        example_slug="hall_of_shame",
        class_name="StayCheckin",
        category=CompanionCategory.COUNTER_EXAMPLE,
        reason="Hall-of-shame counter-example check-in table.",
    ),
    CompanionEntry(
        example_slug="hall_of_shame",
        class_name="WingNode",
        category=CompanionCategory.COUNTER_EXAMPLE,
        reason="Hall-of-shame counter-example hierarchy table.",
    ),
    CompanionEntry(
        example_slug="mig_adopting_legacy_schemas",
        class_name="Bunk",
        category=CompanionCategory.LEGACY,
        reason="Normalized singular target table during legacy schema adoption.",
    ),
    CompanionEntry(
        example_slug="mig_adopting_legacy_schemas",
        class_name="LegacyTariff",
        category=CompanionCategory.LEGACY,
        reason="Legacy tariff table adopted during brownfield migration.",
    ),
    CompanionEntry(
        example_slug="mig_adopting_legacy_schemas",
        class_name="RoomKind",
        category=CompanionCategory.LEGACY,
        reason="Normalized singular lookup table during legacy schema adoption.",
    ),
    CompanionEntry(
        example_slug="mig_advanced_pg_evolution",
        class_name="RoomCategoryType",
        category=CompanionCategory.MIGRATION_STATE,
        reason="Evolved TypeTable state for advanced PostgreSQL migration demo.",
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
