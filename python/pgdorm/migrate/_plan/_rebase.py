"""Offline migration file `rebase_migration_files` and `squash_migration_files` operations."""

import ast
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from pgdorm.migrate._catalog import HistoryDivergenceError, MigrationError, SchemaSnapshot
from pgdorm.migrate._plan._compile import compile_plan
from pgdorm.migrate._plan._diff import diff_snapshots
from pgdorm.migrate._plan._op_base import PlanOp
from pgdorm.migrate._plan._render import render_python_migration
from pgdorm.migrate._plan._versioning import (
    DiscoveredMigrationFile,
    discover_migration_files,
    format_migration_slug,
    next_migration_version_after,
    parse_migration_version,
)

_LIFECYCLE_OP_KINDS: frozenset[str] = frozenset(
    {
        "create_partitions",
        "create_append_only_trigger",
        "drop_append_only_trigger",
        "create_collation",
        "drop_collation",
        "analyze_table",
        "reindex_index",
        "repack_table",
    }
)


@dataclass(frozen=True, kw_only=True, slots=True)
class RebasedMigration:
    """Record of a single migration rebased onto a newer monotonic UTC version."""

    old_version: str
    new_version: str
    old_path: Path
    new_path: Path
    var_name: str
    cleared_snapshot_hashes: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class RebaseResult:
    """Result of `rebase_migration_files`."""

    rebased: tuple[RebasedMigration, ...] = ()
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class SquashModelContext:
    """Optional desired schema context for model-diff squashing at the chain tip."""

    desired_snapshot: SchemaSnapshot
    schema: str = "public"


@dataclass(frozen=True, kw_only=True, slots=True)
class SquashResult:
    """Result of `squash_migration_files`."""

    squashed_version: str
    output_path: Path
    squashed_versions: tuple[str, ...] = ()
    removed_paths: tuple[Path, ...] = ()
    used_model_diff: bool = False

    @property
    def squashed_path(self) -> Path:
        return self.output_path

    @property
    def removed_versions(self) -> tuple[str, ...]:
        return self.squashed_versions


def _find_top_level_assigns(src: str) -> dict[str, tuple[ast.Assign | ast.AnnAssign, ast.expr]]:
    tree = ast.parse(src)
    out: dict[str, tuple[ast.Assign | ast.AnnAssign, ast.expr]] = {}
    for stmt in tree.body:
        if (
            isinstance(stmt, ast.Assign)
            and len(stmt.targets) == 1
            and isinstance(stmt.targets[0], ast.Name)
        ):
            out[stmt.targets[0].id] = (stmt, stmt.value)
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.value:
            out[stmt.target.id] = (stmt, stmt.value)
    return out


def _offset(lines: list[str], lineno: int, col: int) -> int:
    return sum(len(ln) for ln in lines[: lineno - 1]) + col


def _node_span(lines: list[str], node: ast.expr) -> tuple[int, int]:
    start = _offset(lines, node.lineno, node.col_offset)
    end = _offset(lines, node.end_lineno or node.lineno, node.end_col_offset or node.col_offset)
    return start, end


def _collect_call_edits(
    lines: list[str],
    var_name: str,
    stmt: ast.Assign | ast.AnnAssign,
    val: ast.expr,
    old_ver: str,
    new_ver: str,
) -> tuple[list[tuple[int, int, str]], bool]:
    if not isinstance(val, ast.Call):
        raise MigrationError(
            f"Migration '{var_name}' has no `version=` keyword in a top-level Migration(...) call"
        )
    edits: list[tuple[int, int, str]] = []
    found_ver_kw = False
    cleared = False
    if old_ver.upper() in var_name:
        tgt = stmt.targets[0] if isinstance(stmt, ast.Assign) else stmt.target
        s, e = _node_span(lines, tgt)
        edits.append((s, e, var_name.replace(old_ver.upper(), new_ver.upper())))
    for kw in val.keywords:
        if kw.arg == "version":
            found_ver_kw = True
            s, e = _node_span(lines, kw.value)
            edits.append((s, e, repr(new_ver)))
        elif kw.arg in ("before_snapshot_hash", "after_snapshot_hash") and not (
            isinstance(kw.value, ast.Constant) and kw.value.value is None
        ):
            s, e = _node_span(lines, kw.value)
            edits.append((s, e, "None"))
            cleared = True
    if not found_ver_kw:
        raise MigrationError(
            f"Migration '{var_name}' has no `version=` keyword in its Migration(...) call"
        )
    return edits, cleared


def _rewrite_file_for_rebase(
    src: str,
    updates: dict[str, tuple[str, str]],
) -> tuple[str, dict[str, bool]]:
    lines = src.splitlines(keepends=True)
    assigns = _find_top_level_assigns(src)
    edits: list[tuple[int, int, str]] = []
    cleared_map: dict[str, bool] = {}

    for var_name, (old_ver, new_ver) in updates.items():
        if var_name not in assigns:
            raise MigrationError(
                f"Rebase could not locate top-level assignment for migration '{var_name}'"
            )
        stmt, val = assigns[var_name]
        call_edits, cleared = _collect_call_edits(lines, var_name, stmt, val, old_ver, new_ver)
        edits.extend(call_edits)
        cleared_map[var_name] = cleared

    edits.sort(key=lambda item: item[0], reverse=True)
    out = src
    for s, e, repl in edits:
        out = out[:s] + repl + out[e:]
    return out, cleared_map


def _check_duplicate_versions(discovered: tuple[DiscoveredMigrationFile, ...]) -> None:
    seen: set[str] = set()
    for item in discovered:
        if item.migration.version in seen:
            raise HistoryDivergenceError(f"Duplicate migration version: {item.migration.version}")
        seen.add(item.migration.version)


def _select_rebase_targets(
    discovered: tuple[DiscoveredMigrationFile, ...],
    *,
    after_version: str,
    applied_versions: frozenset[str],
    targets: Sequence[str] | None,
) -> list[DiscoveredMigrationFile]:
    by_ver = {item.migration.version: item for item in discovered}
    if targets is not None:
        selected: list[DiscoveredMigrationFile] = []
        for ver in targets:
            if ver in applied_versions:
                raise MigrationError(f"Cannot rebase already-applied migration '{ver}'")
            if ver not in by_ver:
                raise MigrationError(f"Migration '{ver}' not found in directory")
            selected.append(by_ver[ver])
        return selected
    return [
        item
        for item in discovered
        if item.migration.version not in applied_versions
        and item.migration.version <= after_version
    ]


def rebase_migration_files(
    directory: Path,
    *,
    after_version: str,
    applied_versions: frozenset[str] = frozenset(),
    targets: Sequence[str] | None = None,
) -> RebaseResult:
    """Re-version unapplied migration files after `after_version`, preserving comments & code."""
    try:
        parse_migration_version(after_version)
    except ValueError as exc:
        raise MigrationError(str(exc)) from exc

    discovered = discover_migration_files(directory)
    _check_duplicate_versions(discovered)
    selected = _select_rebase_targets(
        discovered,
        after_version=after_version,
        applied_versions=applied_versions,
        targets=targets,
    )
    if not selected:
        return RebaseResult()

    cursor = max(
        [after_version, *(item.migration.version for item in discovered if item not in selected)]
    )
    new_versions: dict[tuple[Path, str], str] = {}
    for item in selected:
        cursor = next_migration_version_after(cursor)
        new_versions[(item.path, item.var_name)] = cursor

    by_path: dict[Path, list[DiscoveredMigrationFile]] = {}
    for item in selected:
        by_path.setdefault(item.path, []).append(item)

    rebased: list[RebasedMigration] = []
    warnings: list[str] = []
    for path, items in by_path.items():
        updates = {
            item.var_name: (item.migration.version, new_versions[(path, item.var_name)])
            for item in items
        }
        src = path.read_text(encoding="utf-8")
        rewritten, cleared_map = _rewrite_file_for_rebase(src, updates)
        new_path = path
        if len(items) == 1 and path.name.startswith(items[0].migration.version):
            new_ver = new_versions[(path, items[0].var_name)]
            slug = format_migration_slug(new_ver, items[0].migration.title)
            new_path = path.with_name(f"{slug}.py")
        new_path.write_text(rewritten, encoding="utf-8")
        if new_path != path:
            path.unlink()
        for item in items:
            cleared = cleared_map.get(item.var_name, False)
            new_ver = new_versions[(path, item.var_name)]
            if cleared:
                warnings.append(
                    f"Cleared stale snapshot hash(es) on rebased migration "
                    f"'{item.migration.version}' -> '{new_ver}'"
                )
            rebased.append(
                RebasedMigration(
                    old_version=item.migration.version,
                    new_version=new_ver,
                    old_path=path,
                    new_path=new_path,
                    var_name=item.var_name,
                    cleared_snapshot_hashes=cleared,
                )
            )
    rebased.sort(key=lambda r: r.new_version)
    return RebaseResult(rebased=tuple(rebased), warnings=tuple(warnings))


def _validate_squash_prefix(
    prefix: list[DiscoveredMigrationFile],
    *,
    through: str,
    root: Path,
    applied_versioned: frozenset[str],
    force: bool,
) -> None:
    if not prefix or prefix[-1].migration.version != through:
        raise MigrationError(f"Migration version '{through}' not found in {root}")
    if len(prefix) < 2:
        raise MigrationError("Squash requires at least 2 migrations in the selected prefix")
    if not force:
        live_hit = sorted({item.migration.version for item in prefix} & set(applied_versioned))
        if live_hit:
            raise MigrationError(
                f"Cannot squash live-applied VERSIONED migration(s): {', '.join(live_hit)} "
                "(pass force=True to override)"
            )
    for item in prefix:
        if any(op.op_kind == "run_python" for op in item.migration.ops):
            raise MigrationError(
                f"Cannot squash migration '{item.migration.version}' containing RunPython"
            )


def _squash_ops_via_model_diff(
    prefix: list[DiscoveredMigrationFile],
    ctx: SquashModelContext,
    eff_schema: str,
) -> tuple[PlanOp, ...]:
    pre_table_ops: list[PlanOp] = []
    post_table_ops: list[PlanOp] = []
    for item in prefix:
        for op in item.migration.ops:
            if op.op_kind == "create_collation":
                pre_table_ops.append(op)
            elif op.op_kind in _LIFECYCLE_OP_KINDS:
                post_table_ops.append(op)
    diff_ops = list(
        diff_snapshots(SchemaSnapshot(schema=eff_schema, tables={}), ctx.desired_snapshot)
    )
    insert_at = next(
        (
            i
            for i, op in enumerate(diff_ops)
            if op.op_kind not in ("create_schema", "create_extension")
        ),
        len(diff_ops),
    )
    return (*diff_ops[:insert_at], *pre_table_ops, *diff_ops[insert_at:], *post_table_ops)


def squash_migration_files(
    directory: Path,
    *,
    through: str,
    title: str | None = None,
    schema: str = "public",
    model_ctx: SquashModelContext | None = None,
    model_context: SquashModelContext | None = None,
    applied_versioned: frozenset[str] = frozenset(),
    force: bool = False,
) -> SquashResult:
    """Collapse a prefix of migration files through `through` into a single migration file."""
    ctx = model_ctx or model_context
    discovered = discover_migration_files(directory)
    _check_duplicate_versions(discovered)
    prefix = [item for item in discovered if item.migration.version <= through]
    _validate_squash_prefix(
        prefix,
        through=through,
        root=directory,
        applied_versioned=applied_versioned,
        force=force,
    )

    use_model_diff = ctx is not None and len(prefix) == len(discovered)
    eff_schema = ctx.schema if ctx is not None else schema
    eff_title = title if title is not None else prefix[-1].migration.title
    squashed_ops = (
        _squash_ops_via_model_diff(prefix, ctx, eff_schema)
        if use_model_diff and ctx is not None
        else tuple(op for item in prefix for op in item.migration.ops)
    )

    plan = compile_plan(
        squashed_ops,
        schema=eff_schema,
        version=through,
        title=eff_title,
        online=False,
    )
    replaces = tuple(
        dict.fromkeys(
            ver
            for item in prefix
            for ver in (
                (*item.migration.replaces, item.migration.version)
                if item.migration.replaces
                else (item.migration.version,)
            )
        )
    )
    after_h = prefix[-1].migration.after_snapshot_hash
    if after_h is None and use_model_diff and ctx is not None:
        after_h = ctx.desired_snapshot.canonical_hash()
    plan = replace(
        plan,
        before_snapshot_hash=prefix[0].migration.before_snapshot_hash,
        after_snapshot_hash=after_h,
        replaces=replaces,
    )
    rendered = render_python_migration(plan)
    out_path = directory / f"{plan.slug}.py"
    removed_paths = tuple(dict.fromkeys(item.path for item in prefix))
    for old_path in removed_paths:
        old_path.unlink(missing_ok=True)
    out_path.write_text(rendered, encoding="utf-8")
    return SquashResult(
        squashed_version=through,
        output_path=out_path,
        squashed_versions=tuple(item.migration.version for item in prefix),
        removed_paths=removed_paths,
        used_model_diff=use_model_diff,
    )
