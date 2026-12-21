"""Registry entries for the Adopting Existing Databases section (`docs/assimilation/**`)."""

from docsgen.story_types import Page

ASSIMILATION_PAGES: tuple[Page, ...] = (
    Page(
        path="assimilation/index.md",
        title="Adopting Existing Databases",
        nav="Adopting Existing Databases",
        kind="ref",
        section="Adopt Existing Databases",
    ),
    Page(
        path="guide/porting-existing-apps.md",
        title="Porting Existing Apps",
        nav="Porting Existing Apps",
        kind="guide",
        section="Adopt Existing Databases",
        tech_nav="Async-Only Bridging, StrEnum, Slotted Models & Cutover",
    ),
)
