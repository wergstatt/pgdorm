"""High-level one-call workspace extraction and sync helper for `pgdorm.codegraph`."""

import asyncio
from pathlib import Path

from pgdorm.codegraph._extract import ExtractionResult, extract_repository
from pgdorm.codegraph._sync import SyncStats, detect_workspace_context, sync_extraction
from pgdorm.runtime import Pool


def _extract_root(
    root: Path,
    repo_key: str | None,
    workspace: str | None,
) -> tuple[str, str, str, ExtractionResult]:
    resolved_root = root.resolve()
    detected_repo, detected_ws = detect_workspace_context(resolved_root)
    key = repo_key or detected_repo
    ws = workspace or detected_ws
    return key, ws, str(resolved_root), extract_repository(resolved_root)


async def sync_workspace(
    pool: Pool,
    root: Path,
    *,
    repo_key: str | None = None,
    workspace: str | None = None,
) -> SyncStats:
    """Extract a repository checkout and sync it into `main` or a CoW delta workspace."""
    key, ws, root_path, result = await asyncio.to_thread(_extract_root, root, repo_key, workspace)
    return await sync_extraction(
        pool,
        repo_key=key,
        root_path=root_path,
        workspace=ws,
        result=result,
    )
