"""High-level one-call workspace extraction and sync helper for `pgdorm.codegraph`."""

import asyncio
from collections.abc import Mapping, Sequence
from pathlib import Path

from pgdorm.codegraph._extract import (
    ExistingFileMeta,
    ExtractionResult,
    SeedSymbol,
    extract_incremental,
    extract_repository,
)
from pgdorm.codegraph._query._overlay import ResolvedWorkspace, resolve_workspace_scope
from pgdorm.codegraph._schema import GraphFile, SymbolNode, symbol_meta_from_raw
from pgdorm.codegraph._sync import (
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


def _default_extract_incremental(
    root: Path,
    *,
    existing_files: Mapping[str, ExistingFileMetaProto],
    seed_symbols: Sequence[SeedSymbolProto] = (),
    paths: Sequence[str] | None = None,
) -> IncrementalExtractionResultProto:
    meta = {
        k: ExistingFileMeta(
            file_path=v.file_path,
            content_hash=v.content_hash,
            size_bytes=v.size_bytes,
            mtime_ns=v.mtime_ns,
            language_id=v.language_id,
        )
        for k, v in existing_files.items()
    }
    seeds = [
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
    return extract_incremental(root, existing_files=meta, seed_symbols=seeds, paths=paths)


async def _load_effective_seed(
    pool: Pool,
    scope: ResolvedWorkspace,
) -> tuple[dict[str, ExistingFileMetaSeed], list[SeedSymbolSeed]]:
    if not scope.is_overlay:
        files_q = (
            select(GraphFile).columns(*_META_COLS).where(GraphFile.code_workspace_id == scope.ws_id)
        )
        syms_q = (
            select(SymbolNode)
            .columns(*_SEED_COLS)
            .where(SymbolNode.code_workspace_id == scope.ws_id)
        )
        async with pool.pipeline() as pipe:
            h_files = pipe.add(files_q)
            h_syms = pipe.add(syms_q)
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
        async with pool.pipeline() as pipe:
            h_files = pipe.add(with_(overridden, query=union_all(ws_files, base_files)))
            h_syms = pipe.add(with_(overridden, query=union_all(ws_syms, base_syms)))

    existing_files = {
        str(r[0]): ExistingFileMetaSeed(
            file_path=str(r[0]),
            content_hash=str(r[1]),
            size_bytes=int(str(r[2])),
            mtime_ns=int(str(r[3])),
            language_id=int(str(r[4])),
        )
        for r in h_files.all()
    }
    seed_symbols: list[SeedSymbolSeed] = []
    for r in h_syms.all():
        meta = symbol_meta_from_raw(r[6])
        seed_symbols.append(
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
    return existing_files, seed_symbols


async def sync_workspace(
    pool: Pool,
    root: Path,
    *,
    repo_key: str | None = None,
    workspace: str | None = None,
    incremental_extractor: IncrementalExtractorFn = _default_extract_incremental,
) -> SyncStats:
    """Extract a repository checkout and sync it into `main` or a CoW delta workspace."""
    resolved_root, key, ws = await asyncio.to_thread(
        _resolve_root_context, root, repo_key, workspace
    )
    root_path = str(resolved_root)

    ws_scope = WorkspaceScope(repo_key=key, workspace=ws)
    resolved = await resolve_workspace_scope(pool, ws_scope)
    if resolved is not None:
        existing_files, seed_symbols = await _load_effective_seed(pool, resolved)
        if existing_files:
            delta = await asyncio.to_thread(
                incremental_extractor,
                resolved_root,
                existing_files=existing_files,
                seed_symbols=seed_symbols,
            )
            return await sync_delta_extraction(
                pool,
                scope=ws_scope,
                root_path=root_path,
                delta=delta,
            )

    result = await asyncio.to_thread(_extract_root, resolved_root)
    return await sync_extraction(
        pool,
        repo_key=key,
        root_path=root_path,
        workspace=ws,
        result=result,
    )
