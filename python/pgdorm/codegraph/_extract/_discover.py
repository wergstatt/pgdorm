"""Repository source discovery honoring `.gitignore` rules and language filters."""

import fnmatch
import os
import re
import stat
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from pgdorm.codegraph._extract._types import (
    ExistingFileMeta,
    LanguageKind,
    detect_language,
    sha256_text,
)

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
    literal: bool
    regex: re.Pattern[str] | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class _FastBucket:
    lit_parts: frozenset[str]
    lit_paths: frozenset[str]
    part_rx: re.Pattern[str] | None
    path_rx: re.Pattern[str] | None


@dataclass(frozen=True, kw_only=True, slots=True)
class _IgnoreSet:
    rules: tuple[_IgnoreRule, ...]
    has_negation: bool
    file_bucket: _FastBucket
    dir_bucket: _FastBucket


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
    is_lit = not any(ch in line for ch in "*?[")
    rx = None if is_lit else re.compile(fnmatch.translate(line))
    return _IgnoreRule(
        pattern=line,
        negated=negated,
        dir_only=dir_only,
        anchored=anchored,
        literal=is_lit,
        regex=rx,
    )


def _compile_bucket(rules: Sequence[_IgnoreRule], *, include_dir_only: bool) -> _FastBucket:
    active = [r for r in rules if include_dir_only or not r.dir_only]
    lit_parts = frozenset(
        r.pattern for r in active if r.literal and not (r.anchored or "/" in r.pattern)
    )
    lit_paths = frozenset(
        r.pattern for r in active if r.literal and (r.anchored or "/" in r.pattern)
    )
    part_pats = [
        fnmatch.translate(r.pattern)
        for r in active
        if not r.literal and not (r.anchored or "/" in r.pattern)
    ]
    path_pats = [
        fnmatch.translate(r.pattern)
        for r in active
        if not r.literal and (r.anchored or "/" in r.pattern)
    ]
    return _FastBucket(
        lit_parts=lit_parts,
        lit_paths=lit_paths,
        part_rx=re.compile("|".join(part_pats)) if part_pats else None,
        path_rx=re.compile("|".join(path_pats)) if path_pats else None,
    )


def _parse_gitignore(root: Path) -> _IgnoreSet:
    gi = root / ".gitignore"
    try:
        lines = gi.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        lines = []
    rules = tuple(rule for raw in lines if (rule := _parse_rule_line(raw)) is not None)
    return _IgnoreSet(
        rules=rules,
        has_negation=any(r.negated for r in rules),
        file_bucket=_compile_bucket(rules, include_dir_only=False),
        dir_bucket=_compile_bucket(rules, include_dir_only=True),
    )


def _stat_regular(path: Path) -> os.stat_result | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return st if stat.S_ISREG(st.st_mode) else None


def _rule_matches(rule: _IgnoreRule, rel_posix: str, parts: Sequence[str], *, is_dir: bool) -> bool:
    if rule.dir_only and not is_dir:
        return False
    if rule.anchored or "/" in rule.pattern:
        return (
            rel_posix == rule.pattern
            if rule.literal
            else (rule.regex is not None and rule.regex.match(rel_posix) is not None)
        )
    if rule.literal:
        return rule.pattern in parts
    return rule.regex is not None and any(rule.regex.match(part) is not None for part in parts)


def _matches_fast_bucket(rel_posix: str, parts: Sequence[str], bucket: _FastBucket) -> bool:
    if rel_posix in bucket.lit_paths or any(p in bucket.lit_parts for p in parts):
        return True
    if bucket.path_rx is not None and bucket.path_rx.match(rel_posix) is not None:
        return True
    return bucket.part_rx is not None and any(bucket.part_rx.match(p) is not None for p in parts)


def _is_ignored(rel_posix: str, ignores: _IgnoreSet, *, is_dir: bool) -> bool:
    if not ignores.rules:
        return False
    parts = rel_posix.split("/")
    if not ignores.has_negation:
        return _matches_fast_bucket(
            rel_posix, parts, ignores.dir_bucket if is_dir else ignores.file_bucket
        )
    ignored = False
    for rule in ignores.rules:
        if _rule_matches(rule, rel_posix, parts, is_dir=is_dir):
            ignored = not rule.negated
    return ignored


def _is_supported_source(rel_posix: str) -> bool:
    lang = detect_language(rel_posix)
    if lang is None:
        return False
    if lang == LanguageKind.MARKDOWN:
        slash = rel_posix.find("/")
        return slash > 0 and rel_posix[:slash] in _MD_ALLOWED_ROOTS
    return True


def _handle_scan_entry(
    entry: os.DirEntry[str],
    rel_dir: str,
    ignores: _IgnoreSet,
    subdirs: list[tuple[str, str]],
    found: dict[str, tuple[int, int]],
) -> None:
    name = entry.name
    if name.startswith("."):
        return
    rel = name if not rel_dir else f"{rel_dir}/{name}"
    if entry.is_dir(follow_symlinks=False):
        if name not in _SKIP_DIRS and not _is_ignored(rel, ignores, is_dir=True):
            subdirs.append((entry.path, rel))
        return
    if not _is_supported_source(rel) or _is_ignored(rel, ignores, is_dir=False):
        return
    try:
        st = entry.stat(follow_symlinks=True)
    except OSError:
        return
    if stat.S_ISREG(st.st_mode):
        found[rel] = (st.st_size, st.st_mtime_ns)


def _scan_dir(
    dir_path: str,
    rel_dir: str,
    ignores: _IgnoreSet,
    found: dict[str, tuple[int, int]],
) -> None:
    try:
        entries = list(os.scandir(dir_path))
    except OSError:
        return
    subdirs: list[tuple[str, str]] = []
    for entry in entries:
        _handle_scan_entry(entry, rel_dir, ignores, subdirs, found)
    for sub_path, sub_rel in subdirs:
        _scan_dir(sub_path, sub_rel, ignores, found)


def _walk_directory(
    root: Path,
    start: Path,
    ignores: _IgnoreSet,
    found: dict[str, tuple[int, int]],
) -> None:
    rel_start = start.relative_to(root).as_posix()
    _scan_dir(str(start), "" if rel_start == "." else rel_start, ignores, found)


def _resolve_include_target(root: Path, raw_path: str) -> Path | None:
    candidate = Path(raw_path)
    full = candidate.resolve() if candidate.is_absolute() else (root / candidate).resolve()
    try:
        full.relative_to(root)
    except ValueError:
        return None
    return full if full.exists() else None


def discover_source_stats(
    root: Path,
    *,
    include_paths: Sequence[str] | None = None,
) -> dict[str, tuple[int, int]]:
    resolved_root = Path(root).resolve()
    ignores = _parse_gitignore(resolved_root)
    found: dict[str, tuple[int, int]] = {}
    if include_paths is None:
        _walk_directory(resolved_root, resolved_root, ignores, found)
        return found
    for raw in include_paths:
        target = _resolve_include_target(resolved_root, raw)
        if target is None:
            continue
        if target.is_dir():
            _walk_directory(resolved_root, target, ignores, found)
        elif (st := _stat_regular(target)) is not None:
            rel = target.relative_to(resolved_root).as_posix()
            if _is_supported_source(rel) and not _is_ignored(rel, ignores, is_dir=False):
                found[rel] = (st.st_size, st.st_mtime_ns)
    return found


def discover_source_entries(
    root: Path,
    *,
    include_paths: Sequence[str] | None = None,
) -> list[tuple[str, Path, int, int]]:
    resolved_root = Path(root).resolve()
    stats = discover_source_stats(resolved_root, include_paths=include_paths)
    return [(rel, resolved_root / rel, sz, mt) for rel, (sz, mt) in sorted(stats.items())]


def discover_source_files(
    root: Path,
    *,
    include_paths: Sequence[str] | None = None,
) -> list[Path]:
    return [p for _, p, _, _ in discover_source_entries(root, include_paths=include_paths)]


def scan_changed_files(
    root: Path,
    existing_files: Mapping[str, ExistingFileMeta],
    *,
    paths: Sequence[str] | None = None,
    disk_stats: Mapping[str, tuple[int, int]] | None = None,
) -> tuple[frozenset[str], tuple[tuple[str, Path, int, int, str], ...], int]:
    resolved_root = Path(root).resolve()
    present: set[str] = set()
    changed: list[tuple[str, Path, int, int, str]] = []
    unchanged = 0
    entries = (
        [(rel, resolved_root / rel, sz, mt) for rel, (sz, mt) in sorted(disk_stats.items())]
        if disk_stats is not None
        else discover_source_entries(resolved_root, include_paths=paths)
    )
    for rel, fpath, size_bytes, mtime_ns in entries:
        present.add(rel)
        prev = existing_files.get(rel)
        if prev is not None and prev.size_bytes == size_bytes and prev.mtime_ns == mtime_ns:
            unchanged += 1
            continue
        text = fpath.read_text(encoding="utf-8", errors="replace")
        if prev is not None and prev.content_hash == sha256_text(text):
            unchanged += 1
            continue
        changed.append((rel, fpath, size_bytes, mtime_ns, text))
    return frozenset(present), tuple(changed), unchanged
