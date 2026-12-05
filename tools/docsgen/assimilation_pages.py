"""Registry entries for the Assimilation section (`docs/assimilation/**`)."""

from docsgen.story_types import Page

ASSIMILATION_PAGES: tuple[Page, ...] = (
    Page(
        path="assimilation/index.md",
        title="Assimilation — Migrating Existing PostgreSQL Databases",
        nav="Assimilation",
        kind="ref",
        section="Assimilation",
    ),
    Page(
        path="assimilation/differences.md",
        title="Framework Differences — Differential Translation Guide",
        nav="Framework Differences",
        kind="ref",
        section="Assimilation",
    ),
    Page(
        path="assimilation/field-patterns.md",
        title="Field-Tested Assimilation Patterns",
        nav="Field-Tested Patterns",
        kind="ref",
        section="Assimilation",
    ),
    Page(
        path="guide/porting-existing-apps.md",
        title="Porting Existing Apps",
        nav="Porting Existing Apps",
        kind="guide",
        section="Assimilation",
        tech_nav="Async-Only Bridging, StrEnum, Slotted Models & Cutover",
    ),
    Page(
        path="assimilation/deal-breakers.md",
        title="Deal Breakers & Support Matrix",
        nav="Deal Breakers & Matrix",
        kind="ref",
        section="Assimilation",
    ),
)
