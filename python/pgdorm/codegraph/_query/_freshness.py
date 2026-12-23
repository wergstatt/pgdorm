"""Stat-cached freshness guard and repository-root resolution for MCP and CLI queries."""

import asyncio
import time
from dataclasses import dataclass
from pathlib import Path

from pgdorm.codegraph._extract import discover_source_files
from pgdorm.codegraph._query._workspace import sync_workspace
from pgdorm.codegraph._schema import CodeRepo
from pgdorm.codegraph._sync import WorkspaceScope, init_codegraph
from pgdorm.query import select
from pgdorm.runtime import Pool


@dataclass(frozen=True, kw_only=True, slots=True)
class FreshnessResult:
    """Outcome of a pre-query freshness check or incremental sync."""

    workspace: str
    synced: bool
    files_changed: int
    sync_ms: int
    from_cache: bool = False


def snapshot_workspace_stats(root: Path) -> dict[str, tuple[int, int]]:
    """Return `{rel_path: (size_bytes, mtime_ns)}` for all indexed source files under `root`."""
    resolved = root.resolve()
    out: dict[str, tuple[int, int]] = {}
    for fpath in discover_source_files(resolved):
        rel = fpath.relative_to(resolved).as_posix()
        st = fpath.stat()
        out[rel] = (st.st_size, st.st_mtime_ns)
    return out


class StatCache:
    """In-process stat snapshot cache allowing ~10ms clean checks across long-lived MCP sessions."""

    __slots__ = ("_snapshots",)

    def __init__(self) -> None:
        self._snapshots: dict[tuple[str, str], dict[str, tuple[int, int]]] = {}

    def matches(self, root_key: str, workspace: str, current: dict[str, tuple[int, int]]) -> bool:
        prev = self._snapshots.get((root_key, workspace))
        return prev is not None and prev == current

    def update(self, root_key: str, workspace: str, snap: dict[str, tuple[int, int]]) -> None:
        self._snapshots[(root_key, workspace)] = snap

    def clear(self) -> None:
        self._snapshots.clear()


def _resolve_existing_dir(path: Path) -> Path | None:
    resolved = path.resolve()
    return resolved if resolved.is_dir() else None


async def resolve_repo_root(
    pool: Pool,
    *,
    repo_key: str,
    explicit_root: Path | None = None,
) -> Path | None:
    """Resolve an existing checkout root from explicit path or `cg.code_repo`."""
    if explicit_root is not None:
        candidate = await asyncio.to_thread(_resolve_existing_dir, explicit_root)
        if candidate is not None:
            return candidate
    row = await pool.one_or_none(
        select(CodeRepo).columns(CodeRepo.root_path).where(CodeRepo.repo_key == repo_key).limit(1)
    )
    if row is not None:
        return await asyncio.to_thread(_resolve_existing_dir, Path(str(row[0])))
    return None


async def ensure_fresh_sync(
    pool: Pool,
    root: Path,
    *,
    scope: WorkspaceScope,
    stat_cache: StatCache | None = None,
) -> FreshnessResult:
    """Guarantee `cg` reflects current disk state with minimal clean-tree overhead."""
    t0 = time.monotonic()
    resolved = await asyncio.to_thread(Path.resolve, root)
    root_key = str(resolved)
    current_snap = await asyncio.to_thread(snapshot_workspace_stats, resolved)
    if not current_snap:
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        return FreshnessResult(
            workspace=scope.workspace,
            synced=False,
            files_changed=0,
            sync_ms=elapsed_ms,
            from_cache=False,
        )
    if stat_cache is not None and stat_cache.matches(root_key, scope.workspace, current_snap):
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        return FreshnessResult(
            workspace=scope.workspace,
            synced=False,
            files_changed=0,
            sync_ms=elapsed_ms,
            from_cache=True,
        )

    await init_codegraph(pool)
    stats = await sync_workspace(pool, resolved, repo_key=scope.repo_key, workspace=scope.workspace)
    changed = stats.files_upserted + stats.files_tombstoned + stats.files_deleted
    if stat_cache is not None:
        stat_cache.update(root_key, scope.workspace, current_snap)
    elapsed_ms = int((time.monotonic() - t0) * 1000)
    return FreshnessResult(
        workspace=scope.workspace,
        synced=changed > 0,
        files_changed=changed,
        sync_ms=elapsed_ms,
        from_cache=False,
    )


def format_freshness_header(result: FreshnessResult) -> str:
    """Render a compact 1-line freshness header prepended to MCP/CLI responses."""
    if result.synced:
        return (
            f"[cg: {result.workspace} | synced {result.files_changed} file(s) "
            f"in {result.sync_ms}ms]"
        )
    return f"[cg: {result.workspace} | fresh ({result.sync_ms}ms)]"
