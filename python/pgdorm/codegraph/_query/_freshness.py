"""Auto-sync freshness cache, two-phase dirty detection, and header formatting."""

import time
from collections.abc import Mapping
from pathlib import Path

from pgdorm.codegraph._extract import (
    discover_source_stats,
    extract_changed_files,
    scan_changed_files,
)
from pgdorm.codegraph._query._models import FreshnessResult, WorkspaceScope
from pgdorm.codegraph._schema import CodeRepo
from pgdorm.codegraph._sync import (
    DeltaBatch,
    load_effective_seed,
    sync_delta_extraction,
    sync_workspace,
)
from pgdorm.query import select
from pgdorm.runtime import Pool


class StatCache:
    __slots__ = ("_entries",)

    def __init__(self) -> None:
        self._entries: dict[tuple[str, str], dict[str, tuple[int, int]]] = {}

    def matches(
        self, repo_key: str, workspace: str, snapshot: Mapping[str, tuple[int, int]]
    ) -> bool:
        prev = self._entries.get((repo_key, workspace))
        return prev is not None and prev == snapshot

    def update(
        self, repo_key: str, workspace: str, snapshot: Mapping[str, tuple[int, int]]
    ) -> None:
        self._entries[(repo_key, workspace)] = dict(snapshot)

    def clear(self) -> None:
        self._entries.clear()


def snapshot_workspace_stats(root: Path) -> dict[str, tuple[int, int]]:
    return discover_source_stats(root)


def _resolve_existing_dir(path: str | Path | None) -> Path | None:
    if path is None:
        return None
    p = Path(path)
    return p.resolve() if p.is_dir() else None


def format_freshness_header(result: FreshnessResult) -> str:
    if result.synced:
        return (
            f"[cg: {result.workspace} | "
            f"synced {result.files_changed} file(s) in {result.sync_ms}ms]"
        )
    return f"[cg: {result.workspace} | fresh ({result.sync_ms}ms)]"


async def resolve_repo_root(
    pool: Pool,
    *,
    repo_key: str,
    explicit_root: str | Path | None = None,
) -> Path | None:
    resolved = _resolve_existing_dir(explicit_root)
    if resolved is not None:
        return resolved
    row = await pool.one_or_none(
        select(CodeRepo).columns(CodeRepo.root_path).where(CodeRepo.repo_key == repo_key)
    )
    if row is None:
        return None
    return _resolve_existing_dir(str(row[0]))


def _resolve_root_path(root: Path) -> Path:
    return Path(root).resolve()


async def ensure_fresh_sync(
    pool: Pool,
    root: Path,
    *,
    scope: WorkspaceScope,
    stat_cache: StatCache | None = None,
) -> FreshnessResult:
    t0 = time.monotonic()
    resolved = _resolve_root_path(root)
    snap = snapshot_workspace_stats(resolved)
    if not snap:
        return FreshnessResult(
            workspace=scope.workspace,
            synced=False,
            files_changed=0,
            sync_ms=int((time.monotonic() - t0) * 1000),
        )
    if stat_cache is not None and stat_cache.matches(scope.repo_key, scope.workspace, snap):
        return FreshnessResult(
            workspace=scope.workspace,
            synced=False,
            files_changed=0,
            sync_ms=int((time.monotonic() - t0) * 1000),
            from_cache=True,
        )
    seed = await load_effective_seed(pool, repo_key=scope.repo_key, workspace=scope.workspace)
    if seed is None:
        stats = await sync_workspace(
            pool, resolved, repo_key=scope.repo_key, workspace=scope.workspace
        )
        changed_n = stats.files_upserted + stats.files_deleted + stats.files_tombstoned
        if stat_cache is not None:
            stat_cache.update(scope.repo_key, scope.workspace, snap)
        return FreshnessResult(
            workspace=scope.workspace,
            synced=changed_n > 0,
            files_changed=changed_n,
            sync_ms=int((time.monotonic() - t0) * 1000),
        )
    existing_files, seed_syms = seed
    present, changed, unchanged = scan_changed_files(resolved, existing_files, disk_stats=snap)
    deleted_paths = set(existing_files) - present
    if not changed and not deleted_paths:
        if stat_cache is not None:
            stat_cache.update(scope.repo_key, scope.workspace, snap)
        return FreshnessResult(
            workspace=scope.workspace,
            synced=False,
            files_changed=0,
            sync_ms=int((time.monotonic() - t0) * 1000),
        )
    inc = extract_changed_files(
        resolved,
        present_paths=present,
        changed=changed,
        unchanged_count=unchanged,
        seed_symbols=seed_syms,
    )
    stats = await sync_delta_extraction(
        pool,
        scope=scope,
        root_path=str(resolved),
        delta=DeltaBatch(
            present_paths=inc.present_paths,
            changed_files=inc.changed_files,
            symbols=inc.symbols,
            edges=inc.edges,
        ),
    )
    changed_n = stats.files_upserted + stats.files_deleted + stats.files_tombstoned
    if stat_cache is not None:
        stat_cache.update(scope.repo_key, scope.workspace, snap)
    return FreshnessResult(
        workspace=scope.workspace,
        synced=changed_n > 0,
        files_changed=changed_n,
        sync_ms=int((time.monotonic() - t0) * 1000),
    )
