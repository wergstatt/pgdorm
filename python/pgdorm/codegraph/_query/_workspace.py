"""High-level one-call workspace extraction and sync helper for `pgdorm.codegraph`."""

import asyncio
from pathlib import Path

from pgdorm.codegraph._extract import ExtractionResult, extract_repository
from pgdorm.codegraph._sync import BASE_WORKSPACE, SyncStats, sync_extraction
from pgdorm.runtime import Pool


def _extract_root(root: Path, repo_key: str | None) -> tuple[str, str, ExtractionResult]:
    resolved_root = root.resolve()
    key = repo_key or resolved_root.name
    return key, str(resolved_root), extract_repository(resolved_root)


async def sync_workspace(
    pool: Pool,
    root: Path,
    *,
    repo_key: str | None = None,
    workspace: str = BASE_WORKSPACE,
) -> SyncStats:
    """Extract a repository checkout and sync it into `main` or a CoW delta workspace."""
    key, root_path, result = await asyncio.to_thread(_extract_root, root, repo_key)
    return await sync_extraction(
        pool,
        repo_key=key,
        root_path=root_path,
        workspace=workspace,
        result=result,
    )
