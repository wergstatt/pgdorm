from pgdorm.migrate._assimilate._adoption import (
    AdoptionImpactWarning,
    AdoptionMap,
    AdoptionPlan,
    TableMapping,
    assimilate_column_name,
    assimilate_table_name,
    singularize_ident,
    suggest_adoption_map,
)
from pgdorm.migrate._assimilate._adoption_ops import (
    build_adoption_ops,
    detect_rename_impacts,
    validate_adoption_map,
)
from pgdorm.migrate._assimilate._audit import (
    LEGACY_MIGRATION_TABLES,
    analyze_onboarding,
)
from pgdorm.migrate._assimilate._audit_models import (
    CatalogExtras,
    ExclusionConstraintInfo,
    FkMetaInfo,
    OnboardingFinding,
    OnboardingReport,
    OnboardingWorkflowStep,
    RoutineInfo,
    TriggerInfo,
    TypeTableCandidate,
    ViewInfo,
)
from pgdorm.migrate._assimilate._audit_pg import (
    audit_schema,
    discover_required_extensions,
    introspect_catalog_extras,
)
from pgdorm.migrate._assimilate._codegen import (
    ScaffoldResult,
    scaffold_models,
    snake_to_pascal,
)
from pgdorm.migrate._assimilate._external import (
    ExternalPlanPhases,
    render_phased_sql,
    split_plan_phases,
)
from pgdorm.migrate._assimilate._legacy import (
    legacy_check,
    legacy_default,
    legacy_generated,
    legacy_where,
)
from pgdorm.migrate._assimilate._legacy_routines import (
    LegacyRoutines,
    legacy_routines,
)
from pgdorm.migrate._assimilate._rules import (
    ONBOARDING_RULES,
    RULE_BY_CODE,
    AuditSeverity,
    OnboardingRule,
)
from pgdorm.migrate._assimilate._runner import (
    ExternalSqlExecutor,
    execute_plan_tx,
    finalize_external,
    plan_adoption,
    scaffold_from_db,
    sync_identity_from_max,
)
from pgdorm.migrate._assimilate._sequences import (
    SequenceState,
    SerialConversionSpec,
    apply_serial_conversions,
    check_unshared_sequence,
    parse_nextval_ref,
)

__all__ = [
    "LEGACY_MIGRATION_TABLES",
    "ONBOARDING_RULES",
    "RULE_BY_CODE",
    "AdoptionImpactWarning",
    "AdoptionMap",
    "AdoptionPlan",
    "AuditSeverity",
    "CatalogExtras",
    "ExclusionConstraintInfo",
    "ExternalPlanPhases",
    "ExternalSqlExecutor",
    "FkMetaInfo",
    "LegacyRoutines",
    "OnboardingFinding",
    "OnboardingReport",
    "OnboardingRule",
    "OnboardingWorkflowStep",
    "RoutineInfo",
    "ScaffoldResult",
    "SequenceState",
    "SerialConversionSpec",
    "TableMapping",
    "TriggerInfo",
    "TypeTableCandidate",
    "ViewInfo",
    "analyze_onboarding",
    "apply_serial_conversions",
    "assimilate_column_name",
    "assimilate_table_name",
    "audit_schema",
    "build_adoption_ops",
    "check_unshared_sequence",
    "detect_rename_impacts",
    "discover_required_extensions",
    "execute_plan_tx",
    "finalize_external",
    "introspect_catalog_extras",
    "legacy_check",
    "legacy_default",
    "legacy_generated",
    "legacy_routines",
    "legacy_where",
    "parse_nextval_ref",
    "plan_adoption",
    "render_phased_sql",
    "scaffold_from_db",
    "scaffold_models",
    "singularize_ident",
    "snake_to_pascal",
    "split_plan_phases",
    "suggest_adoption_map",
    "sync_identity_from_max",
    "validate_adoption_map",
]
