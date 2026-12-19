"""Source-preserving AST rebase of unapplied local migration files."""

import ast
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from pgdorm.migrate._catalog import MigrationError
from pgdorm.migrate._plan._manifest import DiscoveredMigration, discover_migration_files
from pgdorm.migrate._plan._version import (
    next_migration_version_after,
    parse_migration_version,
    validate_migration_versions,
)

__all__ = [
    "RebaseResult",
    "RebasedMigration",
    "rebase_migration_files",
]


@dataclass(frozen=True, kw_only=True, slots=True)
class RebasedMigration:
    """One local migration file rewritten to a new monotonic UTC version."""

    old_version: str
    new_version: str
    title: str
    old_path: Path
    new_path: Path
    cleared_snapshot_hashes: bool


@dataclass(frozen=True, kw_only=True, slots=True)
class RebaseResult:
    """Summary returned by `rebase_migration_files()`."""

    after_version: str
    rebased: tuple[RebasedMigration, ...]
    warnings: tuple[str, ...]


def _line_index(src: str) -> tuple[list[int], list[str]]:
    lines = src.splitlines(keepends=True)
    starts: list[int] = []
    pos = 0
    for line in lines:
        starts.append(pos)
        pos += len(line)
    return starts, lines


def _pos_to_offset(line_starts: list[int], lines: list[str], lineno: int, col_offset: int) -> int:
    line = lines[lineno - 1]
    char_col = len(line.encode("utf-8")[:col_offset].decode("utf-8"))
    return line_starts[lineno - 1] + char_col


def _node_span(line_starts: list[int], lines: list[str], node: ast.AST) -> tuple[int, int]:
    lineno = getattr(node, "lineno", None)
    col = getattr(node, "col_offset", None)
    end_lineno = getattr(node, "end_lineno", None)
    end_col = getattr(node, "end_col_offset", None)
    assert isinstance(lineno, int) and isinstance(col, int)
    assert isinstance(end_lineno, int) and isinstance(end_col, int)
    return (
        _pos_to_offset(line_starts, lines, lineno, col),
        _pos_to_offset(line_starts, lines, end_lineno, end_col),
    )


def _match_assign_target(stmt: ast.stmt, var_name: str) -> tuple[ast.Name, ast.Call] | None:
    if isinstance(stmt, ast.Assign) and isinstance(stmt.value, ast.Call):
        for target in stmt.targets:
            if isinstance(target, ast.Name) and target.id == var_name:
                return target, stmt.value
    if (
        isinstance(stmt, ast.AnnAssign)
        and isinstance(stmt.target, ast.Name)
        and stmt.target.id == var_name
        and isinstance(stmt.value, ast.Call)
    ):
        return stmt.target, stmt.value
    return None


def _find_migration_assign(
    tree: ast.Module, var_name: str, path: Path
) -> tuple[ast.Name, ast.Call]:
    for stmt in tree.body:
        if (matched := _match_assign_target(stmt, var_name)) is not None:
            return matched
    raise MigrationError(
        f"Cannot rebase {path}: could not locate top-level Migration assignment {var_name!r}."
    )


def _hash_kw_edit(
    line_starts: list[int], lines: list[str], kw: ast.keyword
) -> tuple[int, int, str] | None:
    if isinstance(kw.value, ast.Constant) and kw.value.value is None:
        return None
    start, end = _node_span(line_starts, lines, kw)
    val_start, val_end = _node_span(line_starts, lines, kw.value)
    lineno = getattr(kw, "lineno", None)
    end_lineno = getattr(kw, "end_lineno", None)
    if isinstance(lineno, int) and lineno == end_lineno:
        line_start = line_starts[lineno - 1]
        line = lines[lineno - 1]
        prefix = line[: start - line_start]
        suffix = line[end - line_start :]
        if not prefix.strip() and suffix.strip() in ("", ","):
            return (line_start, line_start + len(line), "")
    return (val_start, val_end, "None")


def _rewrite_migration_source(
    src: str, *, item: DiscoveredMigration, new_version: str
) -> tuple[str, bool]:
    tree = ast.parse(src, filename=str(item.path))
    line_starts, lines = _line_index(src)
    target_node, call_node = _find_migration_assign(tree, item.var_name, item.path)
    edits: list[tuple[int, int, str]] = []

    version_kw = next((kw for kw in call_node.keywords if kw.arg == "version"), None)
    if version_kw is None:
        raise MigrationError(
            f"Cannot rebase {item.path}: Migration call {item.var_name!r} "
            "has no `version=` keyword."
        )
    v_start, v_end = _node_span(line_starts, lines, version_kw.value)
    edits.append((v_start, v_end, repr(new_version)))

    old_ver_upper = item.migration.version.upper()
    if item.var_name.startswith("M_") and old_ver_upper in item.var_name:
        new_ident = item.var_name.replace(old_ver_upper, new_version.upper(), 1)
        t_start, t_end = _node_span(line_starts, lines, target_node)
        edits.append((t_start, t_end, new_ident))

    cleared_hashes = False
    for kw in call_node.keywords:
        if (
            kw.arg in ("before_snapshot_hash", "after_snapshot_hash")
            and (edit := _hash_kw_edit(line_starts, lines, kw)) is not None
        ):
            edits.append(edit)
            cleared_hashes = True

    updated = src
    for start, end, repl in sorted(edits, key=lambda e: e[0], reverse=True):
        updated = updated[:start] + repl + updated[end:]
    return updated, cleared_hashes


def _select_rebase_targets(
    discovered: Sequence[DiscoveredMigration],
    *,
    after_version: str,
    applied_versions: frozenset[str],
    targets: Sequence[str] | None,
) -> list[DiscoveredMigration]:
    if targets is None:
        return [
            item
            for item in discovered
            if item.migration.version not in applied_versions
            and item.migration.version <= after_version
        ]
    by_ver = {item.migration.version: item for item in discovered}
    selected: list[DiscoveredMigration] = []
    for ver in targets:
        if ver in applied_versions:
            raise MigrationError(f"Cannot rebase already-applied migration {ver!r}.")
        if (found := by_ver.get(ver)) is None:
            raise MigrationError(f"Migration version {ver!r} not found.")
        selected.append(found)
    selected.sort(key=lambda item: (item.migration.version, item.path.name))
    return selected


def rebase_migration_files(
    directory: Path,
    *,
    after_version: str,
    applied_versions: frozenset[str] = frozenset(),
    targets: Sequence[str] | None = None,
) -> RebaseResult:
    """Rewrite unapplied local migration files in place onto fresh versions past `after_version`."""
    try:
        parse_migration_version(after_version)
    except ValueError as exc:
        raise MigrationError(str(exc)) from exc

    discovered = discover_migration_files(directory)
    validate_migration_versions([item.migration.version for item in discovered])
    selected = _select_rebase_targets(
        discovered,
        after_version=after_version,
        applied_versions=applied_versions,
        targets=targets,
    )
    if not selected:
        return RebaseResult(after_version=after_version, rebased=(), warnings=())

    existing_versions = {item.migration.version for item in discovered}
    cursor = after_version
    rebased: list[RebasedMigration] = []
    warnings: list[str] = []

    for item in selected:
        old_ver = item.migration.version
        new_ver = next_migration_version_after(cursor)
        while (
            new_ver in existing_versions
        ):  # pragma: no cover - collision only on synthetic future files
            new_ver = next_migration_version_after(new_ver)
        existing_versions.add(new_ver)
        cursor = new_ver

        src = item.path.read_text(encoding="utf-8")
        new_src, cleared = _rewrite_migration_source(src, item=item, new_version=new_ver)
        new_name = (
            item.path.name.replace(old_ver, new_ver, 1)
            if old_ver in item.path.name
            else item.path.name
        )
        new_path = item.path.with_name(new_name)
        new_path.write_text(new_src, encoding="utf-8")
        if new_path != item.path:
            item.path.unlink()
        if cleared:
            warnings.append(
                f"Cleared stale snapshot hash(es) on rebased migration "
                f"{old_ver} -> {new_ver} ({item.migration.title})."
            )
        rebased.append(
            RebasedMigration(
                old_version=old_ver,
                new_version=new_ver,
                title=item.migration.title,
                old_path=item.path,
                new_path=new_path,
                cleared_snapshot_hashes=cleared,
            )
        )
    return RebaseResult(
        after_version=after_version,
        rebased=tuple(rebased),
        warnings=tuple(warnings),
    )
