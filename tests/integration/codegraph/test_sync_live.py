import importlib
import uuid
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import pytest

import pgdorm as pgd
import pgdorm.codegraph as cg
import pgdorm.migrate as pgdm
from pgdorm.testing import PgContainerInfo, TestDB
from tests.integration.codegraph._helpers import _EdgeRec, _Extraction, _FileRec, _SymbolRec
from tests.test_support.dorm import DORM_CORE_TABLES

_schema: Any = importlib.import_module("pgdorm.codegraph._schema")
_sync: Any = importlib.import_module("pgdorm.codegraph._sync")

pytestmark = pytest.mark.integration


def _replace_db(dsn: str, db_name: str) -> str:
    parsed = urlsplit(dsn)
    return urlunsplit((parsed.scheme, parsed.netloc, f"/{db_name}", parsed.query, parsed.fragment))


def _base_extraction() -> _Extraction:
    return _Extraction(
        files=(
            _FileRec(file_path="a.py", content_hash="ha1", source_text="def a(): b()\n"),
            _FileRec(file_path="b.py", content_hash="hb1", source_text="def b(): pass\n"),
        ),
        symbols=(
            _SymbolRec(file_path="a.py", symbol_key="a.py::a", name="a", qualified_name="a.a"),
            _SymbolRec(file_path="b.py", symbol_key="b.py::b", name="b", qualified_name="b.b"),
        ),
        edges=(_EdgeRec(file_path="a.py", source_key="a.py::a", target_key="b.py::b"),),
    )


async def _workspace_file_state(pool: pgd.Pool, ws_name: str) -> dict[str, tuple[str, bool]]:
    rows = await pool.all(
        pgd.select(cg.GraphFile)
        .columns(cg.GraphFile.file_path, cg.GraphFile.content_hash, cg.GraphFile.is_tombstone)
        .join(cg.CodeWorkspace)
        .where(cg.CodeWorkspace.name == ws_name)
    )
    return {str(r[0]): (str(r[1]), bool(r[2])) for r in rows}


async def test_ensure_database_creates_missing_db_and_validates_dsn(
    pg_info: PgContainerInfo,
    admin_pool: pgd.Pool,
) -> None:
    db_name = f"cg_boot_{uuid.uuid4().hex[:10]}"
    base_dsn = pg_info.admin_dsn or pg_info.dsn
    target_dsn = _replace_db(base_dsn, db_name)
    try:
        assert await _sync.ensure_database(target_dsn) is True
        assert await _sync.ensure_database(target_dsn) is False
    finally:
        await admin_pool.drop_database(db_name, if_exists=True, force=True)

    missing_db_dsn = _replace_db(base_dsn, "")
    with pytest.raises(ValueError, match="missing a database name"):
        await _sync.ensure_database(missing_db_dsn)

    bad_user_parsed = urlsplit(base_dsn)
    bad_auth_netloc = f"no_such_user:wrong@{bad_user_parsed.hostname}:{bad_user_parsed.port}"
    bad_auth_dsn = urlunsplit(
        (bad_user_parsed.scheme, bad_auth_netloc, "/postgres", bad_user_parsed.query, "")
    )
    with pytest.raises(pgd.PostgresError) as exc_info:
        await _sync.ensure_database(bad_auth_dsn)
    assert exc_info.value.sqlstate != "3D000"


async def test_init_codegraph_idempotent_reset_and_version_mismatch(pg_db: TestDB) -> None:
    pool = pg_db
    await cg.init_codegraph(pool)
    await cg.sync_extraction(
        pool,
        repo_key="r",
        root_path="/repo",
        workspace="main",
        result=_base_extraction(),
    )
    # Repeat init is a no-op and preserves data.
    await cg.init_codegraph(pool)
    assert len(await pool.all(pgd.select(cg.GraphFile))) == 2

    # Version mismatch triggers clean rebuild.
    await pool.execute(
        pgd.update(cg.CodeRepo)
        .set(schema_version=_schema.CODEGRAPH_SCHEMA_VERSION + 1)
        .where(cg.CodeRepo.repo_key == "r")
    )
    await cg.init_codegraph(pool)
    assert await pool.all(pgd.select(cg.GraphFile)) == []

    # Explicit reset=True rebuilds cleanly.
    await cg.sync_extraction(
        pool,
        repo_key="r",
        root_path="/repo",
        workspace="main",
        result=_base_extraction(),
    )
    await cg.init_codegraph(pool, reset=True)
    assert await pool.all(pgd.select(cg.GraphFile)) == []


async def test_sync_extraction_main_incremental_and_cow_overlay(pg_db: TestDB) -> None:
    pool = pg_db
    await cg.init_codegraph(pool)

    # Secondary workspace synced before main exists works cleanly.
    pre_stats = await cg.sync_extraction(
        pool,
        repo_key="r",
        root_path="/repo",
        workspace="pre",
        result=_Extraction(
            files=(_FileRec(file_path="only.py", content_hash="ho1"),),
            symbols=(
                _SymbolRec(
                    file_path="only.py",
                    symbol_key="only.py::o",
                    name="o",
                    qualified_name="only.o",
                ),
            ),
            edges=(),
        ),
    )
    assert pre_stats.is_base is False
    assert pre_stats.files_upserted == 1

    # Initial main sync with duplicate symbol_key verifies intra-batch dedup.
    base = _base_extraction()
    dup_base = _Extraction(
        files=base.files,
        symbols=(*base.symbols, base.symbols[0]),
        edges=base.edges,
    )
    s1 = await cg.sync_extraction(
        pool, repo_key="r", root_path="/repo", workspace="main", result=dup_base
    )
    assert s1.is_base is True
    assert s1.files_upserted == 2
    assert s1.symbols_written == 2
    assert s1.edges_written == 1

    # Unchanged main re-sync does zero writes.
    s2 = await cg.sync_extraction(
        pool, repo_key="r", root_path="/repo", workspace="main", result=base
    )
    assert s2.files_upserted == 0
    assert s2.files_deleted == 0
    assert s2.files_unchanged == 2

    # Secondary workspace modifies a.py, deletes b.py (tombstone), adds c.py.
    feat_v1 = _Extraction(
        files=(
            _FileRec(file_path="a.py", content_hash="ha2"),
            _FileRec(file_path="c.py", content_hash="hc1"),
        ),
        symbols=(
            _SymbolRec(file_path="a.py", symbol_key="a.py::a", name="a", qualified_name="a.a"),
            _SymbolRec(file_path="c.py", symbol_key="c.py::c", name="c", qualified_name="c.c"),
        ),
        edges=(_EdgeRec(file_path="a.py", source_key="a.py::a", target_key="c.py::c"),),
    )
    f1 = await cg.sync_extraction(
        pool, repo_key="r", root_path="/repo", workspace="feat", result=feat_v1
    )
    assert f1.files_upserted == 2
    assert f1.files_tombstoned == 1
    assert await _workspace_file_state(pool, "feat") == {
        "a.py": ("ha2", False),
        "c.py": ("hc1", False),
        "b.py": ("", True),
    }

    # Revert a.py back to main hash and drop workspace-only c.py -> overlay shrinks.
    feat_v2 = _Extraction(
        files=(_FileRec(file_path="a.py", content_hash="ha1"),),
        symbols=(),
        edges=(),
    )
    f2 = await cg.sync_extraction(
        pool, repo_key="r", root_path="/repo", workspace="feat", result=feat_v2
    )
    assert f2.files_deleted == 2
    assert f2.files_unchanged == 1
    assert await _workspace_file_state(pool, "feat") == {"b.py": ("", True)}

    # Delete b.py from main -> main drops its file, symbols, and edges.
    main_v2 = _Extraction(
        files=(base.files[0],),
        symbols=(base.symbols[0],),
        edges=(),
    )
    s3 = await cg.sync_extraction(
        pool, repo_key="r", root_path="/repo", workspace="main", result=main_v2
    )
    assert s3.files_deleted == 1
    assert s3.files_unchanged == 1
    assert await _workspace_file_state(pool, "main") == {"a.py": ("ha1", False)}


async def test_codegraph_coexists_with_migration_app_zero_drift(pg_db: TestDB) -> None:
    pool = pg_db
    await cg.init_codegraph(pool)
    await cg.sync_extraction(
        pool,
        repo_key="r",
        root_path="/repo",
        workspace="main",
        result=_base_extraction(),
    )

    dorm_tables = tuple(
        t for t in DORM_CORE_TABLES if not t.__pg_read_only__ and t.__pg_temp_mode__ is None
    )
    dorm_schemas = tuple(sorted({t.__pg_schema__ for t in dorm_tables if t.__pg_schema__}))
    app = pgdm.MigrationApp(schemas=dorm_schemas, tables=dorm_tables)
    await app.sync(pool, title="initial dorm")
    drift = await app.check_drift(pool)
    assert drift.in_sync is True


async def test_sync_conflict_update_and_absent_delete_live(pg_db: TestDB) -> None:
    pool = pg_db
    await cg.init_codegraph(pool)
    await cg.sync_extraction(
        pool,
        repo_key="r",
        root_path="/repo",
        workspace="main",
        result=_base_extraction(),
    )

    # Re-emitting an existing symbol_key from another changed file hits ON CONFLICT DO UPDATE.
    stats = await _sync.sync_delta_extraction(
        pool,
        scope=cg.WorkspaceScope(repo_key="r", workspace="main"),
        root_path="/repo",
        delta=_sync.DeltaBatch(
            present_paths=frozenset({"a.py", "b.py"}),
            changed_files=(_FileRec(file_path="b.py", content_hash="hb2"),),
            symbols=(
                _SymbolRec(
                    file_path="b.py",
                    symbol_key="a.py::a",
                    name="a",
                    qualified_name="b.a",
                ),
            ),
            edges=(),
        ),
    )
    assert stats.symbols_written == 1
    owner_row = await pool.one(
        pgd.select(cg.SymbolNode)
        .columns(cg.SymbolNode.file_path, cg.SymbolNode.qualified_name)
        .where(cg.SymbolNode.symbol_key == "a.py::a")
    )
    assert tuple(owner_row) == ("b.py", "b.a")

    # Deleting a path absent from graph_file hits zero-row DELETE cleanly.
    writes_mod: Any = importlib.import_module("pgdorm.codegraph._sync._writes")
    async with pool.transaction() as tx:
        ws_id = int(
            (
                await tx.one(
                    pgd.select(cg.CodeWorkspace)
                    .columns(cg.CodeWorkspace.code_workspace_id)
                    .where(cg.CodeWorkspace.name == "main")
                )
            )[0]
        )
        await writes_mod.delete_workspace_files(tx, ws_id, ())
        await writes_mod.delete_workspace_files(tx, ws_id, ("absent.py",))


async def test_schema_v4_constraints_sparse_jsonb_and_virtual_columns_live(pg_db: TestDB) -> None:
    pool = pg_db
    await cg.init_codegraph(pool)
    await cg.sync_extraction(
        pool,
        repo_key="r",
        root_path="/repo",
        workspace="main",
        result=_base_extraction(),
    )

    # Default symbol rows leave sparse metadata_json NULL, and PG 18 virtual line_span computes.
    node_row = await pool.one(
        pgd.select(cg.SymbolNode)
        .columns(cg.SymbolNode.metadata_json, cg.SymbolNode.line_span)
        .where(cg.SymbolNode.symbol_key == "a.py::a")
    )
    assert node_row[0] is None
    assert int(node_row[1]) == 5

    # PG 18 virtual total_ms on durable QueryLog computes sync_ms + query_ms.
    await pool.execute(
        pgd.insert(cg.QueryLog).values(
            cg.QueryLog(
                repo_key="r",
                workspace="main",
                surface="mcp",
                tool_name="pgdorm_cg_explore",
                sync_ms=4,
                query_ms=13,
            )
        )
    )
    log_row = await pool.one(
        pgd.select(cg.QueryLog).columns(cg.QueryLog.total_ms).where(cg.QueryLog.repo_key == "r")
    )
    assert int(log_row[0]) == 17

    # Partial unique index enforces at most one base workspace per repository.
    repo_id = int(
        (
            await pool.one(
                pgd.select(cg.CodeRepo)
                .columns(cg.CodeRepo.code_repo_id)
                .where(cg.CodeRepo.repo_key == "r")
            )
        )[0]
    )
    with pytest.raises(pgd.UniqueViolationError):
        await pool.execute(
            pgd.insert(cg.CodeWorkspace).values(
                cg.CodeWorkspace(code_repo_id=repo_id, name="second_base", is_base=True)
            )
        )

    # Declarative CHECK constraints reject invalid rows across all 6 entity tables.
    ws_id = int(
        (
            await pool.one(
                pgd.select(cg.CodeWorkspace)
                .columns(cg.CodeWorkspace.code_workspace_id)
                .where(cg.CodeWorkspace.name == "main")
            )
        )[0]
    )

    def _gf(**kw: Any) -> cg.GraphFile:
        base: dict[str, Any] = {
            "code_workspace_id": ws_id,
            "language_type_id": cg.LanguageType.PYTHON,
            "size_bytes": 1,
            "mtime_ns": 1,
            "is_tombstone": False,
            "file_path": "ok_gf.py",
            "content_hash": "h",
            "source_text": "",
        }
        return cg.GraphFile(**(base | kw))

    def _sn(**kw: Any) -> cg.SymbolNode:
        base: dict[str, Any] = {
            "code_workspace_id": ws_id,
            "node_kind_type_id": cg.NodeKindType.FUNCTION,
            "language_type_id": cg.LanguageType.PYTHON,
            "start_line": 1,
            "end_line": 2,
            "file_path": "ok.py",
            "symbol_key": "ok.py::fn",
            "name": "fn",
            "qualified_name": "ok.fn",
        }
        return cg.SymbolNode(**(base | kw))

    def _se(**kw: Any) -> cg.SymbolEdge:
        base: dict[str, Any] = {
            "code_workspace_id": ws_id,
            "edge_kind_type_id": cg.EdgeKindType.CALLS,
            "provenance_type_id": cg.ProvenanceType.AST,
            "line": 1,
            "confidence": 100,
            "file_path": "a.py",
            "source_key": "a.py::a",
            "target_key": "b.py::b",
        }
        return cg.SymbolEdge(**(base | kw))

    def _ql(**kw: Any) -> cg.QueryLog:
        base: dict[str, Any] = {
            "repo_key": "r",
            "workspace": "main",
            "surface": "mcp",
            "tool_name": "t",
        }
        return cg.QueryLog(**(base | kw))

    invalid_rows: tuple[tuple[type[pgd.Table], pgd.Table], ...] = (
        (cg.CodeRepo, cg.CodeRepo(repo_key="", root_path="/x")),
        (cg.CodeRepo, cg.CodeRepo(repo_key="bad_ver", root_path="/x", schema_version=0)),
        (cg.CodeWorkspace, cg.CodeWorkspace(code_repo_id=repo_id, name="")),
        (cg.GraphFile, _gf(file_path="")),
        (cg.GraphFile, _gf(file_path="gf_neg_sz.py", size_bytes=-1)),
        (cg.GraphFile, _gf(file_path="gf_neg_mt.py", mtime_ns=-1)),
        (cg.GraphFile, _gf(file_path="gf_tomb.py", is_tombstone=True, source_text="bad")),
        (cg.SymbolNode, _sn(file_path="", symbol_key="sn1")),
        (cg.SymbolNode, _sn(symbol_key="")),
        (cg.SymbolNode, _sn(symbol_key="sn3", name="")),
        (cg.SymbolNode, _sn(symbol_key="sn4", start_line=0, end_line=1)),
        (cg.SymbolNode, _sn(symbol_key="sn5", start_line=10, end_line=5)),
        (cg.SymbolNode, _sn(symbol_key="sn6", cognitive_complexity=-1)),
        (cg.SymbolNode, _sn(symbol_key="sn7", param_count=-1)),
        (cg.SymbolNode, _sn(symbol_key="sn8", hotspot_score=-1)),
        (cg.SymbolEdge, _se(file_path="")),
        (cg.SymbolEdge, _se(source_key="")),
        (cg.SymbolEdge, _se(target_key="")),
        (cg.SymbolEdge, _se(line=-1)),
        (cg.SymbolEdge, _se(confidence=101)),
        (cg.QueryLog, _ql(repo_key="")),
        (cg.QueryLog, _ql(surface="web")),
        (cg.QueryLog, _ql(sync_ms=-1)),
        (cg.QueryLog, _ql(query_ms=-1)),
        (cg.QueryLog, _ql(files_synced=-1)),
        (cg.QueryLog, _ql(result_count=-1)),
    )
    for tbl_cls, bad_row in invalid_rows:
        with pytest.raises(pgd.CheckViolationError):
            await pool.execute(pgd.insert(tbl_cls).values(bad_row))


async def test_base_tombstone_row_filtered_by_overlay_and_seed(pg_db: TestDB) -> None:
    pool = pg_db
    await cg.init_codegraph(pool)
    await cg.sync_extraction(
        pool, repo_key="r", root_path="/repo", workspace="main", result=_base_extraction()
    )
    (main_ws_id,) = await pool.one(
        pgd.select(cg.CodeWorkspace)
        .columns(cg.CodeWorkspace.code_workspace_id)
        .where(cg.CodeWorkspace.name == "main")
    )
    await pool.execute(
        pgd.insert(cg.GraphFile).values(
            cg.GraphFile(
                code_workspace_id=int(main_ws_id),
                file_path="__tomb__.py",
                language_type_id=cg.LanguageType.PYTHON,
                content_hash="",
                size_bytes=0,
                mtime_ns=0,
                is_tombstone=True,
                source_text="",
            )
        )
    )
    await cg.sync_extraction(
        pool, repo_key="r", root_path="/repo", workspace="feat-tomb", result=_base_extraction()
    )
    sync_mod: Any = importlib.import_module("pgdorm.codegraph._sync._sync")
    seed = await sync_mod.load_effective_seed(pool, repo_key="r", workspace="feat-tomb")
    assert seed is not None
    assert "__tomb__.py" not in seed[0]
    await pool.execute(
        pgd.insert(cg.SymbolNode).values(
            cg.SymbolNode(
                code_workspace_id=int(main_ws_id),
                file_path="a.py",
                symbol_key="py:a.py:null_cc",
                node_kind_type_id=cg.NodeKindType.FUNCTION,
                language_type_id=cg.LanguageType.PYTHON,
                name="null_cc",
                qualified_name="a.null_cc",
                start_line=1,
                end_line=2,
                cognitive_complexity=None,
            )
        )
    )
    assert await cg.ingest_churn_hotspots(pool, {"a.py": 3}, repo_key="r") >= 1
