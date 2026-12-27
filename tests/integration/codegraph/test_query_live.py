"""Live PostgreSQL integration tests for codegraph CoW overlay queries, CLI, and MCP."""

import importlib
import io
import json
from pathlib import Path
from typing import Any

import pytest

import pgdorm.codegraph as cg
from pgdorm.testing import TestDB
from tests.integration.codegraph._helpers import write_fixture_repo as _write_fixture_repo

_cli: Any = importlib.import_module("pgdorm.codegraph._cli._app")
_freshness: Any = importlib.import_module("pgdorm.codegraph._query._freshness")
_overlay: Any = importlib.import_module("pgdorm.codegraph._query._overlay")
_test_cmd: Any = importlib.import_module("pgdorm.codegraph._cli._test_cmd")
_usage: Any = importlib.import_module("pgdorm.codegraph._sync._usage")

pytestmark = pytest.mark.integration


async def test_unindexed_queries_return_empty_or_guidance(pg_db: TestDB, tmp_path: Path) -> None:
    pool = pg_db
    # Before init_codegraph, record_query_log and _try_live_selection absorb PostgresError.
    assert (
        await _test_cmd._try_live_selection(
            pool.dsn,
            tmp_path,
            ["a.py"],
            scope=cg.WorkspaceScope(repo_key="missing"),
            max_depth=2,
            diff_range="",
            auto_sync=False,
        )
        is None
    )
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
    assert stats_main.files_upserted >= 8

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

    # Subword snake_case + multi-token OR-ranked search never falsely returns empty.
    sub_matches, sub_total = await cg.search_symbols(
        pool, "label Widget nonexistent_token", repo_key=repo_key
    )
    assert sub_total >= 1
    assert any(m.name in ("Widget", "label_text") for m in sub_matches)
    # Punctuation-only query falls back to substring search cleanly.
    assert await cg.search_symbols(pool, "!!!", repo_key=repo_key) == ([], 0)

    # Empty/missing symbol lookups return empty cleanly.
    assert await cg.get_node(pool, "   ", repo_key=repo_key) is None
    assert await cg.get_node(pool, "no_such_sym", repo_key=repo_key) is None
    assert await cg.get_node(pool, "Missing.method", repo_key=repo_key) is None
    assert await cg.find_callers(pool, "no_such_sym", repo_key=repo_key) == ([], 0)
    assert "No symbols matched" in await cg.explore_area(
        pool, "zzz_none", scope=cg.WorkspaceScope(repo_key=repo_key)
    )

    # Suffix Class.method lookup resolves directly via pg_trgm index.
    suffix_py = await cg.get_node(pool, "Pool.execute", repo_key=repo_key)
    assert suffix_py is not None
    assert suffix_py.symbol.name == "execute"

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

    cls_detail = await cg.get_node(pool, "Pool", repo_key=repo_key, include_code=True)
    assert cls_detail is not None
    assert cls_detail.is_container is True
    assert "class Pool" in cls_detail.snippet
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
    # Grouped pagination returns distinct non-overlapping callers across pages.
    p0, p0_total = await cg.find_callers(
        pool, "run_query", repo_key=repo_key, page=cg.PageSpec(limit=1, offset=0)
    )
    p1, p1_total = await cg.find_callers(
        pool, "run_query", repo_key=repo_key, page=cg.PageSpec(limit=1, offset=1)
    )
    assert p0_total == c_total
    assert p1_total == c_total
    assert {c.symbol_key for c in p0}.isdisjoint({c.symbol_key for c in p1})
    callees, ce_total = await cg.find_callees(pool, "run_query", repo_key=repo_key)
    assert ce_total >= 1
    assert any(c.name in ("Widget", "execute", "Pool", "select") for c in callees)

    # Explore shows short-container snippet + callable snippet + neighborhood.
    explored = await cg.explore_area(
        pool, "run_query", scope=cg.WorkspaceScope(repo_key=repo_key), limit=3
    )
    assert "Explore 'run_query'" in explored
    assert "run_query" in explored
    explored_cls = await cg.explore_area(
        pool, "Pool", scope=cg.WorkspaceScope(repo_key=repo_key), limit=2
    )
    assert "class Pool" in explored_cls

    # Impact traversal crosses self.m() CALLS, PG_COLUMN -> PG_TABLE, READS_TABLE, and DOCUMENTS.
    imp_wire = await cg.compute_impact(pool, "_send_wire", repo_key=repo_key, max_depth=5)
    assert any(s.name == "execute" for s in imp_wire.impacted)
    assert any(s.name == "run_query" for s in imp_wire.impacted)
    assert "tests/unit/test_service.py" in imp_wire.unit_tests

    imp_col = await cg.compute_impact(pool, "Widget.label_text", repo_key=repo_key, max_depth=4)
    assert any(s.name == "Widget" for s in imp_col.impacted)
    assert "tests/unit/test_service.py" in imp_col.unit_tests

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

    # Affected maps changed Python, example, and doc files to unit/integration/docs tests.
    aff = await cg.find_affected(
        pool,
        ["./python/pgdorm/runtime.py", "python/app/schema.py", "examples/widget_demo.py"],
        repo_key=repo_key,
        max_depth=5,
    )
    assert "tests/unit/test_service.py" in aff.unit_tests
    assert "tests/integration/test_live.py" in aff.integration_tests
    assert "tests/docs/test_examples.py -k widget_demo" in aff.docs_tests
    assert any(d.file_path == "docs/guide.md" for d in aff.affected_docs)

    aff_doc = await cg.find_affected(pool, ["docs/guide.md"], repo_key=repo_key, max_depth=2)
    assert "tests/docs/test_docsgen.py" in aff_doc.docs_tests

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
    # Tombstoned/deleted test in changed_files is excluded from runnable targets.
    ov_aff_del = await cg.find_affected(
        pool, ["tests/integration/test_live.py"], repo_key=repo_key, workspace="feat"
    )
    assert ov_aff_del.changed_files == ("tests/integration/test_live.py",)
    assert ov_aff_del.integration_tests == ()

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
    assert await cg.get_node(pool, "Pool", repo_key=repo_key) is not None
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
    # Suffix, punctuation-only substring, and overlay impact on multi-repo DB cover FALSE arms.
    assert await cg.get_node(pool, "Pool.execute", repo_key=repo_key) is not None
    dot_hits, dot_total = await cg.search_symbols(pool, ".", repo_key=repo_key)
    assert dot_total >= 1
    assert dot_hits
    slash_hits, slash_total = await cg.search_symbols(pool, "/", repo_key=repo_key)
    assert slash_total >= 1
    assert slash_hits
    ws_main = await _overlay.resolve_workspace(pool, repo_key=repo_key, workspace="main")
    assert ws_main is not None
    assert await _overlay.fetch_nodes_by_files(pool, ws_main, []) == {}
    # StatCache update on 0-change freshness pass (against untouched other_repo).
    sc = _freshness.StatCache()
    fresh_res = await _freshness.ensure_fresh_sync(
        pool, other_repo, scope=cg.WorkspaceScope(repo_key=other_repo.name), stat_cache=sc
    )
    assert fresh_res.synced is False
    assert (
        await cg.compute_impact(pool, "Widget", repo_key=repo_key, workspace="feat", max_depth=2)
    ).impacted

    # Revert service.py back to main hash -> overlay shrinks to empty (0 overlay files).
    service_path.write_text(orig_service, encoding="utf-8")
    live_test.write_text(orig_live, encoding="utf-8")
    stats_rev = await cg.sync_workspace(pool, repo, repo_key=repo_key, workspace="feat")
    assert stats_rev.files_deleted == 2
    st_empty_ov = await cg.codegraph_status(pool, repo_key=repo_key, workspace="feat")
    assert st_empty_ov.overlay_file_count == 0
    assert (await cg.compute_impact(pool, "Widget", repo_key=repo_key, workspace="feat")).impacted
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
    assert dsn is not None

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

    # Selective test CLI against live PostgreSQL (--dry-run, --node-ids, --json).
    rc, out, _ = await run(
        [
            "test",
            "python/app/schema.py",
            "--tier",
            "unit",
            "--node-ids",
            "--dry-run",
            "--root",
            str(repo),
            "--dsn",
            dsn,
        ]
    )
    assert rc == 0
    assert "tests/unit/test_service.py::test_run" in out

    # Live test CLI with --no-sync and --dry-run --json.
    rc, out, _ = await run(
        [
            "test",
            "python/app/schema.py",
            "--tier",
            "all",
            "--dry-run",
            "--no-sync",
            "--json",
            "--root",
            str(repo),
            "--dsn",
            dsn,
        ]
    )
    assert rc == 0
    payload = json.loads(out)
    assert payload["source"] == "live"
    assert "tests/unit/test_service.py" in payload["unit_tests"]
    assert "tests/integration/test_live.py" in payload["integration_tests"]

    # Invalid tier in CLI test subcommand fails fast via Typer validation (exit 2).
    rc_bad, _, err_bad = await run(["test", "--tier", "bogus", "--root", str(repo)])
    assert rc_bad == 2
    assert "--tier" in err_bad

    # Query failure against unreachable DSN falls back gracefully to None.
    assert (
        await _test_cmd._try_live_selection(
            "postgresql://127.0.0.1:1/bad",
            repo,
            ["python/app/schema.py"],
            scope=cg.WorkspaceScope(repo_key=repo_key),
            max_depth=2,
            diff_range="",
            auto_sync=False,
        )
        is None
    )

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
        _call(8, "pgdorm_cg_trace", {"source": "run_query", "target": "_send_wire"}),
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
