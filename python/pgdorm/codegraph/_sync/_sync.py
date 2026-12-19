"""Schema initialization and batched Copy-on-Write synchronization for `cg`."""

from collections.abc import Sequence

from pgdorm.codegraph._schema import (
    CODEGRAPH_REGISTRY,
    CODEGRAPH_SCHEMA,
    CODEGRAPH_SCHEMA_VERSION,
    CodeRepo,
    CodeWorkspace,
    EdgeKindType,
    GraphFile,
    LanguageType,
    NodeKindType,
    ProvenanceType,
    SymbolEdge,
    SymbolNode,
)
from pgdorm.codegraph._sync._diff import compute_base_diff, compute_overlay_diff
from pgdorm.codegraph._sync._protocols import (
    EdgeRecordProto,
    ExtractionResultProto,
    FileRecordProto,
    SymbolRecordProto,
    SyncStats,
)
from pgdorm.codegraph._sync._workspace_ctx import BASE_WORKSPACE
from pgdorm.migrate import PgClass, PgNamespace
from pgdorm.query import delete, insert, insert_many, select
from pgdorm.runtime import Pool, Transaction

_BATCH_SIZE = 5000


async def _has_code_repo_table(pool: Pool) -> bool:
    row = await pool.one_or_none(
        select(PgClass)
        .columns(PgClass.relname)
        .join(PgNamespace, on=PgClass.relnamespace == PgNamespace.oid)
        .where((PgNamespace.nspname == CODEGRAPH_SCHEMA) & (PgClass.relname == "code_repo"))
    )
    return row is not None


async def _schema_version_matches(pool: Pool) -> bool:
    rows = await pool.all(
        select(CodeRepo)
        .columns(CodeRepo.schema_version)
        .where(CodeRepo.schema_version != CODEGRAPH_SCHEMA_VERSION)
        .limit(1)
    )
    return not rows


async def init_codegraph(pool: Pool, *, reset: bool = False) -> None:
    """Create `cg` idempotently; reset on `reset=True` or version mismatch."""
    should_reset = reset
    if not should_reset and await _has_code_repo_table(pool):
        if await _schema_version_matches(pool):
            return
        should_reset = True

    if should_reset:
        await pool.drop_schema(CODEGRAPH_SCHEMA, if_exists=True, cascade=True)

    await pool.create_schema(CODEGRAPH_SCHEMA, if_not_exists=True)
    await pool.create_all(CODEGRAPH_REGISTRY)


async def drop_workspace(pool: Pool, *, repo_key: str, workspace: str) -> bool:
    """Delete a secondary workspace overlay via 1-RTT `ON DELETE CASCADE`."""
    if workspace == BASE_WORKSPACE:
        raise ValueError(
            "Cannot drop base workspace 'main'; use init_codegraph(reset=True) instead."
        )
    deleted = await pool.one_or_none(
        delete(CodeWorkspace)
        .using(CodeRepo)
        .where(
            (CodeWorkspace.code_repo_id == CodeRepo.code_repo_id)
            & (CodeRepo.repo_key == repo_key)
            & (CodeWorkspace.name == workspace)
        )
        .returning(CodeWorkspace.code_workspace_id)
    )
    return deleted is not None


async def _upsert_repo(tx: Transaction, *, repo_key: str, root_path: str) -> int:
    repo_id = await tx.one(
        insert(
            CodeRepo(
                repo_key=repo_key,
                root_path=root_path,
                schema_version=CODEGRAPH_SCHEMA_VERSION,
            )
        )
        .on_conflict_do_update(
            CodeRepo.repo_key,
            root_path=root_path,
            schema_version=CODEGRAPH_SCHEMA_VERSION,
        )
        .returning(CodeRepo.code_repo_id)
    )
    return repo_id[0]


async def _upsert_workspace(tx: Transaction, *, repo_id: int, name: str) -> int:
    is_base = name == BASE_WORKSPACE
    ws_id = await tx.one(
        insert(
            CodeWorkspace(
                code_repo_id=repo_id,
                name=name,
                is_base=is_base,
            )
        )
        .on_conflict_do_update(
            CodeWorkspace.code_repo_id,
            CodeWorkspace.name,
            is_base=is_base,
        )
        .returning(CodeWorkspace.code_workspace_id)
    )
    return ws_id[0]


async def _find_base_workspace_id(tx: Transaction, *, repo_id: int) -> int | None:
    row = await tx.one_or_none(
        select(CodeWorkspace)
        .columns(CodeWorkspace.code_workspace_id)
        .where((CodeWorkspace.code_repo_id == repo_id) & (CodeWorkspace.name == BASE_WORKSPACE))
    )
    return int(row[0]) if row is not None else None


async def _load_workspace_files(tx: Transaction, ws_id: int) -> dict[str, tuple[str, bool]]:
    rows = await tx.all(
        select(GraphFile)
        .columns(GraphFile.file_path, GraphFile.content_hash, GraphFile.is_tombstone)
        .where(GraphFile.code_workspace_id == ws_id)
    )
    return {str(r[0]): (str(r[1]), bool(r[2])) for r in rows}


async def _clear_file_children(tx: Transaction, ws_id: int, file_paths: Sequence[str]) -> None:
    if not file_paths:
        return
    await tx.execute(
        delete(SymbolEdge).where(
            (SymbolEdge.code_workspace_id == ws_id) & SymbolEdge.file_path.in_any(file_paths)
        )
    )
    await tx.execute(
        delete(SymbolNode).where(
            (SymbolNode.code_workspace_id == ws_id) & SymbolNode.file_path.in_any(file_paths)
        )
    )


async def _delete_workspace_files(tx: Transaction, ws_id: int, file_paths: Sequence[str]) -> None:
    if not file_paths:
        return
    await _clear_file_children(tx, ws_id, file_paths)
    await tx.execute(
        delete(GraphFile).where(
            (GraphFile.code_workspace_id == ws_id) & GraphFile.file_path.in_any(file_paths)
        )
    )


async def _upsert_graph_files(
    tx: Transaction,
    ws_id: int,
    files: Sequence[FileRecordProto],
    tombstones: Sequence[str],
) -> None:
    rows = [
        GraphFile(
            code_workspace_id=ws_id,
            file_path=f.file_path,
            language_type_id=LanguageType(f.language_id),
            content_hash=f.content_hash,
            size_bytes=f.size_bytes,
            mtime_ns=f.mtime_ns,
            is_tombstone=False,
            source_text=f.source_text,
        )
        for f in files
    ]
    rows.extend(
        GraphFile(
            code_workspace_id=ws_id,
            file_path=fp,
            # Placeholder enum value; tombstone rows are excluded by is_tombstone=True.
            language_type_id=LanguageType.PYTHON,
            content_hash="",
            size_bytes=0,
            mtime_ns=0,
            is_tombstone=True,
            source_text="",
        )
        for fp in tombstones
    )
    for start in range(0, len(rows), _BATCH_SIZE):
        chunk = rows[start : start + _BATCH_SIZE]
        await tx.execute(
            insert_many(GraphFile, chunk).on_conflict_do_update(
                GraphFile.code_workspace_id,
                GraphFile.file_path,
                by_name=True,
                exclude=(GraphFile.code_workspace_id, GraphFile.file_path),
            )
        )


async def _write_symbols(
    tx: Transaction,
    ws_id: int,
    symbols: Sequence[SymbolRecordProto],
    target_files: frozenset[str],
) -> int:
    # Deduplicate by canonical symbol_key so intra-batch duplicates never violate uniqueness.
    deduped: dict[str, SymbolNode] = {}
    for s in symbols:
        if s.file_path not in target_files:
            continue
        deduped[s.symbol_key] = SymbolNode(
            code_workspace_id=ws_id,
            file_path=s.file_path,
            symbol_key=s.symbol_key,
            node_kind_type_id=NodeKindType(s.kind_id),
            language_type_id=LanguageType(s.language_id),
            name=s.name,
            qualified_name=s.qualified_name,
            signature=s.signature,
            start_line=s.start_line,
            end_line=s.end_line,
            is_exported=s.is_exported,
        )
    rows = list(deduped.values())
    for start in range(0, len(rows), _BATCH_SIZE):
        chunk = rows[start : start + _BATCH_SIZE]
        await tx.execute(
            insert_many(SymbolNode, chunk).on_conflict_do_update(
                SymbolNode.code_workspace_id,
                SymbolNode.symbol_key,
                by_name=True,
                exclude=(SymbolNode.code_workspace_id, SymbolNode.symbol_key),
            )
        )
    return len(rows)


async def _write_edges(
    tx: Transaction,
    ws_id: int,
    edges: Sequence[EdgeRecordProto],
    target_files: frozenset[str],
) -> int:
    rows = [
        SymbolEdge(
            code_workspace_id=ws_id,
            file_path=e.file_path,
            source_key=e.source_key,
            target_key=e.target_key,
            edge_kind_type_id=EdgeKindType(e.kind_id),
            provenance_type_id=ProvenanceType(e.provenance_id),
            line=e.line,
        )
        for e in edges
        if e.file_path in target_files
    ]
    for start in range(0, len(rows), _BATCH_SIZE):
        await tx.execute(insert_many(SymbolEdge, rows[start : start + _BATCH_SIZE]))
    return len(rows)


async def _apply_file_changes(
    tx: Transaction,
    *,
    ws_id: int,
    upsert_files: Sequence[FileRecordProto],
    tombstone_files: Sequence[str],
    delete_files: Sequence[str],
    result: ExtractionResultProto,
) -> tuple[int, int]:
    await _delete_workspace_files(tx, ws_id, delete_files)
    replaced_paths = tuple(f.file_path for f in upsert_files)
    await _clear_file_children(tx, ws_id, (*replaced_paths, *tombstone_files))
    await _upsert_graph_files(tx, ws_id, upsert_files, tombstone_files)
    target_set = frozenset(replaced_paths)
    symbols_written = await _write_symbols(tx, ws_id, result.symbols, target_set)
    edges_written = await _write_edges(tx, ws_id, result.edges, target_set)
    return symbols_written, edges_written


async def sync_extraction(
    pool: Pool,
    *,
    repo_key: str,
    root_path: str,
    workspace: str,
    result: ExtractionResultProto,
) -> SyncStats:
    """Persist an extraction into `main` (full incremental) or a CoW delta workspace."""
    is_base = workspace == BASE_WORKSPACE
    async with pool.transaction() as tx:
        repo_id = await _upsert_repo(tx, repo_key=repo_key, root_path=root_path)
        ws_id = await _upsert_workspace(tx, repo_id=repo_id, name=workspace)
        existing_rows = await _load_workspace_files(tx, ws_id)

        if is_base:
            existing_hashes = {fp: h for fp, (h, _) in existing_rows.items()}
            diff = compute_base_diff(existing_hashes, result.files)
            symbols_written, edges_written = await _apply_file_changes(
                tx,
                ws_id=ws_id,
                upsert_files=diff.upsert_files,
                tombstone_files=(),
                delete_files=diff.delete_files,
                result=result,
            )
            return SyncStats(
                workspace=workspace,
                is_base=True,
                files_upserted=len(diff.upsert_files),
                files_tombstoned=0,
                files_deleted=len(diff.delete_files),
                files_unchanged=diff.unchanged_count,
                symbols_written=symbols_written,
                edges_written=edges_written,
            )

        base_ws_id = await _find_base_workspace_id(tx, repo_id=repo_id)
        base_rows = await _load_workspace_files(tx, base_ws_id) if base_ws_id is not None else {}
        base_hashes = {fp: h for fp, (h, tomb) in base_rows.items() if not tomb}
        ov_diff = compute_overlay_diff(base_hashes, existing_rows, result.files)
        symbols_written, edges_written = await _apply_file_changes(
            tx,
            ws_id=ws_id,
            upsert_files=ov_diff.upsert_files,
            tombstone_files=ov_diff.tombstone_files,
            delete_files=ov_diff.delete_overlay_files,
            result=result,
        )
        return SyncStats(
            workspace=workspace,
            is_base=False,
            files_upserted=len(ov_diff.upsert_files),
            files_tombstoned=len(ov_diff.tombstone_files),
            files_deleted=len(ov_diff.delete_overlay_files),
            files_unchanged=ov_diff.unchanged_count,
            symbols_written=symbols_written,
            edges_written=edges_written,
        )
