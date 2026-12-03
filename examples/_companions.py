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


COMPANIONS: tuple[CompanionEntry, ...] = ()
