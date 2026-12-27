"""Low-level PostgreSQL transactional write and effective-seed loaders for CodeGraph sync."""

from collections.abc import Sequence
from dataclasses import dataclass

from pgdorm.codegraph._extract import ExistingFileMeta, SeedSymbol
from pgdorm.codegraph._schema import (
    BASE_WORKSPACE,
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
    symbol_meta_from_raw,
)
from pgdorm.codegraph._sync._diff import EdgeRecordProto, FileRecordProto, SymbolRecordProto
from pgdorm.query import delete, insert, insert_many, select
from pgdorm.runtime import Pool, Transaction

_CHUNK_SIZE = 500


@dataclass(frozen=True, kw_only=True, slots=True)
class WriteBatch:
    upsert_files: Sequence[FileRecordProto]
    tombstones: Sequence[str]
    delete_files: Sequence[str]
    symbols: Sequence[SymbolRecordProto]
    edges: Sequence[EdgeRecordProto]


async def ensure_repo_and_workspace(
    tx: Transaction,
    *,
    repo_key: str,
    root_path: str,
    workspace: str,
) -> tuple[int, int, int | None, bool]:
    is_base = workspace == BASE_WORKSPACE
    repo_row = await tx.one(
        insert(CodeRepo)
        .values(
            CodeRepo(
                repo_key=repo_key,
                root_path=root_path,
                schema_version=CODEGRAPH_SCHEMA_VERSION,
            )
        )
        .on_conflict_do_update(
            CodeRepo.repo_key,
            update_cols=(CodeRepo.root_path,) if is_base else (CodeRepo.schema_version,),
        )
        .returning(CodeRepo.code_repo_id)
    )
    repo_id = int(repo_row[0])

    async with tx.pipeline() as pipe:
        h_ws = pipe.add(
            insert(CodeWorkspace)
            .values(CodeWorkspace(code_repo_id=repo_id, name=workspace, is_base=is_base))
            .on_conflict_do_update(
                CodeWorkspace.code_repo_id,
                CodeWorkspace.name,
                update_cols=(CodeWorkspace.is_base,),
            )
            .returning(CodeWorkspace.code_workspace_id)
        )
        h_base = (
            pipe.add(
                select(CodeWorkspace)
                .columns(CodeWorkspace.code_workspace_id)
                .where((CodeWorkspace.code_repo_id == repo_id) & CodeWorkspace.is_base.is_true())
            )
            if not is_base
            else None
        )
    ws_id = int(h_ws.one()[0])
    if is_base:
        base_ws_id: int | None = ws_id
    else:
        assert h_base is not None
        base_row = h_base.one_or_none()
        base_ws_id = int(base_row[0]) if base_row is not None else None
    return repo_id, ws_id, base_ws_id, is_base


def _delete_stmts(ws_id: int, file_paths: Sequence[str]) -> tuple[object, object, object]:
    paths = tuple(file_paths)
    return (
        delete(SymbolEdge).where(
            (SymbolEdge.code_workspace_id == ws_id) & SymbolEdge.file_path.in_any(paths)
        ),
        delete(SymbolNode).where(
            (SymbolNode.code_workspace_id == ws_id) & SymbolNode.file_path.in_any(paths)
        ),
        delete(GraphFile).where(
            (GraphFile.code_workspace_id == ws_id) & GraphFile.file_path.in_any(paths)
        ),
    )


async def delete_workspace_files(
    tx: Transaction,
    ws_id: int,
    file_paths: Sequence[str],
) -> None:
    if not file_paths:
        return
    async with tx.pipeline() as pipe:
        for stmt in _delete_stmts(ws_id, file_paths):
            pipe.add(stmt)  # ty: ignore[invalid-argument-type]


def _build_file_upsert_stmts(ws_id: int, files: Sequence[FileRecordProto]) -> list[object]:
    if not files:
        return []
    rows = [
        GraphFile(
            code_workspace_id=ws_id,
            file_path=f.file_path,
            language_type_id=LanguageType(int(f.language_id)),
            content_hash=f.content_hash,
            size_bytes=f.size_bytes,
            mtime_ns=f.mtime_ns,
            is_tombstone=False,
            source_text=f.source_text,
        )
        for f in files
    ]
    return [
        insert_many(GraphFile, rows[start : start + _CHUNK_SIZE]).on_conflict_do_update(
            GraphFile.code_workspace_id,
            GraphFile.file_path,
            update_cols=(
                GraphFile.language_type_id,
                GraphFile.content_hash,
                GraphFile.size_bytes,
                GraphFile.mtime_ns,
                GraphFile.is_tombstone,
                GraphFile.source_text,
            ),
        )
        for start in range(0, len(rows), _CHUNK_SIZE)
    ]


def _build_tombstone_stmt(ws_id: int, paths: Sequence[str]) -> object | None:
    if not paths:
        return None
    rows = [
        GraphFile(
            code_workspace_id=ws_id,
            file_path=fp,
            language_type_id=LanguageType.PYTHON,
            content_hash="",
            size_bytes=0,
            mtime_ns=0,
            is_tombstone=True,
            source_text="",
        )
        for fp in paths
    ]
    return insert_many(GraphFile, rows).on_conflict_do_update(
        GraphFile.code_workspace_id,
        GraphFile.file_path,
        update_cols=(
            GraphFile.content_hash,
            GraphFile.size_bytes,
            GraphFile.mtime_ns,
            GraphFile.is_tombstone,
            GraphFile.source_text,
        ),
    )


def _build_symbol_stmts(
    ws_id: int,
    dirty_paths: set[str],
    symbols: Sequence[SymbolRecordProto],
) -> tuple[list[object], int]:
    dedup = {sym.symbol_key: sym for sym in symbols if sym.file_path in dirty_paths}
    if not dedup:
        return [], 0
    rows: list[SymbolNode] = []
    for sym in dedup.values():
        meta_obj = symbol_meta_from_raw(dict(sym.metadata)) if sym.metadata else None
        s_line = max(1, sym.start_line)
        rows.append(
            SymbolNode(
                code_workspace_id=ws_id,
                file_path=sym.file_path,
                symbol_key=sym.symbol_key,
                node_kind_type_id=NodeKindType(int(sym.kind_id)),
                language_type_id=LanguageType(int(sym.language_id)),
                name=sym.name,
                qualified_name=sym.qualified_name,
                signature=sym.signature,
                start_line=s_line,
                end_line=max(s_line, sym.end_line),
                is_exported=sym.is_exported,
                metadata_json=meta_obj,
                cognitive_complexity=sym.cognitive_complexity,
                param_count=sym.param_count,
            )
        )
    stmts: list[object] = [
        insert_many(SymbolNode, rows[start : start + _CHUNK_SIZE]).on_conflict_do_update(
            SymbolNode.code_workspace_id,
            SymbolNode.symbol_key,
            update_cols=(
                SymbolNode.file_path,
                SymbolNode.node_kind_type_id,
                SymbolNode.language_type_id,
                SymbolNode.name,
                SymbolNode.qualified_name,
                SymbolNode.signature,
                SymbolNode.start_line,
                SymbolNode.end_line,
                SymbolNode.is_exported,
                SymbolNode.metadata_json,
                SymbolNode.cognitive_complexity,
                SymbolNode.param_count,
            ),
        )
        for start in range(0, len(rows), _CHUNK_SIZE)
    ]
    return stmts, len(rows)


def _build_edge_stmts(
    ws_id: int,
    dirty_paths: set[str],
    edges: Sequence[EdgeRecordProto],
) -> tuple[list[object], int]:
    rows = [
        SymbolEdge(
            code_workspace_id=ws_id,
            file_path=e.file_path,
            source_key=e.source_key,
            target_key=e.target_key,
            edge_kind_type_id=EdgeKindType(int(e.kind_id)),
            provenance_type_id=ProvenanceType(int(e.provenance_id)),
            line=max(0, e.line),
            confidence=max(0, min(100, e.confidence)),
            detail=e.detail,
        )
        for e in edges
        if e.file_path in dirty_paths
    ]
    stmts: list[object] = [
        insert_many(SymbolEdge, rows[start : start + _CHUNK_SIZE])
        for start in range(0, len(rows), _CHUNK_SIZE)
    ]
    return stmts, len(rows)


async def apply_writes(
    tx: Transaction,
    ws_id: int,
    batch: WriteBatch,
    *,
    existing_paths: frozenset[str] | None = None,
    commit: bool = False,
) -> tuple[int, int]:
    dirty_paths = {f.file_path for f in batch.upsert_files}
    raw_purge = set(batch.delete_files) | set(batch.tombstones) | dirty_paths
    purge = sorted(raw_purge & existing_paths) if existing_paths is not None else sorted(raw_purge)
    stmts: list[object] = []
    if purge:
        stmts.extend(_delete_stmts(ws_id, purge))
    stmts.extend(_build_file_upsert_stmts(ws_id, batch.upsert_files))
    tomb_stmt = _build_tombstone_stmt(ws_id, batch.tombstones)
    if tomb_stmt is not None:
        stmts.append(tomb_stmt)
    sym_stmts, sym_count = _build_symbol_stmts(ws_id, dirty_paths, batch.symbols)
    edge_stmts, edge_count = _build_edge_stmts(ws_id, dirty_paths, batch.edges)
    stmts.extend(sym_stmts)
    stmts.extend(edge_stmts)
    if stmts:
        async with tx.pipeline(commit=commit) as pipe:
            for stmt in stmts:
                pipe.add(stmt)  # ty: ignore[invalid-argument-type]
    return sym_count, edge_count


async def _load_ws_seed_symbols(
    pool: Pool,
    wid: int,
    *,
    skip_paths: set[str] | None = None,
) -> list[SeedSymbol]:
    rows = await pool.all(
        select(SymbolNode)
        .columns(
            SymbolNode.file_path,
            SymbolNode.symbol_key,
            SymbolNode.node_kind_type_id,
            SymbolNode.language_type_id,
            SymbolNode.name,
            SymbolNode.qualified_name,
            SymbolNode.metadata_json,
        )
        .where(SymbolNode.code_workspace_id == wid)
    )
    out: list[SeedSymbol] = []
    for row in rows:
        fp = str(row[0])
        if skip_paths is not None and fp in skip_paths:
            continue
        meta = symbol_meta_from_raw(row[6])
        out.append(
            SeedSymbol(
                file_path=fp,
                symbol_key=str(row[1]),
                kind_id=int(row[2]),
                language_id=int(row[3]),
                name=str(row[4]),
                qualified_name=str(row[5]),
                schema_name=meta.schema_name,
                is_abstract_table=meta.is_abstract_table,
            )
        )
    return out


async def _load_ws_files(
    pool: Pool, wid: int, *, live_only: bool
) -> list[tuple[str, str, int, int, int, bool]]:
    q = select(GraphFile).columns(
        GraphFile.file_path,
        GraphFile.content_hash,
        GraphFile.size_bytes,
        GraphFile.mtime_ns,
        GraphFile.language_type_id,
        GraphFile.is_tombstone,
    )
    pred = (
        (GraphFile.code_workspace_id == wid) & GraphFile.is_tombstone.is_false()
        if live_only
        else (GraphFile.code_workspace_id == wid)
    )
    return [
        (str(fp), str(h), int(sz), int(mt), int(lang), bool(tomb))
        for fp, h, sz, mt, lang, tomb in await pool.all(q.where(pred))
    ]


async def _merge_seed_files(
    pool: Pool,
    base_id: int | None,
    cur_id: int | None,
) -> tuple[dict[str, ExistingFileMeta], set[str]]:
    files: dict[str, ExistingFileMeta] = {}
    if base_id is not None:
        for fp, h, sz, mt, lang, _ in await _load_ws_files(pool, base_id, live_only=True):
            files[fp] = ExistingFileMeta(
                file_path=fp, content_hash=h, size_bytes=sz, mtime_ns=mt, language_id=lang
            )
    masked: set[str] = set()
    if cur_id is not None and cur_id != base_id:
        for fp, h, sz, mt, lang, tomb in await _load_ws_files(pool, cur_id, live_only=False):
            masked.add(fp)
            if tomb:
                files.pop(fp, None)
            else:
                files[fp] = ExistingFileMeta(
                    file_path=fp, content_hash=h, size_bytes=sz, mtime_ns=mt, language_id=lang
                )
    return files, masked


async def load_effective_seed(
    pool: Pool,
    *,
    repo_key: str,
    workspace: str,
) -> tuple[dict[str, ExistingFileMeta], tuple[SeedSymbol, ...]] | None:
    repo_row = await pool.one_or_none(
        select(CodeRepo).columns(CodeRepo.code_repo_id).where(CodeRepo.repo_key == repo_key)
    )
    if repo_row is None:
        return None
    ws_rows = await pool.all(
        select(CodeWorkspace)
        .columns(CodeWorkspace.code_workspace_id, CodeWorkspace.name, CodeWorkspace.is_base)
        .where(CodeWorkspace.code_repo_id == int(repo_row[0]))
    )
    base_id = next((int(r[0]) for r in ws_rows if r[2]), None)
    cur_id = next((int(r[0]) for r in ws_rows if str(r[1]) == workspace), None)
    if cur_id is None and base_id is None:
        return None
    files, masked = await _merge_seed_files(pool, base_id, cur_id)
    if not files:
        return None
    seeds: list[SeedSymbol] = []
    if base_id is not None:
        seeds.extend(await _load_ws_seed_symbols(pool, base_id, skip_paths=masked))
    if cur_id is not None and cur_id != base_id:
        seeds.extend(await _load_ws_seed_symbols(pool, cur_id))
    return files, tuple(seeds)
