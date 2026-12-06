from dataclasses import dataclass
from enum import IntEnum

from pgdorm.migrate.enums import RuleCategory, SupportStatus


class AuditSeverity(IntEnum):
    INFO = 1
    UNMANAGED = 2
    MIGRATION_REQUIRED = 3
    BLOCKER = 4

    @property
    def label(self) -> str:
        return self.name.lower()


@dataclass(frozen=True, kw_only=True, slots=True)
class OnboardingRule:
    """Single-source-of-truth compatibility rule shared by `audit_schema()` and docsgen."""

    code: str
    category: RuleCategory
    severity: AuditSeverity
    support_status: SupportStatus
    title: str
    summary: str
    action: str
    auto_fixable: bool
    doc_anchor: str
