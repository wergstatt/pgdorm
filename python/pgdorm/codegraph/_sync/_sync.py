"""Live PostgreSQL CodeGraph bootstrap, CoW base/overlay sync, and workspace management."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit, urlunsplit

from pgdorm.codegraph._extract import extract_incremental, extract_repository
from pgdorm.codegraph._schema import (
    BASE_WORKSPACE,
    CODEGRAPH_REGISTRY,
    CODEGRAPH_SCHEMA,
    CODEGRAPH_SCHEMA_VERSION,
    CodeRepo,
    CodeWorkspace,
    GraphFile,
)
from pgdorm.codegraph._sync._diff import (
    BaseDiff,
    DeltaBatch,
    EdgeRecordProto,
    ExtractionResultProto,
    FileRecordProto,
    OverlayDiff,
    SymbolRecordProto,
    SyncStats,
    compute_base_delta_diff,
    compute_base_diff,
    compute_overlay_delta_diff,
    compute_overlay_diff,
    detect_workspace_context,
    resolve_dsn,
)
from pgdorm.codegraph._sync._writes import (
    WriteBatch,
    apply_writes,
    delete_workspace_files,
    ensure_repo_and_workspace,
    load_effective_seed,
)
from pgdorm.migrate import (
    SchemaSnapshot,
    apply_ddl,
    diff_snapshots,
    snapshot_from_tables,
)
from pgdorm.query import delete, select
from pgdorm.runtime import Pool, PostgresError, Transaction

_delete_workspace_files = delete_workspace_files
_load_effective_seed = load_effective_seed


class _ScopeProto(Protocol):
    @property
    def repo_key(self) -> str: ...
    @property
    def workspace(self) -> str: ...


class _IncResultProto(Protocol):
    @property
    def present_paths(self) -> frozenset[str]: ...
    @property
    def changed_files(self) -> Sequence[FileRecordProto]: ...
    @property
    def symbols(self) -> Sequence[SymbolRecordProto]: ...
    @property
    def edges(self) -> Sequence[EdgeRecordProto]: ...


@dataclass(frozen=True, kw_only=True, slots=True)
class _SyncScope:
    repo_key: str
    workspace: str


async def ensure_database(dsn: str) -> bool:
    parsed = urlsplit(dsn)
    db_name = parsed.path.lstrip("/")
    if not db_name:
        raise ValueError("DSN is missing a database name")
    try:
        pool = await Pool.connect(dsn, max_size=1)
        await pool.close()
    except PostgresError as exc:
        if exc.sqlstate != "3D000":
            raise
    else:
        return False
    admin_dsn = urlunsplit((parsed.scheme, parsed.netloc, "/postgres", parsed.query, ""))
    admin = await Pool.connect(admin_dsn, max_size=1)
    try:
        await admin.create_database(db_name)
    finally:
        await admin.close()
    return True


async def _needs_schema_init(pool: Pool) -> tuple[bool, bool]:
    try:
        rows = await pool.all(select(CodeRepo).columns(CodeRepo.schema_version))
    except PostgresError:
        return True, False
    if any(int(r[0]) != CODEGRAPH_SCHEMA_VERSION for r in rows):
        return True, True
    return False, False


async def init_codegraph(pool: Pool, *, reset: bool = False) -> None:
    if reset:
        await pool.drop_schema(CODEGRAPH_SCHEMA, if_exists=True, cascade=True)
    else:
        need_init, drop_first = await _needs_schema_init(pool)
        if not need_init:
            return
        if drop_first:
            await pool.drop_schema(CODEGRAPH_SCHEMA, if_exists=True, cascade=True)
    target_snap = snapshot_from_tables(CODEGRAPH_REGISTRY, schema=CODEGRAPH_SCHEMA)
    ops = diff_snapshots(SchemaSnapshot(schema=CODEGRAPH_SCHEMA), target_snap)
    await apply_ddl(pool, *ops, schema=CODEGRAPH_SCHEMA)


async def drop_workspace(pool: Pool, *, repo_key: str, workspace: str) -> bool:
    if workspace == BASE_WORKSPACE:
        raise ValueError(f"Cannot drop base workspace {BASE_WORKSPACE!r}")
    row = await pool.one_or_none(
        select(CodeWorkspace)
        .columns(CodeWorkspace.code_workspace_id)
        .join(CodeRepo)
        .where((CodeRepo.repo_key == repo_key) & (CodeWorkspace.name == workspace))
    )
    if row is None:
        return False
    ws_id = int(row[0])
    await pool.execute(delete(CodeWorkspace).where(CodeWorkspace.code_workspace_id == ws_id))
    return True


async def _load_ws_and_base_rows(
    tx: Transaction,
    ws_id: int,
    base_ws_id: int | None,
    *,
    is_base: bool,
) -> tuple[list[tuple[str, str, bool]], dict[str, str]]:
    ws_q = (
        select(GraphFile)
        .columns(GraphFile.file_path, GraphFile.content_hash, GraphFile.is_tombstone)
        .where(GraphFile.code_workspace_id == ws_id)
    )
    if is_base or base_ws_id is None:
        rows = await tx.all(ws_q)
        return [(str(r[0]), str(r[1]), bool(r[2])) for r in rows], {}
    base_q = (
        select(GraphFile)
        .columns(GraphFile.file_path, GraphFile.content_hash)
        .where((GraphFile.code_workspace_id == base_ws_id) & GraphFile.is_tombstone.is_false())
    )
    async with tx.pipeline() as pipe:
        h_ws = pipe.add(ws_q)
        h_base = pipe.add(base_q)
    return (
        [(str(r[0]), str(r[1]), bool(r[2])) for r in h_ws.all()],
        {str(r[0]): str(r[1]) for r in h_base.all()},
    )


async def sync_extraction(
    pool: Pool,
    *,
    repo_key: str,
    root_path: str,
    workspace: str = BASE_WORKSPACE,
    result: ExtractionResultProto,
) -> SyncStats:
    async with pool.transaction() as tx:
        _, ws_id, base_ws_id, is_base = await ensure_repo_and_workspace(
            tx, repo_key=repo_key, root_path=root_path, workspace=workspace
        )
        ws_rows, base_hashes = await _load_ws_and_base_rows(tx, ws_id, base_ws_id, is_base=is_base)
        existing_paths = frozenset(fp for fp, _, _ in ws_rows)
        if is_base:
            existing = {fp: h for fp, h, tomb in ws_rows if not tomb}
            diff = compute_base_diff(existing, result.files)
            syms_n, edges_n = await apply_writes(
                tx,
                ws_id,
                WriteBatch(
                    upsert_files=diff.upsert_files,
                    tombstones=(),
                    delete_files=diff.delete_files,
                    symbols=result.symbols,
                    edges=result.edges,
                ),
                existing_paths=existing_paths,
                commit=True,
            )
            return SyncStats(
                workspace=workspace,
                is_base=True,
                files_upserted=len(diff.upsert_files),
                files_tombstoned=0,
                files_deleted=len(diff.delete_files),
                files_unchanged=diff.unchanged_count,
                symbols_written=syms_n,
                edges_written=edges_n,
            )
        ov_rows = {fp: (h, tomb) for fp, h, tomb in ws_rows}
        odiff = compute_overlay_diff(base_hashes, ov_rows, result.files)
        syms_n, edges_n = await apply_writes(
            tx,
            ws_id,
            WriteBatch(
                upsert_files=odiff.upsert_files,
                tombstones=odiff.tombstone_files,
                delete_files=odiff.delete_overlay_files,
                symbols=result.symbols,
                edges=result.edges,
            ),
            existing_paths=existing_paths,
            commit=True,
        )
        return SyncStats(
            workspace=workspace,
            is_base=False,
            files_upserted=len(odiff.upsert_files),
            files_tombstoned=len(odiff.tombstone_files),
            files_deleted=len(odiff.delete_overlay_files),
            files_unchanged=odiff.unchanged_count,
            symbols_written=syms_n,
            edges_written=edges_n,
        )


async def sync_delta_extraction(
    pool: Pool,
    *,
    scope: _ScopeProto,
    root_path: str,
    delta: DeltaBatch,
) -> SyncStats:
    repo_key = str(scope.repo_key)
    workspace = str(scope.workspace)
    async with pool.transaction() as tx:
        _, ws_id, base_ws_id, is_base = await ensure_repo_and_workspace(
            tx, repo_key=repo_key, root_path=root_path, workspace=workspace
        )
        ws_rows, base_hashes = await _load_ws_and_base_rows(tx, ws_id, base_ws_id, is_base=is_base)
        existing_paths = frozenset(fp for fp, _, _ in ws_rows)
        if is_base:
            existing = {fp: h for fp, h, tomb in ws_rows if not tomb}
            diff = compute_base_delta_diff(existing, delta.present_paths, delta.changed_files)
            syms_n, edges_n = await apply_writes(
                tx,
                ws_id,
                WriteBatch(
                    upsert_files=diff.upsert_files,
                    tombstones=(),
                    delete_files=diff.delete_files,
                    symbols=delta.symbols,
                    edges=delta.edges,
                ),
                existing_paths=existing_paths,
                commit=True,
            )
            return SyncStats(
                workspace=workspace,
                is_base=True,
                files_upserted=len(diff.upsert_files),
                files_tombstoned=0,
                files_deleted=len(diff.delete_files),
                files_unchanged=diff.unchanged_count,
                symbols_written=syms_n,
                edges_written=edges_n,
            )
        ov_rows = {fp: (h, tomb) for fp, h, tomb in ws_rows}
        odiff = compute_overlay_delta_diff(
            base_hashes, ov_rows, delta.present_paths, delta.changed_files
        )
        syms_n, edges_n = await apply_writes(
            tx,
            ws_id,
            WriteBatch(
                upsert_files=odiff.upsert_files,
                tombstones=odiff.tombstone_files,
                delete_files=odiff.delete_overlay_files,
                symbols=delta.symbols,
                edges=delta.edges,
            ),
            existing_paths=existing_paths,
            commit=True,
        )
        return SyncStats(
            workspace=workspace,
            is_base=False,
            files_upserted=len(odiff.upsert_files),
            files_tombstoned=len(odiff.tombstone_files),
            files_deleted=len(odiff.delete_overlay_files),
            files_unchanged=odiff.unchanged_count,
            symbols_written=syms_n,
            edges_written=edges_n,
        )


def _resolve_root(root: Path) -> Path:
    return Path(root).resolve()


async def sync_workspace(
    pool: Pool,
    root: Path,
    *,
    repo_key: str | None = None,
    workspace: str | None = None,
    paths: Sequence[str] | None = None,
    incremental_extractor: Callable[..., _IncResultProto] | None = None,
) -> SyncStats:
    resolved = _resolve_root(root)
    det_repo, det_ws = detect_workspace_context(resolved)
    eff_repo = repo_key or det_repo
    eff_ws = workspace or det_ws

    if paths is None:
        seed = await load_effective_seed(pool, repo_key=eff_repo, workspace=eff_ws)
        if seed is not None:
            existing_files, seed_syms = seed
            inc_fn = incremental_extractor or extract_incremental
            inc_res = inc_fn(
                resolved, existing_files=existing_files, seed_symbols=seed_syms, paths=paths
            )
            delta = DeltaBatch(
                present_paths=inc_res.present_paths,
                changed_files=tuple(inc_res.changed_files),
                symbols=tuple(inc_res.symbols),
                edges=tuple(inc_res.edges),
            )
            return await sync_delta_extraction(
                pool,
                scope=_SyncScope(repo_key=eff_repo, workspace=eff_ws),
                root_path=str(resolved),
                delta=delta,
            )

    full = extract_repository(resolved, paths=paths)
    return await sync_extraction(
        pool, repo_key=eff_repo, root_path=str(resolved), workspace=eff_ws, result=full
    )


__all__ = [
    "BaseDiff",
    "DeltaBatch",
    "EdgeRecordProto",
    "ExtractionResultProto",
    "FileRecordProto",
    "OverlayDiff",
    "SymbolRecordProto",
    "SyncStats",
    "compute_base_delta_diff",
    "compute_base_diff",
    "compute_overlay_delta_diff",
    "compute_overlay_diff",
    "detect_workspace_context",
    "drop_workspace",
    "ensure_database",
    "init_codegraph",
    "load_effective_seed",
    "resolve_dsn",
    "sync_delta_extraction",
    "sync_extraction",
    "sync_workspace",
]
