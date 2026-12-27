"""Repository source discovery honoring `.gitignore` rules and language filters."""

import fnmatch
import os
import stat
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from pgdorm.codegraph._extract._types import LanguageKind, detect_language

_SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".jj",
        ".venv",
        "venv",
        "node_modules",
        "target",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        "dist",
        "build",
        ".eggs",
        "site",
        ".research",
    }
)
_MD_ALLOWED_ROOTS: frozenset[str] = frozenset({"docs", "examples", "tests"})


@dataclass(frozen=True, kw_only=True, slots=True)
class _IgnoreRule:
    pattern: str
    negated: bool
    dir_only: bool
    anchored: bool


def _parse_rule_line(raw: str) -> _IgnoreRule | None:
    line = raw.strip()
    if not line or line.startswith("#"):
        return None
    negated = line.startswith("!")
    if negated:
        line = line[1:]
    dir_only = line.endswith("/")
    if dir_only:
        line = line.rstrip("/")
    anchored = line.startswith("/")
    if anchored:
        line = line.lstrip("/")
    if not line:
        return None
    return _IgnoreRule(pattern=line, negated=negated, dir_only=dir_only, anchored=anchored)


def _parse_gitignore(root: Path) -> tuple[_IgnoreRule, ...]:
    gi = root / ".gitignore"
    try:
        lines = gi.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ()
    return tuple(rule for raw in lines if (rule := _parse_rule_line(raw)) is not None)


def _stat_regular(path: Path) -> os.stat_result | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return st if stat.S_ISREG(st.st_mode) else None


def _rule_matches(rule: _IgnoreRule, rel_posix: str, *, is_dir: bool) -> bool:
    if rule.dir_only and not is_dir:
        return False
    if rule.anchored or "/" in rule.pattern:
        return fnmatch.fnmatchcase(rel_posix, rule.pattern)
    return any(fnmatch.fnmatchcase(part, rule.pattern) for part in rel_posix.split("/"))


def _is_ignored(rel_posix: str, rules: tuple[_IgnoreRule, ...], *, is_dir: bool) -> bool:
    ignored = False
    for rule in rules:
        if _rule_matches(rule, rel_posix, is_dir=is_dir):
            ignored = not rule.negated
    return ignored


def _is_supported_source(rel_posix: str) -> bool:
    lang = detect_language(rel_posix)
    if lang is None:
        return False
    if lang == LanguageKind.MARKDOWN:
        parts = rel_posix.split("/")
        return len(parts) >= 2 and parts[0] in _MD_ALLOWED_ROOTS
    return True


def _join_rel(rel_dir: str, name: str) -> str:
    return name if rel_dir == "." else f"{rel_dir}/{name}"


def _filter_subdirs(dirnames: list[str], rel_dir: str, rules: tuple[_IgnoreRule, ...]) -> list[str]:
    kept: list[str] = []
    for dname in sorted(dirnames):
        if dname in _SKIP_DIRS or dname.startswith("."):
            continue
        if not _is_ignored(_join_rel(rel_dir, dname), rules, is_dir=True):
            kept.append(dname)
    return kept


def _collect_dir_files(
    cur: Path,
    filenames: list[str],
    rel_dir: str,
    rules: tuple[_IgnoreRule, ...],
    found: dict[Path, tuple[str, int, int]],
) -> None:
    for fname in sorted(filenames):
        if fname.startswith("."):
            continue
        f_rel = _join_rel(rel_dir, fname)
        if not _is_supported_source(f_rel) or _is_ignored(f_rel, rules, is_dir=False):
            continue
        fpath = cur / fname
        if (st := _stat_regular(fpath)) is not None:
            found[fpath] = (f_rel, st.st_size, st.st_mtime_ns)


def _walk_directory(
    root: Path,
    start: Path,
    rules: tuple[_IgnoreRule, ...],
    found: dict[Path, tuple[str, int, int]],
) -> None:
    for dirpath, dirnames, filenames in os.walk(start):
        cur = Path(dirpath)
        rel_dir = cur.relative_to(root).as_posix()
        dirnames[:] = _filter_subdirs(dirnames, rel_dir, rules)
        _collect_dir_files(cur, filenames, rel_dir, rules, found)


def _resolve_include_target(root: Path, raw_path: str) -> Path | None:
    candidate = Path(raw_path)
    full = candidate.resolve() if candidate.is_absolute() else (root / candidate).resolve()
    try:
        full.relative_to(root)
    except ValueError:
        return None
    return full if full.exists() else None


def _sorted_entries(found: dict[Path, tuple[str, int, int]]) -> list[tuple[str, Path, int, int]]:
    return [(found[p][0], p, found[p][1], found[p][2]) for p in sorted(found)]


def discover_source_entries(
    root: Path,
    *,
    include_paths: Sequence[str] | None = None,
) -> list[tuple[str, Path, int, int]]:
    resolved_root = Path(root).resolve()
    rules = _parse_gitignore(resolved_root)
    found: dict[Path, tuple[str, int, int]] = {}
    if include_paths is None:
        _walk_directory(resolved_root, resolved_root, rules, found)
        return _sorted_entries(found)
    for raw in include_paths:
        target = _resolve_include_target(resolved_root, raw)
        if target is None:
            continue
        if target.is_dir():
            _walk_directory(resolved_root, target, rules, found)
        elif (st := _stat_regular(target)) is not None:
            rel = target.relative_to(resolved_root).as_posix()
            if _is_supported_source(rel) and not _is_ignored(rel, rules, is_dir=False):
                found[target] = (rel, st.st_size, st.st_mtime_ns)
    return _sorted_entries(found)


def discover_source_files(
    root: Path,
    *,
    include_paths: Sequence[str] | None = None,
) -> list[Path]:
    return [p for _, p, _, _ in discover_source_entries(root, include_paths=include_paths)]


def discover_source_stats(
    root: Path,
    *,
    include_paths: Sequence[str] | None = None,
) -> dict[str, tuple[int, int]]:
    return {
        rel: (size, mtime_ns)
        for rel, _, size, mtime_ns in discover_source_entries(root, include_paths=include_paths)
    }
