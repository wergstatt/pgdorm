"""Live PostgreSQL integration tests for auto-sync freshness, outlines, and usage stats."""

import importlib
import io
import stat
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

import pgdorm as pgd
import pgdorm.codegraph as cg
from pgdorm.testing import TestDB
from tests.integration.codegraph._helpers import write_fixture_repo

_cli: Any = importlib.import_module("pgdorm.codegraph._cli._app")
_mcp: Any = importlib.import_module("pgdorm.codegraph._cli._mcp")
_fresh: Any = importlib.import_module("pgdorm.codegraph._query._freshness")
_inspect: Any = importlib.import_module("pgdorm.codegraph._query._inspect")
_usage: Any = importlib.import_module("pgdorm.codegraph._sync._usage")

pytestmark = pytest.mark.integration


async def test_autosync_outline_dead_helpers_and_usage_stats_live(
    pg_db: TestDB,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool = pg_db
    repo = tmp_path / "dx_repo"
    repo.mkdir()
    write_fixture_repo(repo)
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

    # Single-repo DB auto-resolves MCP calls when server repo_key is empty (no --root).
    mcp_single_fallback = await _mcp.dispatch_mcp_message(
        {
            "jsonrpc": "2.0",
            "id": 90,
            "method": "tools/call",
            "params": {
                "name": "pgdorm_cg_search",
                "arguments": {"query": "run_query", "auto_sync": False},
            },
        },
        pool=pool,
        repo_key="",
    )
    assert mcp_single_fallback["result"]["isError"] is False
    assert "run_query" in mcp_single_fallback["result"]["content"][0]["text"]

    # Sync a second repo so `code_workspace_id = $1` evaluates FALSE on sibling rows in SQL cov.
    await cg.sync_workspace(pool, repo, repo_key="sibling_repo", workspace="main")

    # Multi-repo DB with empty repo_key and no project_path returns actionable context error.
    mcp_ambiguous_repo = await _mcp.dispatch_mcp_message(
        {
            "jsonrpc": "2.0",
            "id": 91,
            "method": "tools/call",
            "params": {
                "name": "pgdorm_cg_search",
                "arguments": {"query": "run_query", "auto_sync": False},
            },
        },
        pool=pool,
        repo_key="",
    )
    assert mcp_ambiguous_repo["result"]["isError"] is True
    assert "No repository context" in mcp_ambiguous_repo["result"]["content"][0]["text"]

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
    assert all(s.kind != "FILE" for s in aff.changed_symbols)
    assert "_dead_helper" in changed_names
    assert "_dead_helper" in dead_names
    assert "_used_helper" not in dead_names
    assert any("ruff check" in cmd for cmd in aff.suggested_commands)

    # Line-span find_affected checks ONLY overlapping symbols for unreferenced dead helpers.
    aff_span = await cg.find_affected(pool, ["python/app/service.py:5-8"], repo_key=repo_key)
    assert "run_query" in {s.name for s in aff_span.changed_symbols}
    assert "_dead_helper" not in {s.name for s in aff_span.unreferenced_changed}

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
        pgd.insert(cg.QueryLog)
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
    assert stats_rep.total_calls == 3
    assert stats_rep.mcp_calls == 2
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
