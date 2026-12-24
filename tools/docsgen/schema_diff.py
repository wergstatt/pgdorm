"""Render compact git-style schema diffs for `<!-- dorm:schema-diff ... -->` regions."""

import ast
import difflib
import re
import textwrap
from pathlib import Path

from docsgen.examples import find_example_by_slug
from docsgen.paths import SCHEMA_PATH
from docsgen.regions import Region
from docsgen.render import Ctx

__all__ = ("extract_class_source", "render_schema_diff")

_HUNK_RE = re.compile(r"^@@ -(?P<old>\d+)(?:,\d+)? \+(?P<new>\d+)(?:,\d+)? @@")


def _extract_class_from_file(path: Path, dotted: str) -> str:
    source = path.read_text(encoding="utf-8")
    lines = source.splitlines()
    body: list[ast.stmt] = ast.parse(source, filename=str(path)).body
    node: ast.ClassDef | None = None
    for part in dotted.split("."):
        node = next(
            (s for s in body if isinstance(s, ast.ClassDef) and s.name == part),
            None,
        )
        if node is None:
            raise KeyError(f"Class {dotted!r} not found in {path.name}")
        body = node.body
    assert node is not None
    start = node.lineno - 1
    if node.decorator_list:
        start = min(start, *(d.lineno - 1 for d in node.decorator_list))
    end = node.end_lineno or node.lineno
    return textwrap.dedent("\n".join(lines[start:end]))


def extract_class_source(path: Path, dotted: str) -> str:
    """Extract a top-level or nested class (e.g. ``AfterAdd.Dormitory``) and dedent it."""
    if not path.is_dir():
        return _extract_class_from_file(path, dotted)
    for sub in sorted(path.glob("*.py")):
        if sub.name == "__init__.py":
            continue
        try:
            return _extract_class_from_file(sub, dotted)
        except KeyError:
            continue
    raise KeyError(f"Class {dotted!r} not found in {path.name}")


def _normalize_for_diff(src: str) -> list[str]:
    return [line.replace("pgd.Col[", "Col[") for line in src.splitlines()]


def _resolve_target(spec: str) -> tuple[str, str]:
    """Resolve ``schema#Table`` or ``<slug>#Wrapper.Table`` to ``(class_name, source)``."""
    slug, sep, target = spec.partition("#")
    if not sep or not target:
        raise ValueError(f"dorm:schema-diff target must be '<slug>#<Class>', got {spec!r}")
    path = SCHEMA_PATH if slug == "schema" else find_example_by_slug(slug)
    return target.split(".")[-1], extract_class_source(path, target)


def _hunk_prefix(new_start: int, *, first_hunk: bool, header: str) -> list[str]:
    if not first_hunk:
        return ["     ..."]
    prefix: list[str] = []
    if new_start > 1 and header:
        prefix.append(f" {header}")
    if new_start > 2:
        prefix.append("     ...")
    return prefix


def _format_compact_diff(before: list[str], after: list[str], *, context: int = 2) -> str:
    raw = list(difflib.unified_diff(before, after, lineterm="", n=context))
    if not raw:
        raise ValueError("dorm:schema-diff: before and after class definitions are identical")
    header = after[0] if after else ""
    out: list[str] = []
    first_hunk = True
    for line in raw[2:]:
        hunk = _HUNK_RE.match(line)
        if hunk is None:
            out.append(line)
            continue
        out.extend(_hunk_prefix(int(hunk.group("new")), first_hunk=first_hunk, header=header))
        first_hunk = False
    return "\n".join(out)


def render_schema_diff(ctx: Ctx, region: Region) -> str:
    """Render a compact ``diff`` fence comparing two live ``pg.Table`` definitions."""
    _ = ctx
    pos = region.positional
    if len(pos) == 1:
        after_name, after_src = _resolve_target(pos[0])
        before_src = extract_class_source(SCHEMA_PATH, after_name)
    elif len(pos) == 2:
        _, before_src = _resolve_target(pos[0])
        after_name, after_src = _resolve_target(pos[1])
    else:
        raise ValueError(
            f"dorm:schema-diff expects 1 or 2 targets (<slug>#<Class>), got {len(pos)}"
        )
    diff_body = _format_compact_diff(
        _normalize_for_diff(before_src), _normalize_for_diff(after_src)
    )
    title = region.option("title") or f"models.py · {after_name}"
    ticks = "````" if "```" in diff_body else "```"
    return f'{ticks}diff title="{title}"\n{diff_body}\n{ticks}'
