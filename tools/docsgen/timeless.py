"""Keep prose timeless: no version pins and no names of the tools pgdorm itself is built with.

Version facts live in one place (the Requirements section of the first-shift guide); records
of their time (ADRs, contributor pages, benchmark environments) are exempt. Fenced code is
skipped because it is executable and checked elsewhere.
"""

import re
from pathlib import Path

from docsgen.paths import DOCS_DIR, REPO_ROOT

_FENCED_RE = re.compile(r"^(```|~~~).*?^\1", re.DOTALL | re.MULTILINE)
_VERSION_RE = re.compile(r"\b(?:PostgreSQL|Postgres|PG) ?1\d\b|\bPython 3\.\d+")
_TOOL_RE = re.compile(r"`(?:ty|mypy|ruff|maturin|pre-commit)\b|\b(?:mypy|maturin)\b")
_EXEMPT_DIRS = frozenset({"adr", "backstage", "benchmarks"})
_EXEMPT_FILES = frozenset({"guide/first-shift.md"})


def is_exempt(src: Path, docs_dir: Path = DOCS_DIR) -> bool:
    try:
        rel = src.relative_to(docs_dir)
    except ValueError:
        return True
    return rel.as_posix() in _EXEMPT_FILES or bool(_EXEMPT_DIRS.intersection(rel.parts))


def timeless_errors(src: Path, text: str, docs_dir: Path = DOCS_DIR) -> list[str]:
    if is_exempt(src, docs_dir):
        return []
    prose = _FENCED_RE.sub("", text)
    errors: list[str] = []
    for n, line in enumerate(prose.splitlines(), start=1):
        for rx, what in ((_VERSION_RE, "version pin"), (_TOOL_RE, "build-tool name")):
            if m := rx.search(line):
                rel = src.relative_to(REPO_ROOT) if src.is_relative_to(REPO_ROOT) else src
                errors.append(
                    f"{rel}: {what} {m.group(0)!r} in prose (line ~{n}); keep docs timeless "
                    "(versions belong in guide/first-shift.md#requirements)"
                )
    return errors
