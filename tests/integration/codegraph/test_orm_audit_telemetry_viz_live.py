"""Live PG integration tests for ORM schema/column graph, FTS, telemetry, audit, viz, CLI & MCP."""

import importlib
import io
import json
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

import pgdorm as pgd
import pgdorm.codegraph as cg
from pgdorm.testing import TestDB

_cli: Any = importlib.import_module("pgdorm.codegraph._cli._app")
_mcp: Any = importlib.import_module("pgdorm.codegraph._cli._mcp")
_viz: Any = importlib.import_module("pgdorm.codegraph._query._viz")

pytestmark = pytest.mark.integration


def _write_rich_dorm_repo(root: Path) -> None:
    (root / "pyproject.toml").write_text(
        '[tool.hatch.build.targets.wheel]\npackages = ["python/dorm"]\n', encoding="utf-8"
    )
    app = root / "python" / "dorm"
    migs = app / "migrations"
    migs.mkdir(parents=True)
    (app / "__init__.py").write_text("from .models import Guest, Room, Stay\n", encoding="utf-8")
    (app / "models.py").write_text(
        "import pgdorm as pgd\n"
        "from pgdorm.enums import OnDelete\n\n"
        'class RoomKind(pgd.TypeTable, schema="dorm"):\n'
        "    STANDARD = 1\n"
        "    SUITE = 2\n\n"
        'class Room(pgd.Table, schema="dorm", read_only=True):\n'
        "    room_id: pgd.Col[int] = pgd.pk()\n"
        "    room_code: pgd.Col[str] = pgd.col(unique=True, immutable=True)\n"
        "    RAW_CONST = 1\n\n"
        'class Guest(pgd.Table, schema="dorm"):\n'
        "    guest_id: pgd.Col[int] = pgd.pk()\n"
        "    full_name: pgd.Col[str] = pgd.col()\n"
        "    unused_note: pgd.Col[str | None] = pgd.col(default=None)\n\n"
        'class Stay(pgd.Table, schema="dorm"):\n'
        "    stay_id: pgd.Col[int] = pgd.pk()\n"
        "    guest_id: pgd.Col[int] = pgd.fk(Guest, on_delete=OnDelete.CASCADE)\n"
        "    room_id: pgd.Col[int] = pgd.logical_fk(Room, reason='sharded rooms')\n\n"
        "    @classmethod\n"
        "    def __constraints__(cls):\n"
        "        return (pgd.Unique(cls.guest_id, cls.room_id, name='uq_stay_pair'),)\n\n"
        "DORM_REG = pgd.Registry(RoomKind, Room, Guest, Stay)\n",
        encoding="utf-8",
    )
    (app / "service.py").write_text(
        "import pgdorm as pgd\n"
        "from dorm.models import Guest, Room, Stay\n"
        "from dorm.helper import ping_helper\n\n"
        '@app.get("/guests")\n'
        "async def list_guests(pool):\n"
        "    q = (\n"
        "        pgd.select(Guest)\n"
        "        .join(Stay)\n"
        "        .columns(Guest.full_name, Stay.room_id)\n"
        "        .allow_seq_scan(reason='small roster')\n"
        "    )\n"
        "    ping_helper()\n"
        "    return await pool.all(q)\n\n"
        "async def book_stay_tx(pool):\n"
        "    async with pool.transaction() as tx:\n"
        "        if pool:\n"
        "            await tx.execute(pgd.insert(Stay(guest_id=1, room_id=2)))\n\n"
        "async def quick_insert_guest(pool):\n"
        "    if pool:\n"
        "        await pool.execute(pgd.insert(Guest(full_name='Dumbo')))\n"
        "        await pool.execute(pgd.insert(Guest(full_name='Babar')))\n\n"
        "TOP_QUERY = pgd.select(Guest)\n",
        encoding="utf-8",
    )
    (app / "helper.py").write_text(
        "from dorm.service import list_guests\n\ndef ping_helper():\n    return list_guests\n",
        encoding="utf-8",
    )
    alpha = app / "alpha"
    beta = app / "beta"
    alpha.mkdir()
    beta.mkdir()
    (alpha / "a.py").write_text(
        "from dorm.beta.b import run_b\n\n"
        "def run_a(x):\n"
        "    if x:\n"
        "        return run_b(x)\n"
        "    return 0\n",
        encoding="utf-8",
    )
    (beta / "b.py").write_text(
        "from dorm.alpha.a import run_a\n\ndef run_b(x):\n    return run_a(x)\n",
        encoding="utf-8",
    )
    (migs / "m0001_init.py").write_text(
        "import pgdorm.migrate as pgdm\n\n"
        "def up():\n"
        "    return [\n"
        "        pgdm.CreateTable(schema='dorm', table='guest'),\n"
        "        pgdm.AddColumn(schema='dorm', table='stay', column='room_id'),\n"
        "    ]\n",
        encoding="utf-8",
    )
    tests_dir = root / "tests" / "unit"
    tests_dir.mkdir(parents=True)
    (tests_dir / "test_service.py").write_text(
        "from dorm.service import list_guests\n\ndef test_guests():\n    return list_guests\n",
        encoding="utf-8",
    )


def _sample_cov_payload(root: Path) -> dict[str, object]:
    svc = str((root / "python" / "dorm" / "service.py").resolve())
    return {
        "schema_version": 1,
        "root": str(root.resolve()),
        "queries": [
            {
                "shape_hash": "aabbccddeeff0011",
                "sql": (
                    'SELECT full_name FROM "dorm"."guest" '
                    'JOIN "dorm"."stay" ON true JOIN "dorm"."ghost_tbl" ON true'
                ),
                "op_tag": "select",
                "total_count": 2,
                "covered_count": 1,
                "executions": 4,
                "callsites": [
                    {"file": svc, "line": 7, "function": "list_guests"},
                    {"file": svc, "line": 7, "function": "list_guests"},
                    {"file": svc, "line": 999, "function": "missing_span"},
                ],
            },
            {
                "shape_hash": "1122334455667788",
                "sql": 'INSERT INTO "dorm"."stay" (guest_id, room_id) VALUES ($1, $2)',
                "op_tag": "insert",
                "total_count": 1,
                "covered_count": 1,
                "executions": 2,
                "callsites": [{"file": svc, "line": 18, "function": "book_stay_tx"}],
            },
            "ignored-non-mapping",
            {"shape_hash": ""},
        ],
    }


def _make_exec_shim(bin_dir: Path, name: str, body: str) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    p = bin_dir / name
    p.write_text(f"#!{sys.executable}\n{body}\n", encoding="utf-8")
    p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


async def test_hybrid_fts_telemetry_schema_audit_and_viz_live(
    pg_db: TestDB,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool = pg_db
    repo = tmp_path / "dorm_repo"
    repo.mkdir()
    _write_rich_dorm_repo(repo)
    await cg.init_codegraph(pool)

    # Unindexed checks first.
    dorm_scope = cg.WorkspaceScope(repo_key="dorm")
    un_sch = await cg.inspect_schema(pool, repo_key="dorm")
    assert un_sch.indexed is False
    un_aud = await cg.audit_codegraph(pool, repo_key="dorm")
    assert un_aud.indexed is False
    un_viz = await cg.render_codegraph_viz(
        pool, scope=dorm_scope, options=cg.VizOptions(mode="dataflow")
    )
    assert 'digraph "dataflow:dorm"' in un_viz
    un_sch_viz = await cg.render_codegraph_viz(
        pool, scope=dorm_scope, options=cg.VizOptions(mode="schema")
    )
    assert 'digraph "schema:dorm"' in un_sch_viz
    un_layers = await cg.render_codegraph_viz(
        pool, scope=dorm_scope, options=cg.VizOptions(mode="layers")
    )
    assert 'digraph "layers:dorm"' in un_layers
    un_imp = await cg.render_codegraph_viz(
        pool, scope=dorm_scope, options=cg.VizOptions(mode="impact", target="Missing")
    )
    assert 'digraph "impact:Missing"' in un_imp
    assert (
        await cg.ingest_sql_coverage(pool, {"queries": []}, repo_key="dorm")
    ).sql_shapes_upserted == 0
    assert await cg.ingest_churn_hotspots(pool, {"a.py": 2}, repo_key="dorm") == 0

    stats = await cg.sync_workspace(pool, repo, repo_key="dorm", workspace="main")
    assert stats.files_upserted == 8

    # Exercise ALL OR-branches of hybrid FTS search for 100% SQL AST branch coverage:
    # 1. FTS ts_match hit ("list_guests")
    m_fts, _ = await cg.search_symbols(pool, "list_guests", repo_key="dorm")
    assert any(m.name == "list_guests" for m in m_fts)
    # 2. Substring in name NOT matched by whole-token FTS ("uest")
    m_name, _ = await cg.search_symbols(pool, "uest", repo_key="dorm")
    assert any(m.name == "Guest" for m in m_name)
    # 3. Substring in qualified_name NOT in name or FTS ("dorm.models.Gu")
    m_qname, _ = await cg.search_symbols(pool, "dorm.models.Gu", repo_key="dorm")
    assert any(m.qualified_name == "dorm.models.Guest" for m in m_qname)
    # 4. Substring in file_path NOT in name/qname/FTS ("thon/")
    m_fp, _ = await cg.search_symbols(pool, "thon/", repo_key="dorm")
    assert any(m.file_path.startswith("python/dorm") for m in m_fp)
    # 5. Complete miss (all OR arms FALSE)
    m_none, total_none = await cg.search_symbols(pool, "zzzz_qzxv_zzzz", repo_key="dorm")
    assert m_none == []
    assert total_none == 0

    # Telemetry ingestion: SQL coverage + churn hotspots (base + overlay).
    cov_payload = _sample_cov_payload(repo)
    t_stats = await cg.ingest_sql_coverage(pool, cov_payload, repo_key="dorm", workspace="main")
    assert t_stats.sql_shapes_upserted == 2
    assert t_stats.sql_edges_written >= 4
    # Idempotent re-ingest clears prior telemetry rows, deduplicates duplicate shape_hash entries,
    # and runs writes in 1 RTT via tx.pipeline(commit=True).
    raw_qs = cov_payload["queries"]
    assert isinstance(raw_qs, list)
    dup_payload = {
        **cov_payload,
        "queries": [*raw_qs, raw_qs[0]],
    }
    t_stats2 = await cg.ingest_sql_coverage(pool, dup_payload, repo_key="dorm", workspace="main")
    assert t_stats2 == t_stats

    with pytest.raises(TypeError, match="missing a 'queries' list"):
        await cg.ingest_sql_coverage(pool, {"queries": "bad"}, repo_key="dorm")

    assert await cg.ingest_churn_hotspots(pool, {}, repo_key="dorm") == 0
    assert await cg.ingest_churn_hotspots(pool, {"python/dorm/service.py": 0}, repo_key="dorm") == 0
    hot_count = await cg.ingest_churn_hotspots(
        pool,
        {"python/dorm/service.py": 5, "python/dorm/models.py": 2},
        repo_key="dorm",
        workspace="main",
    )
    assert hot_count >= 2

    # Node detail surfaces complexity, params, hotspot, SQL shapes, and escape hatches.
    det = await cg.get_node(pool, "list_guests", repo_key="dorm")
    assert det is not None
    assert det.symbol.param_count == 1
    assert det.symbol.hotspot_score is not None
    assert len(det.sql_shapes) == 1
    assert len(det.escape_hatches) == 1
    assert det.escape_hatches[0].detail == "small roster"

    # Explore & impact surface health/hotspot telemetry.
    exp = await cg.explore_area(pool, "list_guests", scope=dorm_scope)
    assert "health:" in exp
    imp = await cg.compute_impact(pool, "Stay", repo_key="dorm")
    assert any(s.name == "book_stay_tx" for s in imp.impacted)

    # Schema inspector: all tables + filtered table.
    schema_all = await cg.inspect_schema(pool, repo_key="dorm")
    assert schema_all.indexed is True
    assert {t.table.name for t in schema_all.tables} == {"RoomKind", "Room", "Guest", "Stay"}
    stay_info = next(t for t in schema_all.tables if t.table.name == "Stay")
    assert {c.name for c in stay_info.columns} == {"stay_id", "guest_id", "room_id"}
    assert len(stay_info.constraints) == 1
    assert len(stay_info.outgoing_fks) == 2
    assert any(r.name == "list_guests" for r in stay_info.readers)
    assert any(w.name == "book_stay_tx" for w in stay_info.writers)
    assert any(h.detail == "sharded rooms" for h in stay_info.escape_hatches)

    guest_only = await cg.inspect_schema(pool, "Guest", repo_key="dorm")
    assert [t.table.name for t in guest_only.tables] == ["Guest"]
    assert len(guest_only.tables[0].incoming_fks) == 1

    # Architectural audit catches all categories without false-flagging MigrationOp string lineage.
    audit = await cg.audit_codegraph(pool, repo_key="dorm")
    assert audit.indexed is True
    assert any(w.source.name == "quick_insert_guest" for w in audit.untransacted_writes)
    assert not any(w.source.name == "book_stay_tx" for w in audit.untransacted_writes)
    assert not any(w.source.name == "up" for w in audit.untransacted_writes)
    assert audit.live_models_in_migrations == ()
    assert any(h.reason == "small roster" for h in audit.escape_hatches)
    assert any(h.reason == "sharded rooms" for h in audit.escape_hatches)
    assert any(c.name == "unused_note" for c in audit.unreferenced_columns)
    assert len(audit.uncovered_sql_shapes) == 1
    assert len(audit.top_hotspots) >= 1

    # Graphviz export: all Python+PG modes + validation errors + hermetic SVG shim.
    dot_df = await cg.render_codegraph_viz(
        pool, scope=dorm_scope, options=cg.VizOptions(mode="dataflow")
    )
    assert 'digraph "dataflow:dorm"' in dot_df
    assert "list_guests" in dot_df

    dot_calls = await cg.render_codegraph_viz(
        pool, scope=dorm_scope, options=cg.VizOptions(mode="calls")
    )
    assert 'digraph "calls:dorm"' in dot_calls

    dot_calls_target = await cg.render_codegraph_viz(
        pool, scope=dorm_scope, options=cg.VizOptions(mode="calls", target="list_guests")
    )
    assert 'digraph "calls:list_guests"' in dot_calls_target

    dot_layers = await cg.render_codegraph_viz(
        pool, scope=dorm_scope, options=cg.VizOptions(mode="layers")
    )
    assert 'digraph "layers:dorm"' in dot_layers
    assert "dorm.alpha" in dot_layers
    assert "(CYCLE)" in dot_layers

    dot_pkg = await cg.render_codegraph_viz(
        pool, scope=dorm_scope, options=cg.VizOptions(mode="package")
    )
    assert 'digraph "package:dorm"' in dot_pkg

    dot_sch = await cg.render_codegraph_viz(
        pool, scope=dorm_scope, options=cg.VizOptions(mode="schema")
    )
    assert "FK:guest_id" in dot_sch
    assert "[TypeTable]" in dot_sch
    assert "migrations:" in dot_sch

    dot_imp = await cg.render_codegraph_viz(
        pool, scope=dorm_scope, options=cg.VizOptions(mode="impact", target="Guest")
    )
    assert 'digraph "impact:Guest"' in dot_imp
    dot_tr = await cg.render_codegraph_viz(
        pool,
        scope=dorm_scope,
        options=cg.VizOptions(mode="trace", target="list_guests->Guest"),
    )
    assert 'digraph "trace:list_guests->Guest"' in dot_tr

    with pytest.raises(ValueError, match="requires --target"):
        await cg.render_codegraph_viz(pool, scope=dorm_scope, options=cg.VizOptions(mode="impact"))
    with pytest.raises(ValueError, match="source->target"):
        await cg.render_codegraph_viz(
            pool, scope=dorm_scope, options=cg.VizOptions(mode="trace", target="no_arrow")
        )
    with pytest.raises(ValueError, match="source->target"):
        await cg.render_codegraph_viz(
            pool, scope=dorm_scope, options=cg.VizOptions(mode="trace", target="a->")
        )
    with pytest.raises(ValueError, match="Unsupported viz mode"):
        await _viz.render_codegraph_viz(pool, scope=dorm_scope, options=_viz.VizOptions(mode="bad"))
    with pytest.raises(ValueError, match="Unsupported viz format"):
        await _viz.render_codegraph_viz(pool, scope=dorm_scope, options=_viz.VizOptions(fmt="png"))

    bin_dir = tmp_path / "viz_bin"
    _make_exec_shim(bin_dir, "tred", "import sys; sys.stdout.write(sys.stdin.read())")
    _make_exec_shim(bin_dir, "dot", 'print("<svg>schema</svg>")')
    monkeypatch.setenv("PATH", str(bin_dir))
    svg_out = await cg.render_codegraph_viz(
        pool, scope=dorm_scope, options=cg.VizOptions(mode="schema", fmt="svg")
    )
    assert "<svg>schema</svg>" in svg_out

    # Secondary workspace overlay telemetry ingestion (base_ws_id != ws_id path)
    # plus second repo & missing workspace to cover every SQL WHERE false/zero-rows arm.
    (repo / "python" / "dorm" / "service.py").write_text(
        (repo / "python" / "dorm" / "service.py").read_text(encoding="utf-8")
        + "\n# overlay touch\n",
        encoding="utf-8",
    )
    await cg.sync_workspace(pool, repo, repo_key="dorm", workspace="feat-ov")
    await cg.sync_workspace(pool, repo, repo_key="other-repo", workspace="main")

    # Missing repo / missing workspace on populated DB covers SQL WHERE FALSE arms.
    assert (
        await cg.ingest_sql_coverage(pool, {"queries": []}, repo_key="absent")
    ).sql_shapes_upserted == 0
    assert (
        await cg.ingest_sql_coverage(pool, {"queries": []}, repo_key="dorm", workspace="absent-ws")
    ).sql_shapes_upserted == 0
    assert (
        await cg.ingest_sql_coverage(pool, {"queries": []}, repo_key="dorm", workspace="feat-ov")
    ).sql_shapes_upserted == 0
    # Non-matching SQL shape (0 edges) hits `if edges:` false branch.
    assert (
        await cg.ingest_sql_coverage(
            pool,
            {"queries": [{"shape_hash": "0000111122223333", "sql": "SELECT 1", "total_count": 0}]},
            repo_key="dorm",
            workspace="feat-ov",
        )
    ).sql_edges_written == 0

    ov_stats = await cg.ingest_sql_coverage(pool, cov_payload, repo_key="dorm", workspace="feat-ov")
    assert ov_stats.sql_shapes_upserted == 2
    # Node detail on overlay workspace hits overlay `_fetch_escape_hatches` TRUE branch.
    ov_det = await cg.get_node(pool, "list_guests", repo_key="dorm", workspace="feat-ov")
    assert ov_det is not None
    assert len(ov_det.escape_hatches) == 1
    # Churn hotspots on populated multi-workspace DB including a file with 0 callables.
    assert (
        await cg.ingest_churn_hotspots(
            pool,
            {"python/dorm/service.py": 3, "nonexistent/file.md": 2},
            repo_key="dorm",
            workspace="main",
        )
        >= 1
    )
    # Audit on both overlay & base workspace (multi-workspace DB covers SQL WHERE FALSE arms).
    ov_audit = await cg.audit_codegraph(pool, repo_key="dorm", workspace="feat-ov")
    assert ov_audit.indexed is True
    base_audit = await cg.audit_codegraph(pool, repo_key="dorm", workspace="main")
    assert base_audit.indexed is True


async def test_cli_and_mcp_schema_audit_viz_and_telemetry_live(
    pg_db: TestDB,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool = pg_db
    dsn = pool.dsn
    assert dsn is not None
    repo = tmp_path / "cli_dorm"
    repo.mkdir()
    _write_rich_dorm_repo(repo)
    cov_file = tmp_path / "sql_cov.json"
    cov_file.write_text(json.dumps(_sample_cov_payload(repo)), encoding="utf-8")

    # Hermetic VCS shim so `sync --with-metrics` exercises churn ingestion without host git/jj.
    bin_dir = tmp_path / "vcs_bin"
    _make_exec_shim(bin_dir, "git", 'print("python/dorm/service.py")')
    monkeypatch.setenv("PATH", str(bin_dir))

    async def run_cmd(*args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        rc = await _cli.run_cli(list(args), out_stream=out, err_stream=err)
        return rc, out.getvalue(), err.getvalue()

    rc, out, _ = await run_cmd(
        "sync",
        "--with-metrics",
        "--sql-cov",
        str(cov_file),
        "--root",
        str(repo),
        "--repo-key",
        "clidorm",
        "--dsn",
        dsn,
    )
    assert rc == 0
    assert "Synced clidorm" in out
    assert "sql_shapes=2" in out

    rc, out, _ = await run_cmd(
        "ingest-telemetry",
        "--sql-cov",
        str(cov_file),
        "--root",
        str(repo),
        "--repo-key",
        "clidorm",
        "--dsn",
        dsn,
    )
    assert rc == 0
    assert "Ingested telemetry" in out

    rc, out, _ = await run_cmd(
        "ingest-telemetry",
        "--root",
        str(repo),
        "--repo-key",
        "clidorm",
        "--dsn",
        dsn,
    )
    assert rc == 0
    assert "Ingested telemetry" in out

    rc, out, _ = await run_cmd("schema", "--repo-key", "clidorm", "--dsn", dsn)
    assert rc == 0
    assert "Stay" in out
    assert "uq_stay_pair" in out

    rc, out, _ = await run_cmd("audit", "--repo-key", "clidorm", "--dsn", dsn)
    assert rc == 0
    assert "Untransacted Table Writes" in out
    assert "quick_insert_guest" in out

    rc, out, _ = await run_cmd("viz", "--mode", "schema", "--repo-key", "clidorm", "--dsn", dsn)
    assert rc == 0
    assert 'digraph "schema:clidorm"' in out

    # MCP calls for pgdorm_cg_schema & pgdorm_cg_audit.
    s_resp = await _mcp.dispatch_mcp_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "pgdorm_cg_schema", "arguments": {"target": "Stay"}},
        },
        pool=pool,
        repo_key="clidorm",
    )
    assert s_resp["result"]["isError"] is False
    assert "Stay" in s_resp["result"]["content"][0]["text"]

    a_resp = await _mcp.dispatch_mcp_message(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "pgdorm_cg_audit", "arguments": {}},
        },
        pool=pool,
        repo_key="clidorm",
    )
    assert a_resp["result"]["isError"] is False
    assert "quick_insert_guest" in a_resp["result"]["content"][0]["text"]


def _write_fastapi_guardrail_repo(root: Path) -> None:
    (root / "pyproject.toml").write_text(
        '[tool.hatch.build.targets.wheel]\npackages = ["python/vault"]\n', encoding="utf-8"
    )
    app = root / "python" / "vault"
    migs = app / "migrations"
    migs.mkdir(parents=True)
    (app / "__init__.py").write_text("", encoding="utf-8")
    (app / "models.py").write_text(
        "import pgdorm as pgd\n\n"
        'SCHEMA = "vault"\n\n'
        "class Board(pgd.Table, schema=SCHEMA):\n"
        "    board_id: pgd.Col[int] = pgd.pk()\n"
        "    public_id: pgd.Col[str] = pgd.col()\n"
        "    title: pgd.Col[str] = pgd.col()\n\n"
        "class StageUpload(pgd.Table, temp=True):\n"
        "    title: pgd.Col[str] = pgd.col()\n\n"
        "VAULT_REG = pgd.Registry(Board)\n",
        encoding="utf-8",
    )
    (app / "models_legacy.py").write_text(
        "import pgdorm as pgd\n\n"
        'class Board(pgd.Table, schema="vault"):\n'
        "    board_id: pgd.Col[int] = pgd.pk()\n",
        encoding="utf-8",
    )
    (app / "app.py").write_text(
        "import pgdorm as pgd\n"
        "from fastapi import FastAPI\n"
        "from vault.models import Board\n\n"
        "def create_app(pool) -> FastAPI:\n"
        "    app = FastAPI()\n\n"
        '    @app.get("/boards/{uid}")\n'
        "    async def get_board(uid: str, verbose: bool = False):\n"
        "        board = await pool.get(Board.public_id, uid)\n"
        "        if verbose and board:\n"
        "            if uid:\n"
        "                return await pool.all(pgd.select(Board).columns(Board.title))\n"
        "        return board\n\n"
        '    @app.post("/boards")\n'
        "    async def create_board(title: str):\n"
        "        return await pool.insert(Board(public_id='u1', title=title))\n\n"
        '    @app.post("/boards/batch")\n'
        "    async def batch_boards_untransacted():\n"
        "        await pool.insert(Board(public_id='u2', title='a'))\n"
        "        await pool.insert(Board(public_id='u3', title='b'))\n\n"
        '    @app.post("/boards/pipelined")\n'
        "    async def batch_boards_pipelined():\n"
        "        async with pool.pipeline() as pipe:\n"
        "            pipe.insert(Board(public_id='u4', title='c'))\n"
        "            pipe.insert(Board(public_id='u5', title='d'))\n\n"
        '    @app.post("/boards/mixed")\n'
        "    async def mixed_tx_and_untransacted():\n"
        "        async with pool.transaction() as tx:\n"
        "            await tx.insert(Board(public_id='u6', title='e'))\n"
        "        await pool.insert(Board(public_id='u7', title='f'))\n"
        "        await pool.insert(Board(public_id='u8', title='g'))\n\n"
        '    @app.post("/boards/wcte")\n'
        "    async def single_writable_cte():\n"
        "        staged = pgd.cte('staged', pgd.insert(Board).values(public_id='u9', title='h'))\n"
        "        stmt = pgd.with_(\n"
        "            staged, query=pgd.insert(Board).values(public_id='u10', title='i')\n"
        "        )\n"
        "        await pool.all(stmt)\n\n"
        '    @app.post("/boards/two-wcte")\n'
        "    async def two_writable_ctes():\n"
        "        await pool.all(\n"
        "            pgd.with_(\n"
        "                pgd.cte('c1', pgd.insert(Board).values(public_id='u11', title='j')),\n"
        "                query=pgd.insert(Board).values(public_id='u12', title='k'),\n"
        "            )\n"
        "        )\n"
        "        await pool.all(\n"
        "            pgd.with_(\n"
        "                pgd.cte('c2', pgd.insert(Board).values(public_id='u13', title='l')),\n"
        "                query=pgd.insert(Board).values(public_id='u14', title='m'),\n"
        "            )\n"
        "        )\n\n"
        "    return app\n\n"
        "def build_board_pair():\n"
        "    return (\n"
        "        pgd.insert(Board).values(public_id='b1', title='x'),\n"
        "        pgd.insert(Board).values(public_id='b2', title='y'),\n"
        "    )\n",
        encoding="utf-8",
    )
    (migs / "m0002_backfill.py").write_text(
        "import pgdorm.migrate as pgdm\n"
        "from vault.models import SCHEMA, VAULT_REG\n\n"
        "def _backfill():\n"
        "    from vault.models import Board\n"
        "    snap = pgdm.snapshot_from_tables(VAULT_REG, schema=SCHEMA)\n"
        "    return pgdm.diff_snapshots(snap, snap), Board\n",
        encoding="utf-8",
    )


async def test_fastapi_closures_multiwrite_and_migration_guardrails_live(
    pg_db: TestDB, tmp_path: Path
) -> None:
    pool = pg_db
    repo = tmp_path / "vault_repo"
    repo.mkdir()
    _write_fastapi_guardrail_repo(repo)
    await cg.init_codegraph(pool)
    await cg.sync_workspace(pool, repo, repo_key="vault", workspace="main")

    # Nested endpoints are indexed independently with isolated cognitive complexity.
    factory = await cg.get_node(pool, "create_app", repo_key="vault")
    route = await cg.get_node(pool, "get_board", repo_key="vault")
    assert factory is not None
    assert route is not None
    assert factory.symbol.cognitive_complexity == 0
    assert (route.symbol.cognitive_complexity or 0) >= 3

    audit = await cg.audit_codegraph(pool, repo_key="vault")
    assert audit.indexed is True

    # Columns read/written inside nested FastAPI route closures are NOT flagged unreferenced.
    unref_names = {c.qualified_name for c in audit.unreferenced_columns}
    assert "vault.models.Board.public_id" not in unref_names
    assert "vault.models.Board.title" not in unref_names

    # Single-statement pool.insert, pipelined writes, single writable CTE, and sync builders
    # are NOT flagged; 2+ untransacted writes or 2+ separate writable CTEs ARE flagged.
    untx_names = {w.source.name for w in audit.untransacted_writes}
    assert untx_names == {
        "batch_boards_untransacted",
        "mixed_tx_and_untransacted",
        "two_writable_ctes",
    }

    # Duplicate (vault, board) across models.py + models_legacy.py is flagged.
    assert [(d.schema_name, d.table_name) for d in audit.duplicate_tables] == [("vault", "board")]

    # Migration importing live Board, VAULT_REG, and runtime diff/snapshot is flagged.
    mig_kinds = {(m.kind, m.target) for m in audit.live_models_in_migrations}
    assert ("live_model_import", "vault.models.Board") in mig_kinds
    assert ("live_registry_import", "vault.models.VAULT_REG") in mig_kinds
    assert ("runtime_snapshot_call", "snapshot_from_tables") in mig_kinds
    assert ("runtime_snapshot_call", "diff_snapshots") in mig_kinds
    assert not any(m.target == "vault.models.SCHEMA" for m in audit.live_models_in_migrations)

    # CLI & MCP surface the new guardrail sections cleanly.
    out, err = io.StringIO(), io.StringIO()
    rc = await _cli.run_cli(
        ["audit", "--repo-key", "vault", "--dsn", pool.dsn], out_stream=out, err_stream=err
    )
    assert rc == 0
    assert "Duplicate PG Tables (1)" in out.getvalue()
    assert "Live Models in Migrations (4)" in out.getvalue()

    mcp_resp = await _mcp.dispatch_mcp_message(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "pgdorm_cg_audit", "arguments": {}},
        },
        pool=pool,
        repo_key="vault",
    )
    assert mcp_resp["result"]["isError"] is False
    mcp_text = mcp_resp["result"]["content"][0]["text"]
    assert "duplicate_tables=1" in mcp_text
    assert "live_models_in_migrations=4" in mcp_text


async def test_cross_file_abstract_table_inheritance_and_incremental_sync_live(
    pg_db: TestDB, tmp_path: Path
) -> None:
    pool = pg_db
    repo = tmp_path / "dorm_repo"
    pkg = repo / "python" / "dorm"
    migs = pkg / "migrations"
    migs.mkdir(parents=True)
    (repo / "pyproject.toml").write_text(
        '[tool.pyright]\nextraPaths = ["python"]\n', encoding="utf-8"
    )
    (pkg / "__init__.py").write_text(
        'from dorm._bases import DeskTable\n__all__ = ["DeskTable"]\n', encoding="utf-8"
    )
    (pkg / "_bases.py").write_text(
        "import pgdorm as pgd\n\n"
        'class DeskTable(pgd.Table, abstract=True, schema="desk"):\n'
        "    pass\n",
        encoding="utf-8",
    )
    (pkg / "desk.py").write_text(
        "import pgdorm as pgd\n"
        "from dorm import DeskTable\n\n"
        "class Guest(DeskTable):\n"
        "    guest_id: pgd.Col[int] = pgd.pk()\n"
        "    email: pgd.Col[str] = pgd.col(unique=True)\n\n"
        "class Booking(DeskTable):\n"
        "    booking_id: pgd.Col[int] = pgd.pk()\n"
        "    guest_id: pgd.Col[int] = pgd.fk(Guest)\n",
        encoding="utf-8",
    )
    (pkg / "legacy_desk.py").write_text(
        "import pgdorm as pgd\n"
        "from dorm._bases import DeskTable\n\n"
        "class Guest(DeskTable):\n"
        "    guest_id: pgd.Col[int] = pgd.pk()\n",
        encoding="utf-8",
    )
    (migs / "m0001_seed.py").write_text(
        "from dorm.desk import Guest\n\ndef run():\n    return Guest\n",
        encoding="utf-8",
    )
    docs_dir = repo / "docs"
    docs_dir.mkdir(exist_ok=True)
    guide_md = docs_dir / "guide.md"
    guide_md.write_text("# Guide\n\nSee `Guest`.\n", encoding="utf-8")

    await cg.init_codegraph(pool)
    await cg.sync_workspace(pool, repo, repo_key="dorm", workspace="main")

    schema_res = await cg.inspect_schema(pool, "Guest", repo_key="dorm")
    desk_guest = next(t for t in schema_res.tables if t.table.file_path == "python/dorm/desk.py")
    assert desk_guest.table.metadata.schema_name == "desk"
    assert [c.name for c in desk_guest.columns] == ["guest_id", "email"]
    assert [fk.source_table for fk in desk_guest.incoming_fks] == ["dorm.desk.Booking"]

    audit = await cg.audit_codegraph(pool, repo_key="dorm")
    assert [(d.schema_name, d.table_name) for d in audit.duplicate_tables] == [("desk", "guest")]
    assert any(
        m.kind == "live_model_import" and m.target == "dorm.desk.Guest"
        for m in audit.live_models_in_migrations
    )

    # Incremental overlay sync adding a new subclass (with abstract=False) and deleting a .md doc.
    (pkg / "vip.py").write_text(
        "import pgdorm as pgd\n"
        "from dorm import DeskTable\n\n"
        "class VipGuest(DeskTable, abstract=False):\n"
        "    vip_id: pgd.Col[int] = pgd.pk()\n"
        "    badge: pgd.Col[str] = pgd.col()\n",
        encoding="utf-8",
    )
    guide_md.unlink()
    await cg.sync_workspace(pool, repo, repo_key="dorm", workspace="ws-vip")
    tomb_row = await pool.one(
        pgd.select(cg.GraphFile)
        .columns(cg.GraphFile.language_type_id, cg.GraphFile.is_tombstone)
        .join(
            cg.CodeWorkspace,
            on=cg.GraphFile.code_workspace_id == cg.CodeWorkspace.code_workspace_id,
        )
        .where(cg.CodeWorkspace.name == "ws-vip", cg.GraphFile.file_path == "docs/guide.md")
    )
    assert tomb_row[0] is cg.LanguageType.MARKDOWN
    assert tomb_row[1] is True
    vip_schema = await cg.inspect_schema(pool, "VipGuest", repo_key="dorm", workspace="ws-vip")
    assert len(vip_schema.tables) == 1
    assert vip_schema.tables[0].table.metadata.schema_name == "desk"
    assert [c.name for c in vip_schema.tables[0].columns] == ["vip_id", "badge"]
