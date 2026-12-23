"""Repository source discovery, `.gitignore` rules, and Python package-root detection."""

import fnmatch
import os
import re
import tomllib
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "DEFAULT_SKIP_DIRS",
    "SOURCE_EXTENSIONS",
    "detect_python_roots",
    "discover_source_files",
    "discover_source_stats",
    "module_name_for_path",
]

DEFAULT_SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".codegraph",
        ".git",
        ".jj",
        ".research",
        ".venv",
        "__pycache__",
        "dist",
        "node_modules",
        "site",
        "target",
    }
)
SOURCE_EXTENSIONS: frozenset[str] = frozenset({".md", ".py", ".pyi", ".rs"})
_EXTRA_DOC_FILES: frozenset[str] = frozenset({"examples/README.md", "tests/README.md"})
_GLOB_CHARS = "*?["


@dataclass(frozen=True, kw_only=True, slots=True)
class _IgnoreRule:
    negated: bool
    dir_only: bool
    match_full: bool
    exact: str | None
    regex: re.Pattern[str] | None


def _add_str_paths(target: list[str], value: object) -> None:
    if isinstance(value, str) and value:
        target.append(value.strip("/"))
    elif isinstance(value, list):
        target.extend(item.strip("/") for item in value if isinstance(item, str) and item)


def _get_table(data: dict[str, object], *keys: str) -> dict[str, object]:
    cur: object = data
    for key in keys:
        if not isinstance(cur, dict):
            return {}
        cur = cur.get(key)
    return cur if isinstance(cur, dict) else {}


def detect_python_roots(root: Path) -> tuple[str, ...]:
    roots: list[str] = []
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        try:
            data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        except OSError, tomllib.TOMLDecodeError:
            data = {}
        _add_str_paths(roots, _get_table(data, "tool", "maturin").get("python-source"))
        _add_str_paths(roots, _get_table(data, "tool", "pyright").get("extraPaths"))
        _add_str_paths(roots, _get_table(data, "tool", "pytest", "ini_options").get("pythonpath"))
        _add_str_paths(
            roots, _get_table(data, "tool", "setuptools", "packages", "find").get("where")
        )
    if (root / "tools").is_dir():
        roots.append("tools")
    return tuple(dict.fromkeys(r for r in roots if r))


def module_name_for_path(file_path: str, roots: tuple[str, ...] = ()) -> str:
    rel = file_path.replace("\\", "/").lstrip("/")
    for root in sorted(roots, key=len, reverse=True):
        if rel.startswith(f"{root}/"):
            rel = rel[len(root) + 1 :]
            break
    for suffix in (".pyi", ".py"):
        if rel.endswith(suffix):
            rel = rel[: -len(suffix)]
            break
    parts = [p for p in rel.split("/") if p]
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _compile_ignore_rule(raw: str) -> _IgnoreRule | None:
    line = raw.strip()
    if not line or line.startswith("#"):
        return None
    negated = line.startswith("!")
    line = line[1:] if negated else line
    dir_only = line.endswith("/")
    line = line[:-1] if dir_only else line
    anchored = line.startswith("/")
    line = line[1:] if anchored else line
    if not line:
        return None
    match_full = anchored or ("/" in line)
    has_glob = any(ch in line for ch in _GLOB_CHARS)
    return _IgnoreRule(
        negated=negated,
        dir_only=dir_only,
        match_full=match_full,
        exact=None if has_glob else line,
        regex=re.compile(fnmatch.translate(line)) if has_glob else None,
    )


def _parse_gitignore(root: Path) -> list[_IgnoreRule]:
    gitignore = root / ".gitignore"
    if not gitignore.is_file():
        return []
    text = gitignore.read_text(encoding="utf-8", errors="replace")
    return [rule for raw in text.splitlines() if (rule := _compile_ignore_rule(raw)) is not None]


def _rule_matches(rule: _IgnoreRule, rel_posix: str, name: str, is_dir: bool) -> bool:
    if rule.dir_only and not is_dir:
        return False
    target = rel_posix if rule.match_full else name
    if rule.exact is not None:
        return target == rule.exact
    assert rule.regex is not None
    return rule.regex.match(target) is not None


def _is_ignored(rel_posix: str, name: str, is_dir: bool, rules: list[_IgnoreRule]) -> bool:
    ignored = False
    for rule in rules:
        if _rule_matches(rule, rel_posix, name, is_dir):
            ignored = not rule.negated
    return ignored


def _file_suffix_lower(name: str) -> str:
    dot = name.rfind(".")
    if dot <= 0:
        return ""
    return name[dot:].lower()


def _is_wanted_file(rel_posix: str, suffix: str) -> bool:
    return suffix != ".md" or rel_posix.startswith("docs/") or rel_posix in _EXTRA_DOC_FILES


def _is_kept_subdir(name: str, rel_posix: str, rules: list[_IgnoreRule]) -> bool:
    return name not in DEFAULT_SKIP_DIRS and not _is_ignored(rel_posix, name, True, rules)


def _kept_file_rel(entry: os.DirEntry[str], prefix: str, rules: list[_IgnoreRule]) -> str | None:
    name = entry.name
    suffix = _file_suffix_lower(name)
    if suffix not in SOURCE_EXTENSIONS:
        return None
    rel = f"{prefix}/{name}" if prefix else name
    if not _is_wanted_file(rel, suffix) or _is_ignored(rel, name, False, rules):
        return None
    return rel


def _scan_directory(
    cur_dir: str, prefix: str, rules: list[_IgnoreRule]
) -> tuple[list[tuple[str, str]], list[tuple[str, os.DirEntry[str]]]]:
    sub_dirs: list[tuple[str, str]] = []
    files: list[tuple[str, os.DirEntry[str]]] = []
    with os.scandir(cur_dir) as it:
        entries = sorted(it, key=lambda e: e.name)
    for entry in entries:
        if entry.is_dir(follow_symlinks=False):
            name = entry.name
            rel = f"{prefix}/{name}" if prefix else name
            if _is_kept_subdir(name, rel, rules):
                sub_dirs.append((entry.path, rel))
        elif entry.is_file() and (rel := _kept_file_rel(entry, prefix, rules)) is not None:
            files.append((rel, entry))
    return sub_dirs, files


def _iter_source_entries(
    base_dir: str, rel_prefix: str, rules: list[_IgnoreRule]
) -> Iterator[tuple[str, os.DirEntry[str]]]:
    stack: list[tuple[str, str]] = [(base_dir, rel_prefix)]
    while stack:
        cur_dir, prefix = stack.pop()
        sub_dirs, files = _scan_directory(cur_dir, prefix, rules)
        yield from files
        stack.extend(reversed(sub_dirs))


def _walk_dir(base: Path, root: Path, rules: list[_IgnoreRule], out: list[Path]) -> None:
    rel_base = base.relative_to(root).as_posix()
    prefix = "" if rel_base == "." else rel_base
    out.extend(Path(entry.path) for _, entry in _iter_source_entries(str(base), prefix, rules))


def discover_source_stats(root: Path) -> dict[str, tuple[int, int]]:
    """Return `{rel_posix: (size_bytes, mtime_ns)}` for all indexed source files under `root`."""
    resolved_root = root.resolve()
    rules = _parse_gitignore(resolved_root)
    out: dict[str, tuple[int, int]] = {}
    for rel, entry in _iter_source_entries(str(resolved_root), "", rules):
        st = entry.stat()
        out[rel] = (st.st_size, st.st_mtime_ns)
    return out


def discover_source_files(
    root: Path, *, include_paths: Sequence[str] | None = None
) -> tuple[Path, ...]:
    resolved_root = root.resolve()
    rules = _parse_gitignore(resolved_root)
    found: list[Path] = []
    if include_paths is None:
        _walk_dir(resolved_root, resolved_root, rules, found)
        return tuple(sorted(dict.fromkeys(found)))
    for raw in include_paths:
        candidate = Path(raw)
        target = (
            candidate.resolve()
            if candidate.is_absolute()
            else (resolved_root / candidate).resolve()
        )
        if not target.is_relative_to(resolved_root):
            continue
        if target.is_file():
            found.append(target)
        elif target.is_dir():
            _walk_dir(target, resolved_root, rules, found)
    return tuple(sorted(dict.fromkeys(found)))
