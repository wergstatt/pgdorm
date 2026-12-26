"""Collapse a prefix or full stack of local migration files into one migration."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from pgdorm._compat import frozendict
from pgdorm.migrate._catalog import MigrationError, SchemaSnapshot
from pgdorm.migrate._plan._ddl import compile_plan
from pgdorm.migrate._plan._diff import diff_snapshots
from pgdorm.migrate._plan._manifest import (
    DiscoveredMigration,
    discover_migration_files,
    render_python_migration,
)
from pgdorm.migrate._plan._ops import (
    CreateAppendOnlyTrigger,
    CreateCollation,
    CreatePartitions,
    DropAppendOnlyTrigger,
    DropCollation,
    MigrationOp,
    RunPython,
)
from pgdorm.migrate._plan._order import order_ops_by_dependencies

__all__ = [
    "SquashModelContext",
    "SquashResult",
    "squash_migration_files",
]

_PRE_LIFECYCLE_OPS = (CreateCollation,)
_POST_LIFECYCLE_OPS = (
    CreatePartitions,
    CreateAppendOnlyTrigger,
    DropAppendOnlyTrigger,
    DropCollation,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class SquashModelContext:
    """Optional model snapshot context enabling clean model-diff squashes through the tip."""

    schema: str = "public"
    desired_snapshot: SchemaSnapshot | None = None
    canonical_desired: SchemaSnapshot | None = None
    extension_schemas: Mapping[str, str] = frozendict()
    online: bool = True


@dataclass(frozen=True, kw_only=True, slots=True)
class SquashResult:
    """Summary returned by `squash_migration_files()`."""

    through_version: str
    squashed_versions: tuple[str, ...]
    output_path: Path
    removed_paths: tuple[Path, ...]
    used_model_diff: bool


def _reject_run_python(items: Sequence[DiscoveredMigration]) -> None:
    for item in items:
        for op in item.migration.ops:
            if isinstance(op, RunPython):
                raise MigrationError(
                    f"Cannot squash migration {item.migration.version!r} containing "
                    f"RunPython {op.name!r}; Python bodies cannot be safely concatenated."
                )


def _extract_lifecycle_ops(
    items: Sequence[DiscoveredMigration],
) -> tuple[tuple[MigrationOp, ...], tuple[MigrationOp, ...]]:
    pre: list[MigrationOp] = []
    post: list[MigrationOp] = []
    for item in items:
        for op in item.migration.ops:
            if isinstance(op, _PRE_LIFECYCLE_OPS):
                pre.append(op)
            elif isinstance(op, _POST_LIFECYCLE_OPS):
                post.append(op)
    return tuple(pre), tuple(post)


def _build_model_diff_ops(
    to_squash: Sequence[DiscoveredMigration],
    model_ctx: SquashModelContext,
) -> tuple[MigrationOp, ...]:
    assert model_ctx.desired_snapshot is not None
    empty_snap = SchemaSnapshot(schema=model_ctx.schema, tables={})
    model_ops = diff_snapshots(
        empty_snap,
        model_ctx.desired_snapshot,
        canonical_desired=model_ctx.canonical_desired,
        extension_schemas=model_ctx.extension_schemas,
    )
    pre_ops, post_ops = _extract_lifecycle_ops(to_squash)
    base_ops = (
        tuple(order_ops_by_dependencies((*pre_ops, *model_ops), schema=model_ctx.schema))
        if pre_ops
        else model_ops
    )
    return (*base_ops, *post_ops)


def _concat_prefix_ops(items: Sequence[DiscoveredMigration]) -> tuple[MigrationOp, ...]:
    return tuple(op for item in items for op in item.migration.ops)


def _check_live_applied_guard(
    to_squash: Sequence[DiscoveredMigration],
    applied_versioned: frozenset[str],
    *,
    force: bool,
) -> None:
    if force or not applied_versioned:
        return
    live_hits = [d.migration.version for d in to_squash if d.migration.version in applied_versioned]
    if live_hits:
        raise MigrationError(
            "Refusing to squash live-applied VERSIONED migration(s): "
            f"{', '.join(live_hits)}. Pass --force to override."
        )


def squash_migration_files(
    directory: Path,
    *,
    through: str,
    title: str | None = None,
    model_ctx: SquashModelContext | None = None,
    applied_versioned: frozenset[str] = frozenset(),
    force: bool = False,
) -> SquashResult:
    """Collapse migrations `M1..Mk` (`<= through`) into a single file at version `Mk.version`."""
    discovered = discover_migration_files(directory)
    if not any(d.migration.version == through for d in discovered):
        raise MigrationError(f"Migration version {through!r} not found in {directory}.")

    to_squash = [d for d in discovered if d.migration.version <= through]
    remaining = [d for d in discovered if d.migration.version > through]
    if len(to_squash) < 2:
        raise MigrationError(
            f"Need at least 2 migrations through {through!r} to squash (found {len(to_squash)})."
        )
    _check_live_applied_guard(to_squash, applied_versioned, force=force)
    _reject_run_python(to_squash)

    first_mig = to_squash[0].migration
    last_mig = to_squash[-1].migration
    eff_schema = model_ctx.schema if model_ctx is not None else "public"
    eff_online = model_ctx.online if model_ctx is not None else True
    use_model_diff = (
        not remaining and model_ctx is not None and model_ctx.desired_snapshot is not None
    )

    if use_model_diff:
        assert model_ctx is not None
        ops = _build_model_diff_ops(to_squash, model_ctx)
        after_hash = (
            model_ctx.canonical_desired.canonical_hash()
            if model_ctx.canonical_desired is not None
            else last_mig.after_snapshot_hash
        )
    else:
        ops = _concat_prefix_ops(to_squash)
        after_hash = last_mig.after_snapshot_hash

    plan = replace(
        compile_plan(
            ops,
            schema=eff_schema,
            version=last_mig.version,
            title=title or last_mig.title,
            online=eff_online,
        ),
        before_snapshot_hash=first_mig.before_snapshot_hash,
        after_snapshot_hash=after_hash,
    )
    out_path = directory / f"{plan.slug}.py"
    out_path.write_text(render_python_migration(plan), encoding="utf-8")

    out_resolved = out_path.resolve()
    removed: list[Path] = []
    for item in to_squash:
        if item.path.resolve() != out_resolved and item.path.exists():
            item.path.unlink()
            removed.append(item.path)

    return SquashResult(
        through_version=through,
        squashed_versions=tuple(d.migration.version for d in to_squash),
        output_path=out_path,
        removed_paths=tuple(removed),
        used_model_diff=use_model_diff,
    )
