"""Pure closed-world FK boundary audit checks."""

from pgdorm.migrate._assimilate._audit_models import CatalogExtras, OnboardingFinding
from pgdorm.migrate._assimilate._rules import AuditSeverity
from pgdorm.migrate.enums import RuleCategory


def check_cross_boundary_fks(ext: CatalogExtras, findings: list[OnboardingFinding]) -> None:
    """Emit zero-waiver BLOCKER findings for outward or inward cross-schema FKs."""
    for fk in ext.cross_boundary_fks:
        if fk.direction == "outward":
            code = "CROSS_SCHEMA_FK_OUTWARD"
            msg = (
                f"Outward FK {fk.constraint_name!r} on {fk.source_schema}.{fk.source_table} "
                f"references unmanaged table {fk.target_schema}.{fk.target_table}."
            )
            sug = (
                f"Add schema {fk.target_schema!r} to MigrationApp.schemas or drop/decouple "
                f"FK {fk.constraint_name!r}; outward cross-boundary FKs have zero waiver."
            )
            tbl = fk.source_table
        else:
            code = "CROSS_SCHEMA_FK_INWARD"
            msg = (
                f"Inward FK {fk.constraint_name!r} on unmanaged table "
                f"{fk.source_schema}.{fk.source_table} references managed table "
                f"{fk.target_schema}.{fk.target_table}."
            )
            sug = (
                f"Add schema {fk.source_schema!r} to MigrationApp.schemas or drop/decouple "
                f"FK {fk.constraint_name!r}; inward cross-boundary FKs have zero waiver."
            )
            tbl = fk.target_table
        findings.append(
            OnboardingFinding(
                code=code,
                severity=AuditSeverity.BLOCKER,
                category=RuleCategory.CONSTRAINTS,
                object_kind="foreign_key",
                object_name=fk.constraint_name,
                table=tbl,
                message=msg,
                suggestion=sug,
                auto_fixable=False,
                doc_anchor="closed-world-schemas",
            )
        )
