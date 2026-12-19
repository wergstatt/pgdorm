"""Repository source discovery, `.gitignore` rules, and Python package-root detection."""

import fnmatch
import os
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "DEFAULT_SKIP_DIRS",
    "SOURCE_EXTENSIONS",
    "detect_python_roots",
    "discover_source_files",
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


@dataclass(frozen=True, kw_only=True, slots=True)
class _IgnoreRule:
    negated: bool
    dir_only: bool
    anchored: bool
    pattern: str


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


def _parse_gitignore(root: Path) -> list[_IgnoreRule]:
    gitignore = root / ".gitignore"
    if not gitignore.is_file():
        return []
    rules: list[_IgnoreRule] = []
    for raw in gitignore.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        negated = line.startswith("!")
        line = line[1:] if negated else line
        dir_only = line.endswith("/")
        line = line[:-1] if dir_only else line
        anchored = line.startswith("/")
        line = line[1:] if anchored else line
        if line:
            rules.append(
                _IgnoreRule(negated=negated, dir_only=dir_only, anchored=anchored, pattern=line)
            )
    return rules


def _rule_matches(rule: _IgnoreRule, rel_posix: str, is_dir: bool) -> bool:
    if rule.dir_only and not is_dir:
        return False
    if rule.anchored or "/" in rule.pattern:
        return fnmatch.fnmatch(rel_posix, rule.pattern)
    return fnmatch.fnmatch(rel_posix.rsplit("/", maxsplit=1)[-1], rule.pattern)


def _is_ignored(rel_posix: str, is_dir: bool, rules: list[_IgnoreRule]) -> bool:
    ignored = False
    for rule in rules:
        if _rule_matches(rule, rel_posix, is_dir):
            ignored = not rule.negated
    return ignored


def _is_wanted_file(rel_posix: str, suffix: str) -> bool:
    if suffix not in SOURCE_EXTENSIONS:
        return False
    return suffix != ".md" or rel_posix.startswith("docs/") or rel_posix in _EXTRA_DOC_FILES


def _kept_children(
    cur_path: Path, dir_names: list[str], root: Path, rules: list[_IgnoreRule]
) -> list[str]:
    return [
        d
        for d in sorted(dir_names)
        if d not in DEFAULT_SKIP_DIRS
        and not _is_ignored((cur_path / d).relative_to(root).as_posix(), True, rules)
    ]


def _walk_dir(base: Path, root: Path, rules: list[_IgnoreRule], out: list[Path]) -> None:
    for cur_dir, dir_names, file_names in os.walk(base):
        cur_path = Path(cur_dir)
        dir_names[:] = _kept_children(cur_path, dir_names, root, rules)
        for fname in sorted(file_names):
            fpath = cur_path / fname
            rel = fpath.relative_to(root).as_posix()
            if _is_wanted_file(rel, fpath.suffix.lower()) and not _is_ignored(rel, False, rules):
                out.append(fpath)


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
