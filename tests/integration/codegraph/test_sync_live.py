import importlib
import uuid
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import pytest

import pgdorm as pg
import pgdorm.codegraph as cg
import pgdorm.migrate as pgm
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.dorm import DORM_CORE_TABLES

pytestmark = pytest.mark.integration


@dataclass(frozen=True, kw_only=True, slots=True)
class _FileRec:
    file_path: str
    language_id: int = int(cg.LanguageType.PYTHON)
    content_hash: str
    size_bytes: int = 12
    mtime_ns: int = 100
    source_text: str = "def f(): pass\n"


@dataclass(frozen=True, kw_only=True, slots=True)
class _SymbolRec:
    file_path: str
    symbol_key: str
    kind_id: int = int(cg.NodeKindType.FUNCTION)
    language_id: int = int(cg.LanguageType.PYTHON)
    name: str
    qualified_name: str
    signature: str = "() -> None"
    start_line: int = 1
    end_line: int = 2
    is_exported: bool = True
    metadata: tuple[tuple[str, str | int | bool], ...] = ()
    cognitive_complexity: int | None = None
    param_count: int | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class _EdgeRec:
    file_path: str
    source_key: str
    target_key: str
    kind_id: int = int(cg.EdgeKindType.CALLS)
    provenance_id: int = int(cg.ProvenanceType.AST)
    line: int = 1
    confidence: int = 100
    detail: str = ""


@dataclass(frozen=True, kw_only=True, slots=True)
class _Extraction:
    files: tuple[_FileRec, ...]
    symbols: tuple[_SymbolRec, ...]
    edges: tuple[_EdgeRec, ...]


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


async def _workspace_file_state(pool: pg.Pool, ws_name: str) -> dict[str, tuple[str, bool]]:
    rows = await pool.all(
        pg.select(cg.GraphFile)
        .columns(cg.GraphFile.file_path, cg.GraphFile.content_hash, cg.GraphFile.is_tombstone)
        .join(cg.CodeWorkspace)
        .where(cg.CodeWorkspace.name == ws_name)
    )
    return {str(r[0]): (str(r[1]), bool(r[2])) for r in rows}


async def test_ensure_database_creates_missing_db_and_validates_dsn(
    pg_info: PgContainerInfo,
    admin_pool: pg.Pool,
) -> None:
    db_name = f"cg_boot_{uuid.uuid4().hex[:10]}"
    base_dsn = pg_info.admin_dsn or pg_info.dsn
    target_dsn = _replace_db(base_dsn, db_name)
    try:
        assert await cg.ensure_database(target_dsn) is True
        assert await cg.ensure_database(target_dsn) is False
    finally:
        await admin_pool.drop_database(db_name, if_exists=True, force=True)

    missing_db_dsn = _replace_db(base_dsn, "")
    with pytest.raises(ValueError, match="missing a database name"):
        await cg.ensure_database(missing_db_dsn)

    bad_user_parsed = urlsplit(base_dsn)
    bad_auth_netloc = f"no_such_user:wrong@{bad_user_parsed.hostname}:{bad_user_parsed.port}"
    bad_auth_dsn = urlunsplit(
        (bad_user_parsed.scheme, bad_auth_netloc, "/postgres", bad_user_parsed.query, "")
    )
    with pytest.raises(pg.PostgresError) as exc_info:
        await cg.ensure_database(bad_auth_dsn)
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
    assert len(await pool.all(pg.select(cg.GraphFile))) == 2

    # Version mismatch triggers clean rebuild.
    await pool.execute(
        pg.update(cg.CodeRepo)
        .set(schema_version=cg.CODEGRAPH_SCHEMA_VERSION + 1)
        .where(cg.CodeRepo.repo_key == "r")
    )
    await cg.init_codegraph(pool)
    assert await pool.all(pg.select(cg.GraphFile)) == []

    # Explicit reset=True rebuilds cleanly.
    await cg.sync_extraction(
        pool,
        repo_key="r",
        root_path="/repo",
        workspace="main",
        result=_base_extraction(),
    )
    await cg.init_codegraph(pool, reset=True)
    assert await pool.all(pg.select(cg.GraphFile)) == []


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
    app = pgm.MigrationApp(schemas=dorm_schemas, tables=dorm_tables)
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
    stats = await cg.sync_delta_extraction(
        pool,
        scope=cg.WorkspaceScope(repo_key="r", workspace="main"),
        root_path="/repo",
        delta=cg.DeltaBatch(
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
        pg.select(cg.SymbolNode)
        .columns(cg.SymbolNode.file_path, cg.SymbolNode.qualified_name)
        .where(cg.SymbolNode.symbol_key == "a.py::a")
    )
    assert tuple(owner_row) == ("b.py", "b.a")

    # Deleting a path absent from graph_file hits zero-row DELETE cleanly.
    sync_mod: Any = importlib.import_module("pgdorm.codegraph._sync._sync")
    async with pool.transaction() as tx:
        ws_id = int(
            (
                await tx.one(
                    pg.select(cg.CodeWorkspace)
                    .columns(cg.CodeWorkspace.code_workspace_id)
                    .where(cg.CodeWorkspace.name == "main")
                )
            )[0]
        )
        await sync_mod._delete_workspace_files(tx, ws_id, ("absent.py",))
