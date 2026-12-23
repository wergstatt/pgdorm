"""High-level two-phase workspace extraction and sync helper for `pgdorm.codegraph`."""

import asyncio
from collections.abc import Mapping, Sequence
from pathlib import Path

from pgdorm.codegraph._extract import (
    ExistingFileMeta,
    ExtractionResult,
    IncrementalExtractionResult,
    SeedSymbol,
    extract_changed_files,
    extract_repository,
    scan_changed_files,
)
from pgdorm.codegraph._query._overlay import ResolvedWorkspace, resolve_workspace_scope
from pgdorm.codegraph._schema import GraphFile, SymbolNode, symbol_meta_from_raw
from pgdorm.codegraph._sync import (
    BASE_WORKSPACE,
    ExistingFileMetaProto,
    ExistingFileMetaSeed,
    IncrementalExtractionResultProto,
    IncrementalExtractorFn,
    SeedSymbolProto,
    SeedSymbolSeed,
    SyncStats,
    WorkspaceScope,
    detect_workspace_context,
    sync_delta_extraction,
    sync_extraction,
)
from pgdorm.query import cte, lit, not_exists, select, union_all, with_
from pgdorm.runtime import Pool

_META_COLS = (
    GraphFile.file_path,
    GraphFile.content_hash,
    GraphFile.size_bytes,
    GraphFile.mtime_ns,
    GraphFile.language_type_id,
)

_SEED_COLS = (
    SymbolNode.file_path,
    SymbolNode.symbol_key,
    SymbolNode.node_kind_type_id,
    SymbolNode.language_type_id,
    SymbolNode.name,
    SymbolNode.qualified_name,
    SymbolNode.metadata_json,
)


def _resolve_root_context(
    root: Path,
    repo_key: str | None,
    workspace: str | None,
) -> tuple[Path, str, str]:
    resolved_root = root.resolve()
    detected_repo, detected_ws = detect_workspace_context(resolved_root)
    return resolved_root, repo_key or detected_repo, workspace or detected_ws


def _extract_root(resolved_root: Path) -> ExtractionResult:
    return extract_repository(resolved_root)


def _to_extract_meta(
    existing_files: Mapping[str, ExistingFileMetaProto],
) -> dict[str, ExistingFileMeta]:
    return {
        k: ExistingFileMeta(
            file_path=v.file_path,
            content_hash=v.content_hash,
            size_bytes=v.size_bytes,
            mtime_ns=v.mtime_ns,
            language_id=v.language_id,
        )
        for k, v in existing_files.items()
    }


def _to_extract_seeds(seed_symbols: Sequence[SeedSymbolProto]) -> list[SeedSymbol]:
    return [
        SeedSymbol(
            file_path=s.file_path,
            symbol_key=s.symbol_key,
            kind_id=s.kind_id,
            language_id=s.language_id,
            name=s.name,
            qualified_name=s.qualified_name,
            schema_name=s.schema_name,
            is_abstract_table=s.is_abstract_table,
        )
        for s in seed_symbols
    ]


async def _load_effective_file_meta(
    pool: Pool,
    scope: ResolvedWorkspace,
) -> dict[str, ExistingFileMetaSeed]:
    """Load only file metadata (size/mtime/hash) without transferring symbol rows."""
    if not scope.is_overlay:
        rows = await pool.all(
            select(GraphFile).columns(*_META_COLS).where(GraphFile.code_workspace_id == scope.ws_id)
        )
    else:
        assert scope.base_ws_id is not None
        overridden = cte(
            "overridden_files",
            select(GraphFile)
            .columns(GraphFile.file_path)
            .where(GraphFile.code_workspace_id == scope.ws_id),
            materialized=True,
        )
        ws_files = (
            select(GraphFile)
            .columns(*_META_COLS)
            .where((GraphFile.code_workspace_id == scope.ws_id) & ~GraphFile.is_tombstone)
        )
        base_files = (
            select(GraphFile)
            .columns(*_META_COLS)
            .where(
                (GraphFile.code_workspace_id == scope.base_ws_id)
                & not_exists(
                    select(overridden)
                    .columns(lit(1))
                    .where(overridden[GraphFile.file_path] == GraphFile.file_path)
                )
            )
        )
        rows = await pool.all(with_(overridden, query=union_all(ws_files, base_files)))
    return {
        str(r[0]): ExistingFileMetaSeed(
            file_path=str(r[0]),
            content_hash=str(r[1]),
            size_bytes=int(str(r[2])),
            mtime_ns=int(str(r[3])),
            language_id=int(str(r[4])),
        )
        for r in rows
    }


async def _load_effective_seed_symbols(
    pool: Pool,
    scope: ResolvedWorkspace,
) -> list[SeedSymbolSeed]:
    """Load symbol seeds only after stat-scanning confirms at least one changed file."""
    if not scope.is_overlay:
        rows = await pool.all(
            select(SymbolNode)
            .columns(*_SEED_COLS)
            .where(SymbolNode.code_workspace_id == scope.ws_id)
        )
    else:
        assert scope.base_ws_id is not None
        overridden = cte(
            "overridden_files",
            select(GraphFile)
            .columns(GraphFile.file_path)
            .where(GraphFile.code_workspace_id == scope.ws_id),
            materialized=True,
        )
        ws_syms = (
            select(SymbolNode)
            .columns(*_SEED_COLS)
            .where(SymbolNode.code_workspace_id == scope.ws_id)
        )
        base_syms = (
            select(SymbolNode)
            .columns(*_SEED_COLS)
            .where(
                (SymbolNode.code_workspace_id == scope.base_ws_id)
                & not_exists(
                    select(overridden)
                    .columns(lit(1))
                    .where(overridden[GraphFile.file_path] == SymbolNode.file_path)
                )
            )
        )
        rows = await pool.all(with_(overridden, query=union_all(ws_syms, base_syms)))
    seeds: list[SeedSymbolSeed] = []
    for r in rows:
        meta = symbol_meta_from_raw(r[6])
        seeds.append(
            SeedSymbolSeed(
                file_path=str(r[0]),
                symbol_key=str(r[1]),
                kind_id=int(str(r[2])),
                language_id=int(str(r[3])),
                name=str(r[4]),
                qualified_name=str(r[5]),
                schema_name=meta.schema_name,
                is_abstract_table=meta.is_abstract_table,
            )
        )
    return seeds


async def _sync_two_phase_incremental(
    pool: Pool,
    resolved_root: Path,
    scope: WorkspaceScope,
    resolved: ResolvedWorkspace,
    existing_files: dict[str, ExistingFileMetaSeed],
) -> SyncStats:
    present_paths, changed, unchanged = await asyncio.to_thread(
        scan_changed_files, resolved_root, _to_extract_meta(existing_files)
    )
    if not changed and present_paths == frozenset(existing_files):
        return SyncStats(
            workspace=scope.workspace,
            is_base=scope.workspace == BASE_WORKSPACE,
            files_upserted=0,
            files_tombstoned=0,
            files_deleted=0,
            files_unchanged=unchanged,
            symbols_written=0,
            edges_written=0,
        )
    if not changed:
        delta: IncrementalExtractionResultProto = IncrementalExtractionResult(
            present_paths=present_paths,
            changed_files=(),
            symbols=(),
            edges=(),
            unchanged_count=unchanged,
        )
    else:
        seed_symbols = await _load_effective_seed_symbols(pool, resolved)
        delta = await asyncio.to_thread(
            extract_changed_files,
            resolved_root,
            present_paths=present_paths,
            changed=changed,
            unchanged_count=unchanged,
            seed_symbols=_to_extract_seeds(seed_symbols),
        )
    return await sync_delta_extraction(pool, scope=scope, root_path=str(resolved_root), delta=delta)


async def sync_workspace(
    pool: Pool,
    root: Path,
    *,
    repo_key: str | None = None,
    workspace: str | None = None,
    incremental_extractor: IncrementalExtractorFn | None = None,
) -> SyncStats:
    """Extract a repository checkout and sync it into `main` or a CoW delta workspace."""
    resolved_root, key, ws = await asyncio.to_thread(
        _resolve_root_context, root, repo_key, workspace
    )
    ws_scope = WorkspaceScope(repo_key=key, workspace=ws)
    resolved = await resolve_workspace_scope(pool, ws_scope)
    if resolved is not None:
        existing_files = await _load_effective_file_meta(pool, resolved)
        if existing_files:
            if incremental_extractor is None:
                return await _sync_two_phase_incremental(
                    pool, resolved_root, ws_scope, resolved, existing_files
                )
            seed_symbols = await _load_effective_seed_symbols(pool, resolved)
            delta = await asyncio.to_thread(
                incremental_extractor,
                resolved_root,
                existing_files=existing_files,
                seed_symbols=seed_symbols,
            )
            return await sync_delta_extraction(
                pool, scope=ws_scope, root_path=str(resolved_root), delta=delta
            )

    result = await asyncio.to_thread(_extract_root, resolved_root)
    return await sync_extraction(
        pool, repo_key=key, root_path=str(resolved_root), workspace=ws, result=result
    )
