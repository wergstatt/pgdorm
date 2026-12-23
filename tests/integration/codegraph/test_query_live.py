"""Live PostgreSQL integration tests for codegraph CoW overlay queries, CLI, and MCP."""

import importlib
import io
import json
import stat
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

import pgdorm as pg
import pgdorm.codegraph as cg
from pgdorm.testing import TestDB

_cli: Any = importlib.import_module("pgdorm.codegraph._cli._app")
_mcp: Any = importlib.import_module("pgdorm.codegraph._cli._mcp")
_fresh: Any = importlib.import_module("pgdorm.codegraph._query._freshness")
_inspect: Any = importlib.import_module("pgdorm.codegraph._query._inspect")
_usage: Any = importlib.import_module("pgdorm.codegraph._sync._usage")

pytestmark = pytest.mark.integration


def _write_fixture_repo(root: Path) -> None:
    (root / "pyproject.toml").write_text(
        '[tool.maturin]\npython-source = "python"\n',
        encoding="utf-8",
    )
    rs_dir = root / "crates" / "pgdorm-py" / "src"
    rs_dir.mkdir(parents=True)
    (rs_dir / "pool.rs").write_text(
        '#[pyclass(name = "RustPool")]\n'
        "pub struct PyPool {\n"
        "    inner: usize,\n"
        "}\n"
        "#[pymethods]\n"
        "impl PyPool {\n"
        '    #[pyo3(name = "execute")]\n'
        "    pub fn exec_sql(&self) -> usize {\n"
        "        1\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )

    py_pkg = root / "python" / "pgdorm"
    py_pkg.mkdir(parents=True)
    (py_pkg / "__init__.py").write_text(
        "from .models import Table, select\nfrom ._pgdorm import RustPool\n",
        encoding="utf-8",
    )
    (py_pkg / "models.py").write_text(
        "class Table:\n    pass\n\ndef select(t):\n    return t\n",
        encoding="utf-8",
    )
    (py_pkg / "_pgdorm.pyi").write_text(
        "class RustPool:\n    def execute(self) -> int: ...\n",
        encoding="utf-8",
    )

    app_dir = root / "python" / "app"
    app_dir.mkdir(parents=True)
    (app_dir / "schema.py").write_text(
        "import pgdorm as pg\n\nclass Widget(pg.Table):\n    widget_id: int\n",
        encoding="utf-8",
    )
    (app_dir / "service.py").write_text(
        "import pgdorm as pg\n"
        "from app.schema import Widget\n"
        "from pgdorm import RustPool\n\n"
        "def run_query():\n"
        "    pool = RustPool()\n"
        "    pg.select(Widget)\n"
        "    return pool.execute()\n\n"
        "def ping_a():\n"
        "    return ping_b()\n\n"
        "def ping_b():\n"
        "    return ping_a()\n",
        encoding="utf-8",
    )

    unit_dir = root / "tests" / "unit"
    unit_dir.mkdir(parents=True)
    (unit_dir / "test_service.py").write_text(
        "from app.service import run_query\n\n"
        "def test_run():\n    # --- doc:test_run ---\n    assert run_query()\n",
        encoding="utf-8",
    )
    int_dir = root / "tests" / "integration"
    int_dir.mkdir(parents=True)
    (int_dir / "test_live.py").write_text(
        "from app.service import run_query\n\ndef test_live():\n    assert run_query()\n",
        encoding="utf-8",
    )

    docs_dir = root / "docs"
    docs_dir.mkdir(parents=True)
    (docs_dir / "guide.md").write_text(
        "# Pool Guide\n\n"
        "<!-- dorm:test-code tests/unit/test_service.py#test_run -->\n\n"
        "Uses `pg.RustPool` and `Widget`.\n",
        encoding="utf-8",
    )


async def test_unindexed_queries_return_empty_or_guidance(pg_db: TestDB) -> None:
    pool = pg_db
    # Before init_codegraph, record_query_log absorbs PostgresError gracefully.
    assert (
        await _usage.record_query_log(
            pool,
            _usage.QueryLogEntry(
                repo_key="missing", workspace="main", surface="cli", tool_name="query"
            ),
        )
        is False
    )
    await cg.init_codegraph(pool)

    st = await cg.codegraph_status(pool, repo_key="missing")
    assert st.indexed is False
    assert st.file_count == 0
    assert await cg.search_symbols(pool, "foo", repo_key="missing") == ([], 0)
    assert await cg.search_symbols(pool, "   ", repo_key="missing") == ([], 0)
    assert await cg.get_node(pool, "foo", repo_key="missing") is None
    assert await cg.find_callers(pool, "foo", repo_key="missing") == ([], 0)
    assert await cg.find_callees(pool, "foo", repo_key="missing") == ([], 0)
    assert "not indexed yet" in await cg.explore_area(
        pool, "foo", scope=cg.WorkspaceScope(repo_key="missing")
    )
    imp = await cg.compute_impact(pool, "foo", repo_key="missing")
    assert imp.focal_symbols == ()
    assert (await cg.find_affected(pool, [], repo_key="missing")).changed_files == ()
    assert (await cg.find_affected(pool, ["a.py"], repo_key="missing")).changed_files == ("a.py",)


async def test_query_impact_and_cow_overlay_live(pg_db: TestDB, tmp_path: Path) -> None:
    pool = pg_db
    repo = tmp_path / "demo_repo"
    repo.mkdir()
    _write_fixture_repo(repo)
    repo_key = repo.name

    await cg.init_codegraph(pool)
    stats_main = await cg.sync_workspace(pool, repo)
    assert stats_main.is_base is True
    assert stats_main.files_upserted >= 7

    # Unsynced workspace falls back to reading base 'main' with fallback_to_base=True.
    st_cold = await cg.codegraph_status(pool, repo_key=repo_key, workspace="nope")
    assert st_cold.indexed is True
    assert st_cold.is_base is False
    assert st_cold.fallback_to_base is True
    assert st_cold.overlay_file_count == 0
    assert st_cold.tombstone_count == 0

    st_main = await cg.codegraph_status(pool, repo_key=repo_key)
    assert st_main.indexed is True
    assert st_main.is_base is True
    assert st_main.file_count == stats_main.files_upserted
    assert st_main.node_count > 0
    assert st_main.edge_count > 0

    matches, total = await cg.search_symbols(pool, "run_query", repo_key=repo_key)
    assert total >= 1
    assert matches[0].name == "run_query"

    # Empty/missing symbol lookups return empty cleanly.
    assert await cg.get_node(pool, "   ", repo_key=repo_key) is None
    assert await cg.get_node(pool, "no_such_sym", repo_key=repo_key) is None
    assert await cg.find_callers(pool, "no_such_sym", repo_key=repo_key) == ([], 0)
    assert "No symbols matched" in await cg.explore_area(
        pool, "zzz_none", scope=cg.WorkspaceScope(repo_key=repo_key)
    )

    # Callable node returns snippet, callers, callees; container node returns member outline.
    fn_detail = await cg.get_node(pool, "run_query", repo_key=repo_key, include_code=True)
    assert fn_detail is not None
    assert fn_detail.is_container is False
    assert "def run_query" in fn_detail.snippet
    assert fn_detail.callees
    assert fn_detail.callers

    fn_no_code = await cg.get_node(pool, "run_query", repo_key=repo_key, include_code=False)
    assert fn_no_code is not None
    assert fn_no_code.snippet == ""

    cls_detail = await cg.get_node(pool, "RustPool", repo_key=repo_key, include_code=True)
    assert cls_detail is not None
    assert cls_detail.is_container is True
    assert "class RustPool" in cls_detail.snippet
    assert any(m.name == "execute" for m in cls_detail.members)

    # FILE path lookup returns a structural outline with member caller counts and no file dump.
    file_detail = await cg.get_node(
        pool, "python/app/service.py", repo_key=repo_key, include_code=True
    )
    assert file_detail is not None
    assert file_detail.symbol.kind == "FILE"
    assert file_detail.snippet == ""
    assert any(m.name == "run_query" for m in file_detail.members)
    assert any(cnt >= 1 for cnt in file_detail.member_caller_counts.values())

    callers, c_total = await cg.find_callers(pool, "run_query", repo_key=repo_key)
    assert c_total >= 2
    assert any(c.name == "test_run" for c in callers)
    callees, ce_total = await cg.find_callees(pool, "run_query", repo_key=repo_key)
    assert ce_total >= 1
    assert any(c.name in ("Widget", "execute", "RustPool", "select") for c in callees)

    # Explore shows short-container snippet + callable snippet + neighborhood.
    explored = await cg.explore_area(
        pool, "run_query", scope=cg.WorkspaceScope(repo_key=repo_key), limit=3
    )
    assert "Explore 'run_query'" in explored
    assert "run_query" in explored
    explored_cls = await cg.explore_area(
        pool, "RustPool", scope=cg.WorkspaceScope(repo_key=repo_key), limit=2
    )
    assert "class RustPool" in explored_cls

    # Impact traversal crosses FFI_BINDS, QUERIES_TABLE, and DOCUMENTS + handles cycles.
    imp_rs = await cg.compute_impact(pool, "exec_sql", repo_key=repo_key, max_depth=5)
    assert any(h.edge_kind == "FFI_BINDS" for h in imp_rs.ffi_hops)
    assert "python/pgdorm/_pgdorm.pyi" in imp_rs.python_files

    imp_tbl = await cg.compute_impact(pool, "Widget", repo_key=repo_key, max_depth=4)
    assert "tests/unit/test_service.py" in imp_tbl.unit_tests
    assert "tests/integration/test_live.py" in imp_tbl.integration_tests
    assert any(d.file_path == "docs/guide.md" for d in imp_tbl.affected_docs)

    # Mutual recursion cycle terminates cleanly via CYCLE clause.
    imp_cyc = await cg.compute_impact(pool, "ping_a", repo_key=repo_key, max_depth=4)
    assert any(s.name == "ping_b" for s in imp_cyc.impacted)

    # Depth 0 returns no impacted symbols.
    imp_zero = await cg.compute_impact(pool, "Widget", repo_key=repo_key, max_depth=0)
    assert imp_zero.impacted == ()

    # Affected maps changed Rust/Python files to crates, tests, and docs.
    aff = await cg.find_affected(
        pool,
        ["./crates/pgdorm-py/src/pool.rs", "python/app/schema.py"],
        repo_key=repo_key,
        max_depth=5,
    )
    assert "pgdorm-py" in aff.rust_crates
    assert "tests/unit/test_service.py" in aff.unit_tests
    assert "tests/integration/test_live.py" in aff.integration_tests
    assert any(d.file_path == "docs/guide.md" for d in aff.affected_docs)

    # CoW overlay: modify service.py, delete test_live.py (tombstone), inherit rest.
    service_path = repo / "python" / "app" / "service.py"
    orig_service = service_path.read_text(encoding="utf-8")
    live_test = repo / "tests" / "integration" / "test_live.py"
    orig_live = live_test.read_text(encoding="utf-8")
    updated_service = orig_service + "\ndef overlay_only():\n    return 42\n"
    service_path.write_text(updated_service, encoding="utf-8")
    live_test.unlink()

    stats_feat = await cg.sync_workspace(pool, repo, repo_key=repo_key, workspace="feat")
    assert stats_feat.is_base is False
    assert stats_feat.files_upserted == 1
    assert stats_feat.files_tombstoned == 1

    st_feat = await cg.codegraph_status(pool, repo_key=repo_key, workspace="feat")
    assert st_feat.is_base is False
    assert st_feat.tombstone_count == 1
    assert st_feat.overlay_file_count == 2
    assert st_feat.file_count == st_main.file_count - 1

    # Overlay sees overlay_only and updated snippet, hides tombstoned test_live.py.
    ov_matches, _ = await cg.search_symbols(
        pool, "overlay_only", repo_key=repo_key, workspace="feat"
    )
    assert [m.name for m in ov_matches] == ["overlay_only"]
    base_matches, _ = await cg.search_symbols(
        pool, "overlay_only", repo_key=repo_key, workspace="main"
    )
    assert base_matches == []

    ov_node = await cg.get_node(pool, "overlay_only", repo_key=repo_key, workspace="feat")
    assert ov_node is not None
    assert "return 42" in ov_node.snippet
    ov_callers, _ = await cg.find_callers(pool, "run_query", repo_key=repo_key, workspace="feat")
    assert not any(c.name == "test_live" for c in ov_callers)
    ov_imp = await cg.compute_impact(pool, "Widget", repo_key=repo_key, workspace="feat")
    assert "tests/integration/test_live.py" not in ov_imp.integration_tests
    assert "tests/unit/test_service.py" in ov_imp.unit_tests

    # Search by qualified name & file_path, exact key/qname lookups, and shallow impact depth.
    assert (await cg.search_symbols(pool, "service.py", repo_key=repo_key))[1] >= 1
    assert (await cg.search_symbols(pool, "service.py", repo_key=repo_key, workspace="feat"))[
        1
    ] >= 1
    assert (await cg.search_symbols(pool, "app.service", repo_key=repo_key, workspace="feat"))[
        1
    ] >= 1
    assert (
        await cg.get_node(pool, matches[0].symbol_key, repo_key=repo_key, workspace="feat")
        is not None
    )
    assert (
        await cg.get_node(pool, matches[0].qualified_name, repo_key=repo_key, workspace="feat")
        is not None
    )
    assert await cg.get_node(pool, matches[0].symbol_key, repo_key=repo_key) is not None
    assert await cg.get_node(pool, matches[0].qualified_name, repo_key=repo_key) is not None
    assert await cg.find_callees(pool, "overlay_only", repo_key=repo_key, workspace="feat") == (
        [],
        0,
    )
    # Shallow max_depth=1 exercises depth < max_depth FALSE branch in recursive CTE.
    imp_d1 = await cg.compute_impact(pool, "Widget", repo_key=repo_key, max_depth=1)
    assert all(s.depth == 1 for s in imp_d1.impacted)
    imp_d1_ov = await cg.compute_impact(
        pool, "Widget", repo_key=repo_key, workspace="feat", max_depth=1
    )
    assert all(s.depth == 1 for s in imp_d1_ov.impacted)
    # FFI_BINDS bidirectional hop on overlay + cycle detection + non-CONTAINS edge filter.
    imp_rs_ov = await cg.compute_impact(
        pool, "exec_sql", repo_key=repo_key, workspace="feat", max_depth=5
    )
    assert any(h.edge_kind == "FFI_BINDS" for h in imp_rs_ov.ffi_hops)
    imp_cyc_ov = await cg.compute_impact(
        pool, "ping_a", repo_key=repo_key, workspace="feat", max_depth=4
    )
    assert any(s.name == "ping_b" for s in imp_cyc_ov.impacted)
    assert (
        await cg.find_callees(
            pool, "file:python/app/service.py", repo_key=repo_key, workspace="feat"
        )
        is not None
    )
    assert await cg.get_node(pool, "RustPool", repo_key=repo_key) is not None
    assert await cg.get_node(pool, "Widget", repo_key=repo_key) is not None
    assert (await cg.codegraph_status(pool, repo_key=repo_key, workspace="main")).indexed is True
    assert (
        await cg.find_affected(pool, ["python/app/schema.py"], repo_key=repo_key, workspace="main")
    ).affected_docs

    # Second repo exercises repo_key/code_repo_id FALSE branches across multi-repo tables.
    other_repo = tmp_path / "other_repo"
    other_repo.mkdir()
    _write_fixture_repo(other_repo)
    await cg.sync_workspace(pool, other_repo)
    assert (await cg.codegraph_status(pool, repo_key=other_repo.name)).indexed is True

    # Revert service.py back to main hash -> overlay shrinks to only the tombstone.
    service_path.write_text(orig_service, encoding="utf-8")
    live_test.write_text(orig_live, encoding="utf-8")
    stats_rev = await cg.sync_workspace(pool, repo, repo_key=repo_key, workspace="feat")
    assert stats_rev.files_deleted == 2
    assert (await cg.search_symbols(pool, "overlay_only", repo_key=repo_key, workspace="feat"))[
        1
    ] == 0


async def test_cli_commands_and_mcp_tools_live(pg_db: TestDB, tmp_path: Path) -> None:
    pool = pg_db
    repo = tmp_path / "cli_repo"
    repo.mkdir()
    _write_fixture_repo(repo)
    repo_key = repo.name
    dsn = pool.dsn

    async def run(argv: list[str], stdin_text: str = "") -> tuple[int, str, str]:
        out = io.StringIO()
        err = io.StringIO()
        rc = await _cli.run_cli(
            argv,
            in_stream=io.StringIO(stdin_text) if stdin_text else None,
            out_stream=out,
            err_stream=err,
        )
        return rc, out.getvalue(), err.getvalue()

    rc, out, _ = await run(["init", "--reset", "--dsn", dsn])
    assert rc == 0
    assert "Initialized codegraph schema" in out

    rc, out, _ = await run(["sync", "--root", str(repo), "--dsn", dsn])
    assert rc == 0
    assert f"Synced {repo_key}" in out

    rc, out, _ = await run(["status", "--root", str(repo), "--dsn", dsn])
    assert rc == 0
    assert f"repo: {repo_key}" in out

    rc, out, _ = await run(["query", "run_query", "--root", str(repo), "--dsn", dsn])
    assert rc == 0
    assert "run_query" in out

    rc, out, _ = await run(["explore", "run_query", "--root", str(repo), "--dsn", dsn])
    assert rc == 0
    assert "Explore 'run_query'" in out

    rc, out, _ = await run(["node", "run_query", "--root", str(repo), "--dsn", dsn])
    assert rc == 0
    assert "def run_query" in out

    rc, out, _ = await run(["callers", "run_query", "--root", str(repo), "--dsn", dsn])
    assert rc == 0
    assert "test_run" in out

    rc, out, _ = await run(["callees", "run_query", "--root", str(repo), "--dsn", dsn])
    assert rc == 0
    assert "Callees of run_query" in out

    rc, out, _ = await run(["impact", "Widget", "--root", str(repo), "--dsn", dsn])
    assert rc == 0
    assert "Affected Docs" in out

    rc, out, _ = await run(["affected", "python/app/schema.py", "--root", str(repo), "--dsn", dsn])
    assert rc == 0
    assert "tests/unit/test_service.py" in out

    # Serve --mcp round-trip covering all 8 tools + error paths.
    def _call(req_id: int, tool: str, args: dict[str, object]) -> dict[str, object]:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": "tools/call",
            "params": {"name": tool, "arguments": args},
        }

    requests = [
        _call(1, "pgdorm_cg_explore", {"query": "run_query"}),
        _call(2, "pgdorm_cg_node", {"symbol": "run_query"}),
        _call(3, "pgdorm_cg_search", {"query": "Widget"}),
        _call(4, "pgdorm_cg_callers", {"symbol": "run_query"}),
        _call(5, "pgdorm_cg_callees", {"symbol": "run_query"}),
        _call(6, "pgdorm_cg_impact", {"symbol": "Widget"}),
        _call(7, "pgdorm_cg_affected", {"files": ["python/app/schema.py"]}),
        _call(8, "pgdorm_cg_trace", {"source": "run_query", "target": "exec_sql"}),
        _call(9, "pgdorm_cg_node", {"symbol": "does_not_exist"}),
        _call(10, "unknown_tool", {}),
        _call(11, "pgdorm_cg_search", {"query": 42}),
        _call(12, "pgdorm_cg_explore", {"query": "x", "limit": True}),
        _call(13, "pgdorm_cg_node", {"symbol": "x", "include_code": "yes"}),
        _call(14, "pgdorm_cg_affected", {"files": "nope"}),
        _call(15, "pgdorm_cg_trace", {"source": "a", "target": "b", "direction": "sideways"}),
    ]
    stdin_payload = "\n".join(json.dumps(r) for r in requests) + "\n"
    rc, out, _ = await run(
        ["serve", "--mcp", "--root", str(repo), "--dsn", dsn],
        stdin_text=stdin_payload,
    )
    assert rc == 0
    replies = {json.loads(line)["id"]: json.loads(line)["result"] for line in out.splitlines()}
    for i in range(1, 9):
        assert replies[i]["isError"] is False
    # Not-found is recoverable guidance (isError: false) with MCP-only tool hint.
    assert replies[9]["isError"] is False
    assert "pgdorm_cg_search" in replies[9]["content"][0]["text"]
    assert "pgdorm-codegraph" not in replies[9]["content"][0]["text"]
    # Unknown tool & invalid argument types return isError: true.
    for i in range(10, 16):
        assert replies[i]["isError"] is True


async def test_autosync_outline_dead_helpers_and_usage_stats_live(
    pg_db: TestDB,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool = pg_db
    repo = tmp_path / "dx_repo"
    repo.mkdir()
    _write_fixture_repo(repo)
    (repo / "python" / "app" / "__init__.py").write_text("", encoding="utf-8")
    repo_key = repo.name
    scope = cg.WorkspaceScope(repo_key=repo_key)
    await cg.init_codegraph(pool)

    # resolve_repo_root: missing repo returns None; explicit dir resolves.
    assert await _fresh.resolve_repo_root(pool, repo_key=repo_key, explicit_root=None) is None
    assert (
        await _fresh.resolve_repo_root(pool, repo_key=repo_key, explicit_root=repo)
        == repo.resolve()
    )
    # ensure_fresh_sync on an empty directory returns non-synced without touching the graph.
    empty_dir = tmp_path / "empty_checkout"
    empty_dir.mkdir()
    no_files = await cg.ensure_fresh_sync(pool, empty_dir, scope=scope)
    assert no_files.synced is False
    assert no_files.files_changed == 0

    # Initial ensure_fresh_sync indexes repo and populates StatCache; second call hits cache.
    cache = _fresh.StatCache()
    fr1 = await cg.ensure_fresh_sync(pool, repo, scope=scope, stat_cache=cache)
    assert fr1.synced is True
    assert fr1.files_changed >= 8
    assert fr1.from_cache is False

    # Sync a second repo so `code_workspace_id = $1` evaluates FALSE on sibling rows in SQL cov.
    await cg.sync_workspace(pool, repo, repo_key="sibling_repo", workspace="main")

    # resolve_repo_root finds stored root_path when explicit_root is None OR non-existent.
    assert (
        await _fresh.resolve_repo_root(pool, repo_key=repo_key, explicit_root=None)
        == repo.resolve()
    )
    assert (
        await _fresh.resolve_repo_root(pool, repo_key=repo_key, explicit_root=tmp_path / "absent")
        == repo.resolve()
    )

    # Empty FILE node returns empty outline cleanly.
    empty_file_det = await cg.get_node(pool, "python/app/__init__.py", repo_key=repo_key)
    assert empty_file_det is not None
    assert empty_file_det.symbol.kind == "FILE"
    assert empty_file_det.members == ()

    fr2 = await cg.ensure_fresh_sync(pool, repo, scope=scope, stat_cache=cache)
    assert fr2.synced is False
    assert fr2.from_cache is True

    # Two-phase 0-change short-circuit without StatCache skips write tx cleanly.
    fr_no_cache = await cg.ensure_fresh_sync(pool, repo, scope=scope)
    assert fr_no_cache.synced is False
    assert fr_no_cache.from_cache is False

    # Add a referenced private helper, a dead private helper, and a >40-line class to service.py.
    svc_path = repo / "python" / "app" / "service.py"
    big_lines = "\n".join(f"    def m_{i}(self):\n        return {i}" for i in range(25))
    svc_path.write_text(
        svc_path.read_text(encoding="utf-8")
        + "\ndef _used_helper():\n    return 7\n"
        + "\ndef _dead_helper():\n    return 99\n"
        + "\ndef invoke_helper():\n    return _used_helper()\n"
        + f"\nclass LargeBox:\n{big_lines}\n",
        encoding="utf-8",
    )
    fr3 = await cg.ensure_fresh_sync(pool, repo, scope=scope, stat_cache=cache)
    assert fr3.synced is True
    assert fr3.files_changed == 1
    assert fr3.from_cache is False

    # Large container (>40 lines) returns member outline with empty snippet.
    large_det = await cg.get_node(pool, "LargeBox", repo_key=repo_key, include_code=True)
    assert large_det is not None
    assert large_det.is_container is True
    assert large_det.snippet == ""
    assert len(large_det.members) >= 25

    # find_affected identifies changed_symbols, unreferenced private helper, and suggested commands.
    aff = await cg.find_affected(pool, ["python/app/service.py"], repo_key=repo_key)
    changed_names = {s.name for s in aff.changed_symbols}
    dead_names = {s.name for s in aff.unreferenced_changed}
    assert "_dead_helper" in changed_names
    assert "_dead_helper" in dead_names
    assert "_used_helper" not in dead_names
    assert any("ruff check" in cmd for cmd in aff.suggested_commands)

    # Delete-only sync (0 modified files, 1 deleted file) exercises delete-only two-phase path.
    (repo / "docs" / "guide.md").unlink()
    fr_del = await cg.ensure_fresh_sync(pool, repo, scope=scope, stat_cache=cache)
    assert fr_del.synced is True
    assert fr_del.files_changed == 1

    # fetch_neighbor_sources on valid & missing repos + caller_scope filtering.
    test_callers, _ = await cg.find_callers(
        pool, "run_query", repo_key=repo_key, caller_scope="tests"
    )
    assert any(c.name == "test_run" for c in test_callers)
    srcs = await _inspect.fetch_neighbor_sources(
        pool,
        scope=cg.WorkspaceScope(repo_key=repo_key),
        file_paths=[c.file_path for c in test_callers],
    )
    assert "tests/unit/test_service.py" in srcs
    assert (
        await _inspect.fetch_neighbor_sources(
            pool, scope=cg.WorkspaceScope(repo_key="nope"), file_paths=["a.py"]
        )
        == {}
    )

    # QueryLog telemetry + SQL predicate coverage (multi-repo + backdated old created_at).
    await _usage.record_query_log(
        pool,
        _usage.QueryLogEntry(
            repo_key=repo_key,
            workspace="main",
            surface="mcp",
            tool_name="pgdorm_cg_explore",
            query_text="run_query",
            sync_ms=4,
            query_ms=11,
            result_count=2,
        ),
    )
    await _usage.record_query_log(
        pool,
        _usage.QueryLogEntry(
            repo_key=repo_key,
            workspace="main",
            surface="cli",
            tool_name="explore",
            query_text="missing_q",
            is_empty=True,
            query_ms=5,
        ),
    )
    await _usage.record_query_log(
        pool,
        _usage.QueryLogEntry(
            repo_key="other_repo",
            workspace="main",
            surface="mcp",
            tool_name="pgdorm_cg_search",
            query_text="other",
        ),
    )
    old_id_row = await pool.one(
        pg.insert(cg.QueryLog)
        .values(
            cg.QueryLog(
                repo_key=repo_key,
                workspace="main",
                surface="cli",
                tool_name="old_tool",
                query_text="ancient",
                created_at=datetime.now(tz=UTC) - timedelta(days=90),
            )
        )
        .returning(cg.QueryLog.query_log_id)
    )
    assert old_id_row is not None

    stats_rep = await cg.fetch_usage_stats(
        pool, repo_key=repo_key, days=7, known_tools=("pgdorm_cg_explore", "pgdorm_cg_audit")
    )
    assert stats_rep.total_calls == 2
    assert stats_rep.mcp_calls == 1
    assert stats_rep.cli_calls == 1
    assert stats_rep.empty_calls == 1
    assert stats_rep.unused_tools == ("pgdorm_cg_audit",)
    assert ("explore", "missing_q", 1) in stats_rep.top_missed_queries

    # CLI stats, --no-sync, --scope, --show-snippets, and FILE outline node.
    dsn = pool.dsn

    async def run_cli_cmd(*argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        rc = await _cli.run_cli(list(argv), out_stream=out, err_stream=err)
        return rc, out.getvalue(), err.getvalue()

    rc, out, _ = await run_cli_cmd("stats", "--days", "7", "--root", str(repo), "--dsn", dsn)
    assert rc == 0
    assert "Per-Tool Breakdown" in out
    rc, out, _ = await run_cli_cmd(
        "node", "python/app/service.py", "--root", str(repo), "--dsn", dsn
    )
    assert rc == 0
    assert "## Outline" in out
    rc, out, _ = await run_cli_cmd(
        "callers",
        "run_query",
        "--scope",
        "tests",
        "--show-snippets",
        "--no-sync",
        "--root",
        str(repo),
        "--dsn",
        dsn,
    )
    assert rc == 0
    assert "test_run" in out
    rc, out, _ = await run_cli_cmd(
        "callees", "run_query", "--show-snippets", "--no-sync", "--root", str(repo), "--dsn", dsn
    )
    assert rc == 0
    assert "Callees of run_query" in out
    # Unknown repo without --root exercises _maybe_auto_sync_cli returning None cleanly.
    rc, out, _ = await run_cli_cmd("query", "x", "--repo-key", "no_such_repo_cli", "--dsn", dsn)
    assert rc == 0
    assert "no matches found" in out

    # MCP auto-sync, project_path, scope/show_snippets, and diff=True error/success paths.
    def _req(rid: int, name: str, args: dict[str, object]) -> dict[str, object]:
        return {
            "jsonrpc": "2.0",
            "id": rid,
            "method": "tools/call",
            "params": {"name": name, "arguments": args},
        }

    mcp_ok = await _mcp.dispatch_mcp_message(
        _req(
            1,
            "pgdorm_cg_callers",
            {
                "symbol": "run_query",
                "scope": "tests",
                "show_snippets": True,
                "project_path": str(repo),
            },
        ),
        pool=pool,
        repo_key=repo_key,
        stat_cache=cache,
    )
    assert mcp_ok["result"]["isError"] is False
    assert "[cg: main |" in mcp_ok["result"]["content"][0]["text"]

    mcp_callees = await _mcp.dispatch_mcp_message(
        _req(
            2,
            "pgdorm_cg_callees",
            {"symbol": "run_query", "show_snippets": True, "auto_sync": False},
        ),
        pool=pool,
        repo_key=repo_key,
    )
    assert mcp_callees["result"]["isError"] is False

    # Zero-arg pgdorm_cg_affected (diff=True) with hermetic git shim succeeds cleanly.
    bin_dir = tmp_path / "mcp_vcs_bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    git_shim = bin_dir / "git"
    git_shim.write_text(
        f"#!{sys.executable}\n"
        'print("--- a/python/app/service.py")\n'
        'print("+++ b/python/app/service.py")\n'
        'print("@@ -5,0 +5,3 @@")\n',
        encoding="utf-8",
    )
    git_shim.chmod(git_shim.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    monkeypatch.setenv("PATH", str(bin_dir))
    mcp_diff_ok = await _mcp.dispatch_mcp_message(
        _req(30, "pgdorm_cg_affected", {}),
        pool=pool,
        repo_key=repo_key,
        root=repo,
        stat_cache=cache,
    )
    assert mcp_diff_ok["result"]["isError"] is False
    assert "run_query" in mcp_diff_ok["result"]["content"][0]["text"]

    # affected with diff=False and no files -> returns empty affected report cleanly.
    mcp_empty_aff = await _mcp.dispatch_mcp_message(
        _req(3, "pgdorm_cg_affected", {"diff": False, "auto_sync": False}),
        pool=pool,
        repo_key=repo_key,
    )
    assert mcp_empty_aff["result"]["isError"] is False
    assert "changed: (none)" in mcp_empty_aff["result"]["content"][0]["text"]

    # affected with diff=True when no repo root can be resolved -> isError=True.
    mcp_no_root_aff = await _mcp.dispatch_mcp_message(
        _req(4, "pgdorm_cg_affected", {"diff": True, "auto_sync": False}),
        pool=pool,
        repo_key="unknown_repo_for_diff",
    )
    assert mcp_no_root_aff["result"]["isError"] is True

    # invalid project_path directory -> isError=True.
    mcp_bad_path = await _mcp.dispatch_mcp_message(
        _req(
            5, "pgdorm_cg_explore", {"query": "run_query", "project_path": str(tmp_path / "nope")}
        ),
        pool=pool,
        repo_key=repo_key,
    )
    assert mcp_bad_path["result"]["isError"] is True
