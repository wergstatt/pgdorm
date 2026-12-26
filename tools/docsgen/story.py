from _compat import frozendict
from docsgen.assimilation_pages import ASSIMILATION_PAGES
from docsgen.benchmark_pages import BENCHMARK_PAGES
from docsgen.cookbook_pages import COOKBOOK_PAGES
from docsgen.field_note_pages import (
    ASSIMILATION_FIELD_NOTE_PAGES,
    BACKSTAGE_PAGES,
    FEATURE_MODEL_PAGES,
    FEATURE_QUERY_PAGES,
)
from docsgen.guide_pages import (
    ASSIMILATION_GUIDE_PAGES,
    GUIDE_PAGES,
    MIGRATION_GUIDE_PAGES,
    TESTING_GUIDE_PAGES,
)
from docsgen.reference_pages import REFERENCE_PAGES
from docsgen.renovation_pages import RENOVATION_ACTS, RENOVATION_PAGES
from docsgen.story_acts import ACTS
from docsgen.story_chapters_early import STORY_EARLY_PAGES
from docsgen.story_chapters_late import STORY_LATE_PAGES
from docsgen.story_types import ROMAN, Act, Kind, Page, Section

__all__ = (
    "ACTS",
    "PAGES",
    "RENOVATION_ACTS",
    "ROMAN",
    "SECTIONS",
    "Act",
    "Kind",
    "Page",
    "Section",
    "acts_for_section",
)

PAGES: tuple[Page, ...] = (
    Page(
        path="index.md",
        title="The Elephant Dormitory",
        nav="Welcome",
        kind="home",
        section="Home",
    ),
    *GUIDE_PAGES,
    *FEATURE_MODEL_PAGES,
    *FEATURE_QUERY_PAGES,
    *MIGRATION_GUIDE_PAGES,
    *RENOVATION_PAGES,
    *TESTING_GUIDE_PAGES,
    *STORY_EARLY_PAGES,
    *STORY_LATE_PAGES,
    *COOKBOOK_PAGES,
    *BENCHMARK_PAGES,
    *ASSIMILATION_PAGES,
    *ASSIMILATION_GUIDE_PAGES,
    *ASSIMILATION_FIELD_NOTE_PAGES,
    *REFERENCE_PAGES,
    *BACKSTAGE_PAGES,
)

SECTIONS: tuple[Section, ...] = (
    "Home",
    "Get Started",
    "Feature Guides",
    "The Story",
    "Cookbook",
    "Benchmarks",
    "Adopt Existing Databases",
    "Reference",
)

_ACTS_BY_SECTION: frozendict[Section, tuple[Act, ...]] = frozendict(
    {"The Story": ACTS, "Feature Guides": RENOVATION_ACTS}
)


def acts_for_section(section: Section) -> tuple[Act, ...]:
    return _ACTS_BY_SECTION.get(section, ACTS)


def page_by_path(path: str) -> Page | None:
    return next((p for p in PAGES if p.path == path), None)


def neighbours(page: Page) -> tuple[Page | None, Page | None]:
    section_pages = [p for p in PAGES if p.section == page.section]
    idx = section_pages.index(page)
    return (
        section_pages[idx - 1] if idx > 0 else None,
        section_pages[idx + 1] if idx + 1 < len(section_pages) else None,
    )


def chapters(act: int | None = None, *, section: Section = "The Story") -> list[Page]:
    return [
        p
        for p in PAGES
        if p.kind == "chapter" and p.section == section and (act is None or p.act == act)
    ]


def chapter_for_example(slug: str) -> Page | None:
    return next((p for p in PAGES if p.example == slug), None)
