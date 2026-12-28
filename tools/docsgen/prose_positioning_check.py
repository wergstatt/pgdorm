"""Enforce competitor-free positioning outside Benchmarks and Assimilation docs."""

import re
from collections.abc import Sequence
from pathlib import Path

from docsgen.paths import DOCS_DIR, REPO_ROOT
from docsgen.regions import expand_build_time_regions
from docsgen.story import PAGES, Page

__all__ = (
    "ALLOWLISTED_PAGE_PATHS",
    "ALLOWLISTED_PREFIXES",
    "BANNED_COMPETITOR_RE",
    "check_competitor_positioning",
    "is_positioning_allowlisted",
)

BANNED_COMPETITOR_RE = re.compile(
    r"\b(?:"
    r"SQLAlchemy|SQLModel|Django|Tortoise|Piccolo|Peewee|Prisma|Drizzle|Alembic|"
    r"EdgeDB|Gel|ActiveRecord|TypeORM|Hibernate|Entity\s+Framework|Kysely|jOOQ|Diesel|Entgo|"
    r"SeaORM|SQLx|Oxyde|Iceaxe"
    r")\b",
    re.IGNORECASE,
)

ALLOWLISTED_PREFIXES: tuple[str, ...] = (
    "benchmarks/",
    "assimilation/",
)

ALLOWLISTED_PAGE_PATHS: frozenset[str] = frozenset(
    {
        "guide/coming-from-other-orms.md",
        "guide/porting-existing-apps.md",
        "story/field_notes_uow_and_identity_map.md",
    }
)

_METADATA_FIELDS: tuple[str, ...] = ("title", "nav", "pitch", "tech_nav", "description")
_OVERRIDES_DIR = REPO_ROOT / "tools" / "docsgen" / "overrides"


def is_positioning_allowlisted(doc_rel: str) -> bool:
    """Return True when a docs-relative path may name competing frameworks."""
    norm = doc_rel.removeprefix("docs/")
    return norm in ALLOWLISTED_PAGE_PATHS or norm.startswith(ALLOWLISTED_PREFIXES)


def _display_path(path: Path, repo_root: Path) -> str:
    return path.relative_to(repo_root).as_posix() if path.is_relative_to(repo_root) else path.name


_CLI_ADOPT_FLAG_RE = re.compile(r"--from-(?:alembic|django)\b", re.IGNORECASE)


def _dedup_matches(text: str) -> list[str]:
    cleaned = _CLI_ADOPT_FLAG_RE.sub("", text)
    seen: dict[str, str] = {}
    for hit in BANNED_COMPETITOR_RE.findall(cleaned):
        seen.setdefault(hit.lower(), hit)
    return list(seen.values())


def _scan_text(label: str, text: str) -> list[str]:
    errors: list[str] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        hits = _dedup_matches(line)
        if hits:
            joined = ", ".join(hits)
            errors.append(
                f"{label}:{lineno}: competing framework mention ({joined}) "
                "outside Benchmarks/Assimilation"
            )
    return errors


def _scan_pages(pages: Sequence[Page]) -> list[str]:
    errors: list[str] = []
    for page in pages:
        if is_positioning_allowlisted(page.path):
            continue
        for field in _METADATA_FIELDS:
            val = getattr(page, field)
            if not val:
                continue
            hits = _dedup_matches(val)
            if hits:
                joined = ", ".join(hits)
                errors.append(
                    f"story.PAGES[{page.path}].{field}: competing framework mention ({joined}) "
                    "outside Benchmarks/Assimilation"
                )
    return errors


def check_competitor_positioning(
    *,
    docs_dir: Path = DOCS_DIR,
    overrides_dir: Path = _OVERRIDES_DIR,
    readme_path: Path | None = None,
    pages: Sequence[Page] = PAGES,
    repo_root: Path = REPO_ROOT,
) -> list[str]:
    """Fail if competing ORM/migration names appear outside Benchmarks and Assimilation."""
    errors: list[str] = []
    if docs_dir.is_dir():
        for md in sorted(docs_dir.rglob("*.md")):
            rel = md.relative_to(docs_dir).as_posix()
            if is_positioning_allowlisted(rel):
                continue
            expanded = expand_build_time_regions(md, md.read_text(encoding="utf-8"))
            errors += _scan_text(_display_path(md, repo_root), expanded)
    if overrides_dir.is_dir():
        for tpl in sorted(overrides_dir.rglob("*.html")):
            errors += _scan_text(_display_path(tpl, repo_root), tpl.read_text(encoding="utf-8"))
    readme = (repo_root / "README.md") if readme_path is None else readme_path
    if readme.is_file():
        errors += _scan_text(_display_path(readme, repo_root), readme.read_text(encoding="utf-8"))
    errors += _scan_pages(pages)
    return errors
