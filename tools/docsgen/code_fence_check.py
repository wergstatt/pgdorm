"""Anti-drift gate forbidding unlinked Python code fences in documentation."""

import re
from pathlib import Path

from docsgen.paths import REPO_ROOT
from docsgen.regions import REGION_KINDS, find_regions, strip_regions

_QUOTE_PREFIX_RE = re.compile(r"^(?:[ \t]*>[ \t]*)+")
_FENCE_OPEN_RE = re.compile(r"^(?P<ticks>`{3,}|~{3,})(?P<info>.*)$")
_PYTHON_INFO_RE = re.compile(r"^\s*(?:python|py)(?:\b|$)", re.IGNORECASE)
_PGDORM_IN_FOREIGN_RE = re.compile(r"pgdorm|\bpgd?\.")


def _rel(p: Path) -> str:
    return p.relative_to(REPO_ROOT).as_posix() if p.is_relative_to(REPO_ROOT) else p.name


def _scan_unlinked_fences(rel: str, text: str) -> list[str]:
    errors: list[str] = []
    open_char: str | None = None
    open_len = 0
    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        stripped = _QUOTE_PREFIX_RE.sub("", raw_line).lstrip(" \t")
        if open_char is not None:
            if (
                stripped.startswith(open_char * open_len)
                and stripped.strip(open_char).strip() == ""
            ):
                open_char = None
                open_len = 0
            continue
        match = _FENCE_OPEN_RE.match(stripped)
        if match is None:
            continue
        ticks = match.group("ticks")
        info = match.group("info")
        open_char = ticks[0]
        open_len = len(ticks)
        if _PYTHON_INFO_RE.match(info):
            errors.append(
                f"{rel}:{lineno}: unlinked Python code fence outside a dorm:* region "
                "(use <!-- dorm:code -->, <!-- dorm:test-code -->, <!-- dorm:sig -->, "
                'or <!-- dorm:foreign reason="..." -->)'
            )
    return errors


def _check_foreign_regions(rel: str, text: str) -> list[str]:
    errors: list[str] = []
    for region in find_regions(text):
        if region.kind != "foreign":
            continue
        reason = region.option("reason")
        if not reason or not reason.strip():
            errors.append(f'{rel}: dorm:foreign region requires a non-empty reason="..."')
        if _PGDORM_IN_FOREIGN_RE.search(region.body):
            errors.append(
                f"{rel}: dorm:foreign region must not reference pgdorm or pgd.* "
                "(move pgdorm snippets into an executed test or example and use dorm:test-code)"
            )
    return errors


def check_no_unlinked_python(src: Path, text: str) -> list[str]:
    """Fail on any Python fence outside a dorm:* region or any invalid dorm:foreign region."""
    rel = _rel(src)
    outside = strip_regions(text, REGION_KINDS)
    return _scan_unlinked_fences(rel, outside) + _check_foreign_regions(rel, text)
