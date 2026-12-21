"""Unit tests for competitor-free positioning lint (`docsgen.prose_positioning_check`)."""

from pathlib import Path

from docsgen.prose_positioning_check import (
    BANNED_COMPETITOR_RE,
    check_competitor_positioning,
    is_positioning_allowlisted,
)
from docsgen.story import PAGES
from docsgen.story_types import Page


def test_banned_competitor_regex_matches_all_frameworks_and_respects_word_boundaries() -> None:
    frameworks = (
        "SQLAlchemy",
        "SQLModel",
        "Django",
        "Tortoise",
        "Piccolo",
        "Peewee",
        "Prisma",
        "Drizzle",
        "Alembic",
        "EdgeDB",
        "Gel",
        "ActiveRecord",
        "TypeORM",
        "Hibernate",
        "Entity Framework",
        "Kysely",
        "jOOQ",
        "Diesel",
        "Entgo",
    )
    for name in frameworks:
        assert BANNED_COMPETITOR_RE.search(f"Migrating from {name.lower()} today"), name

    safe_prose = (
        "Use a gelatine dessert, angel wings, biodegradable packaging, "
        "and postgresql_version metadata without false positives."
    )
    assert BANNED_COMPETITOR_RE.findall(safe_prose) == []


def test_allowlist_covers_benchmarks_assimilation_and_comparison_guides() -> None:
    assert is_positioning_allowlisted("benchmarks/index.md")
    assert is_positioning_allowlisted("docs/benchmarks/pipeline-tx.md")
    assert is_positioning_allowlisted("assimilation/differences.md")
    assert is_positioning_allowlisted("guide/coming-from-other-orms.md")
    assert is_positioning_allowlisted("guide/porting-existing-apps.md")
    assert is_positioning_allowlisted("story/field_notes_uow_and_identity_map.md")

    assert not is_positioning_allowlisted("index.md")
    assert not is_positioning_allowlisted("guide/why-pgdorm.md")
    assert not is_positioning_allowlisted("migrations/index.md")
    assert not is_positioning_allowlisted("reference/cli.md")
    assert not is_positioning_allowlisted("story/field_notes_legacy_assimilation.md")


def test_check_competitor_positioning_scans_docs_overrides_readme_and_pages(
    tmp_path: Path,
) -> None:
    docs_dir = tmp_path / "docs"
    overrides_dir = tmp_path / "tools" / "docsgen" / "overrides"
    (docs_dir / "guide").mkdir(parents=True)
    (docs_dir / "benchmarks").mkdir(parents=True)
    (docs_dir / "assimilation").mkdir(parents=True)
    (docs_dir / "story").mkdir(parents=True)
    overrides_dir.mkdir(parents=True)

    # Allowlisted markdown files may name competitors freely.
    (docs_dir / "benchmarks" / "summary.md").write_text(
        "SQLAlchemy, Django, Prisma, and Peewee compared.\n", encoding="utf-8"
    )
    (docs_dir / "reference").mkdir(parents=True)
    (docs_dir / "reference" / "cli.md").write_text(
        "Use `--from-alembic` or `--from-django` with `pgdorm adopt`.\n", encoding="utf-8"
    )
    (docs_dir / "assimilation" / "differences.md").write_text(
        "Migrating from Tortoise, Piccolo, and Alembic.\n", encoding="utf-8"
    )
    (docs_dir / "guide" / "coming-from-other-orms.md").write_text(
        "SQLAlchemy and SQLModel translation guide.\n", encoding="utf-8"
    )
    (docs_dir / "guide" / "porting-existing-apps.md").write_text(
        "Porting from Django ORM.\n", encoding="utf-8"
    )
    (docs_dir / "story" / "field_notes_uow_and_identity_map.md").write_text(
        "Compared against Hibernate and ActiveRecord.\n", encoding="utf-8"
    )

    # Non-allowlisted markdown, HTML template, README, and Page metadata must fail.
    (docs_dir / "guide" / "why-pgdorm.md").write_text(
        "Unlike Drizzle or Entity Framework, pgdorm targets PG 18+.\n", encoding="utf-8"
    )
    (overrides_dir / "home.html").write_text(
        "<p>Switch from Gel or TypeORM cleanly.</p>\n", encoding="utf-8"
    )
    readme = tmp_path / "README.md"
    readme.write_text("# pgdorm\n\nInspired by jOOQ and Kysely.\n", encoding="utf-8")

    sample_pages = (
        Page(
            path="guide/coming-from-other-orms.md",
            title="Coming From SQLAlchemy or Django",
            nav="Coming From Another ORM?",
            kind="guide",
            section="Adopt Existing Databases",
            tech_nav="SQLAlchemy, Django & Prisma Map",
        ),
        Page(
            path="guide/why-pgdorm.md",
            title="Why pgdorm?",
            nav="Why pgdorm?",
            kind="guide",
            section="Get Started",
            pitch="Faster than Diesel and Entgo on PostgreSQL.",
        ),
    )

    errors = check_competitor_positioning(
        docs_dir=docs_dir,
        overrides_dir=overrides_dir,
        readme_path=readme,
        pages=sample_pages,
        repo_root=tmp_path,
    )

    assert len(errors) == 4
    assert any(
        "docs/guide/why-pgdorm.md:1:" in e and "Drizzle" in e and "Entity Framework" in e
        for e in errors
    )
    assert any(
        "tools/docsgen/overrides/home.html:1:" in e and "Gel" in e and "TypeORM" in e
        for e in errors
    )
    assert any("README.md:3:" in e and "jOOQ" in e and "Kysely" in e for e in errors)
    assert any(
        "story.PAGES[guide/why-pgdorm.md].pitch:" in e and "Diesel" in e and "Entgo" in e
        for e in errors
    )


def test_repo_pages_metadata_has_no_disallowed_competitor_mentions(tmp_path: Path) -> None:
    empty_docs = tmp_path / "docs"
    empty_overrides = tmp_path / "overrides"
    empty_docs.mkdir()
    empty_overrides.mkdir()
    errors = check_competitor_positioning(
        docs_dir=empty_docs,
        overrides_dir=empty_overrides,
        readme_path=tmp_path / "missing_README.md",
        pages=PAGES,
        repo_root=tmp_path,
    )
    assert errors == []
