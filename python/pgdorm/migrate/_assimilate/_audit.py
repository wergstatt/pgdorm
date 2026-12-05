from pgdorm.migrate._assimilate._audit_boundary import check_cross_boundary_fks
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
    _is_fk_covered_in_snapshot,
    is_likely_plural,
)
from pgdorm.migrate._assimilate._audit_table_checks import (
    check_table_columns,
    check_table_constraints,
    check_table_naming,
    check_table_primary_key,
    detect_type_table_candidates,
    make_finding,
)
from pgdorm.migrate._assimilate._rules import AuditSeverity
from pgdorm.migrate._catalog import PGDORM_SCHEMA, SchemaSnapshot
from pgdorm.migrate.enums import OnboardingPhase, RuleCategory

__all__ = [
    "CatalogExtras",
    "ExclusionConstraintInfo",
    "FkMetaInfo",
    "OnboardingFinding",
    "OnboardingReport",
    "OnboardingWorkflowStep",
    "RoutineInfo",
    "TriggerInfo",
    "TypeTableCandidate",
    "ViewInfo",
    "_is_fk_covered_in_snapshot",
    "analyze_onboarding",
    "is_likely_plural",
]


def _build_workflow_steps(
    findings: list[OnboardingFinding],
    extras: CatalogExtras,
) -> tuple[OnboardingWorkflowStep, ...]:
    steps: list[OnboardingWorkflowStep] = []

    def _add(phase: OnboardingPhase, summary: str, detail: str) -> None:
        steps.append(
            OnboardingWorkflowStep(
                phase=phase, order=len(steps) + 1, summary=summary, detail=detail
            )
        )

    if any(f.severity is AuditSeverity.BLOCKER for f in findings):
        _add(
            OnboardingPhase.PRE_DDL,
            "Resolve unsupported schema blockers",
            "Address every [BLOCKER] finding (or exclude unsupported tables via --ignore-table).",
        )
    if extras.views or extras.triggers or extras.routines:
        _add(
            OnboardingPhase.PRE_DDL,
            "Inspect unmanaged views, triggers, and routines",
            f"Review {len(extras.views)} view(s), {len(extras.triggers)} trigger(s), "
            f"and {len(extras.routines)} routine(s); drop blocking views inside an "
            "external TX if altering columns.",
        )
    _add(
        OnboardingPhase.DDL,
        "Scaffold models, review AdoptionMap, and execute transactional DDL",
        "Run `pgdorm scaffold` and `pgdorm adopt-plan` (use `execute_plan_tx` inside a "
        "psycopg3 transaction when recreating views/functions atomically).",
    )
    if extras.views or extras.routines:
        _add(
            OnboardingPhase.POST_DDL,
            "Recreate adjusted views, materialized views, and routines",
            "Update SQL bodies to target assimilated table/column names before "
            "committing the external TX.",
        )
    _add(
        OnboardingPhase.POST_COMMIT,
        "Run CONCURRENTLY indexes, VALIDATE constraints, and record ledger",
        "Run `finalize_external()` or `pgdorm upgrade`, then verify `pgdorm drift`.",
    )
    return tuple(steps)


LEGACY_MIGRATION_TABLES: frozenset[str] = frozenset(
    {
        "alembic_version",
        "ar_internal_metadata",
        "django_migrations",
        "flyway_schema_history",
        "knex_migrations",
        "knex_migrations_lock",
        "_prisma_migrations",
        "schema_migrations",
    }
)


def is_legacy_migration_table(table_name: str) -> bool:
    return table_name in LEGACY_MIGRATION_TABLES or table_name.startswith("alembic_version_")


def _check_legacy_migration_tables(
    snapshot: SchemaSnapshot, auto_ignored: set[str], findings: list[OnboardingFinding]
) -> None:
    for tname in sorted(snapshot.tables):
        if tname not in auto_ignored and is_legacy_migration_table(tname):
            auto_ignored.add(tname)
            msg = f"Detected legacy migration/tool table {tname!r}; auto-added to ignore_tables."
            findings.append(
                make_finding(
                    "LEGACY_MIGRATION_TABLE",
                    object_kind="table",
                    object_name=tname,
                    table=tname,
                    message=msg,
                )
            )


def _check_schema_blockers(
    snapshot: SchemaSnapshot,
    ext: CatalogExtras,
    auto_ignored: set[str],
    findings: list[OnboardingFinding],
) -> None:
    if snapshot.schema == PGDORM_SCHEMA:
        findings.append(
            make_finding(
                "RESERVED_SCHEMA_PGDORM",
                object_kind="schema",
                object_name=snapshot.schema,
                table=None,
                message="Target schema '_pgdorm' is reserved for pgdorm's internal ledger.",
            )
        )
    for ft in ext.foreign_tables:
        if ft not in auto_ignored:
            findings.append(
                make_finding(
                    "FOREIGN_TABLE_PRESENT",
                    object_kind="foreign_table",
                    object_name=ft,
                    table=ft,
                    message=f"Foreign table {ft!r} cannot be managed by pgdorm.migrate.",
                )
            )
    for child_t, parent_t in ext.inherited_tables:
        if child_t not in auto_ignored:
            findings.append(
                make_finding(
                    "PG_TABLE_INHERITANCE",
                    object_kind="table",
                    object_name=child_t,
                    table=child_t,
                    message=f"Table {child_t!r} uses classical PostgreSQL INHERITS ({parent_t!r}).",
                )
            )
    for excl in ext.exclusion_constraints:
        if excl.table not in auto_ignored:
            findings.append(
                make_finding(
                    "EXCLUSION_CONSTRAINT",
                    object_kind="constraint",
                    object_name=excl.name,
                    table=excl.table,
                    message=(
                        f"Exclusion constraint {excl.name!r} on {excl.table!r}: {excl.definition}"
                    ),
                )
            )


def _check_fk_metas(
    ext: CatalogExtras, auto_ignored: set[str], findings: list[OnboardingFinding]
) -> None:
    for fkm in ext.fk_metas:
        if fkm.table in auto_ignored:
            continue
        if fkm.on_update:
            findings.append(
                make_finding(
                    "FK_ON_UPDATE_ACTION",
                    object_kind="foreign_key",
                    object_name=fkm.name,
                    table=fkm.table,
                    message=f"FK {fkm.name!r} on {fkm.table!r} defines ON UPDATE {fkm.on_update}.",
                )
            )
        if fkm.deferrable:
            findings.append(
                make_finding(
                    "DEFERRABLE_CONSTRAINT",
                    object_kind="constraint",
                    object_name=fkm.name,
                    table=fkm.table,
                    message=f"Constraint {fkm.name!r} on {fkm.table!r} is DEFERRABLE.",
                )
            )


def _check_unmanaged_objects(
    schema: str,
    ext: CatalogExtras,
    auto_ignored: set[str],
    findings: list[OnboardingFinding],
) -> None:
    for view in ext.views:
        kind_s = "Materialized view" if view.materialized else "View"
        dep_note = (
            f" (depends on: {', '.join(view.depends_on_tables)})" if view.depends_on_tables else ""
        )
        findings.append(
            make_finding(
                "VIEW_PRESENT",
                object_kind="materialized_view" if view.materialized else "view",
                object_name=view.name,
                table=None,
                message=f"{kind_s} {view.name!r}{dep_note} is unmanaged by pgdorm.migrate.",
            )
        )
    for rt in ext.routines:
        findings.append(
            make_finding(
                "FUNCTION_OR_PROC_PRESENT",
                object_kind=rt.kind,
                object_name=rt.name,
                table=None,
                message=f"{rt.kind.title()} {rt.name!r} is unmanaged by pgdorm.migrate.",
            )
        )
    for trg in ext.triggers:
        if trg.table not in auto_ignored:
            findings.append(
                make_finding(
                    "TRIGGER_PRESENT",
                    object_kind="trigger",
                    object_name=trg.name,
                    table=trg.table,
                    message=(
                        f"Trigger {trg.name!r} on {trg.table!r} -> {trg.function_name}() "
                        "is unmanaged by pgdorm.migrate."
                    ),
                )
            )
    for pol_table, pol_name in ext.rls_policies:
        if pol_table not in auto_ignored:
            findings.append(
                make_finding(
                    "RLS_POLICY_PRESENT",
                    object_kind="policy",
                    object_name=pol_name,
                    table=pol_table,
                    message=(
                        f"RLS policy {pol_name!r} on {pol_table!r} is unmanaged by pgdorm.migrate."
                    ),
                )
            )
    for ext_name in ext.extensions:
        findings.append(
            make_finding(
                "EXTENSION_PRESENT",
                object_kind="extension",
                object_name=ext_name,
                table=None,
                message=f"Extension {ext_name!r} is installed in schema {schema!r}.",
            )
        )


def _check_ext_tables(ext: CatalogExtras, findings: list[OnboardingFinding]) -> None:
    act = "Excluded automatically from introspection, diffing, and scaffolding."
    findings.extend(
        OnboardingFinding(
            code="EXTENSION_OWNED_TABLE",
            severity=AuditSeverity.INFO,
            category=RuleCategory.UNMANAGED,
            object_kind="table",
            object_name=t,
            table=t,
            message=f"Table {t!r} is owned by extension {e}.",
            suggestion=act,
            auto_fixable=False,
            doc_anchor="unmanaged-objects",
        )
        for t, e in ext.extension_owned_tables
    )


def analyze_onboarding(
    snapshot: SchemaSnapshot,
    extras: CatalogExtras | None = None,
    *,
    ignore_tables: frozenset[str] = frozenset(),
) -> OnboardingReport:
    """Pure analyzer producing a deterministic readiness checklist & agentic gap report."""
    ext = extras or CatalogExtras()
    findings: list[OnboardingFinding] = []
    auto_ignored = set(ignore_tables)

    _check_legacy_migration_tables(snapshot, auto_ignored, findings)
    _check_schema_blockers(snapshot, ext, auto_ignored, findings)

    for tname in sorted(snapshot.tables):
        if tname in auto_ignored:
            continue
        tbl = snapshot.tables[tname]
        check_table_naming(tname, findings)
        check_table_primary_key(tname, tbl, findings)
        check_table_columns(tname, tbl, ext, findings)
        check_table_constraints(tname, tbl, findings)

    _check_fk_metas(ext, auto_ignored, findings)
    check_cross_boundary_fks(ext, findings)
    _check_unmanaged_objects(snapshot.schema, ext, auto_ignored, findings)
    _check_ext_tables(ext, findings)

    candidates = detect_type_table_candidates(snapshot, auto_ignored)
    for cand in candidates:
        findings.append(
            make_finding(
                "TYPE_TABLE_CANDIDATE",
                object_kind="table",
                object_name=cand.table,
                table=cand.table,
                message=f"Table {cand.table!r} looks like a lookup table ({cand.reason})",
            )
        )

    findings.sort(
        key=lambda f: (-int(f.severity), f.category, f.table or "", f.object_name, f.code)
    )
    return OnboardingReport(
        schema=snapshot.schema,
        snapshot=snapshot,
        extras=ext,
        findings=tuple(findings),
        type_table_candidates=candidates,
        workflow_steps=_build_workflow_steps(findings, ext),
        ignored_tables=frozenset(auto_ignored),
    )
