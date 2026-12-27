"""Live PostgreSQL edge-case tests for CodeGraph CLI, freshness, overlays, telemetry, and usage."""

import importlib
import io
from pathlib import Path

import pytest

import pgdorm.codegraph as cg
from pgdorm.testing import TestDB
from tests.integration.codegraph._helpers import write_fixture_repo

_cli = importlib.import_module("pgdorm.codegraph._cli._app")
_outline = importlib.import_module("pgdorm.codegraph._query._outline")
_overlay = importlib.import_module("pgdorm.codegraph._query._overlay")
_usage = importlib.import_module("pgdorm.codegraph._sync._usage")
_writes = importlib.import_module("pgdorm.codegraph._sync._writes")

pytestmark = pytest.mark.integration


async def test_codegraph_live_edge_cases(pg_db: TestDB, tmp_path: Path) -> None:
    pool = pg_db
    await cg.init_codegraph(pool)

    # 1. Unknown command fails fast at Typer parse time (exit 2); connected error exits 1.
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    rc = await _cli.run_cli(
        ["bogus-cmd", "--dsn", pool.dsn, "--repo-key", "edge_cli", "--no-sync"],
        out_stream=out_buf,
        err_stream=err_buf,
    )
    assert rc == 2
    assert "No such command" in err_buf.getvalue()

    err_rt = io.StringIO()
    rc_rt = await _cli.run_cli(
        [
            "affected",
            "--diff",
            "--root",
            str(tmp_path / "nonexistent_diff_root"),
            "--dsn",
            pool.dsn,
            "--repo-key",
            "edge_cli",
            "--no-sync",
        ],
        out_stream=io.StringIO(),
        err_stream=err_rt,
    )
    assert rc_rt == 1
    assert "Error:" in err_rt.getvalue()

    # 2. Repo with ensure_fresh_sync(stat_cache=None) on cold sync and incremental sync.
    repo = tmp_path / "edge_repo"
    repo.mkdir()
    write_fixture_repo(repo)
    repo_key = repo.name
    scope = cg.WorkspaceScope(repo_key=repo_key)

    cold = await cg.ensure_fresh_sync(pool, repo, scope=scope, stat_cache=None)
    assert cold.synced is True
    assert cold.files_changed >= 1

    schema_file = repo / "python" / "app" / "schema.py"
    schema_file.write_text(
        schema_file.read_text(encoding="utf-8") + "\nEXTRA_FLAG = True\n",
        encoding="utf-8",
    )
    inc = await cg.ensure_fresh_sync(pool, repo, scope=scope, stat_cache=None)
    assert inc.synced is True
    assert inc.files_changed >= 1

    # 3. compute_impact, find_callees, and viz impact mode on a nonexistent symbol.
    empty_imp = await cg.compute_impact(pool, "no_such_symbol_xyz", repo_key=repo_key)
    assert empty_imp.focal_symbols == ()
    callees, total_callees = await cg.find_callees(pool, "no_such_symbol_xyz", repo_key=repo_key)
    assert callees == []
    assert total_callees == 0
    empty_dot = await cg.render_codegraph_viz(
        pool,
        scope=scope,
        options=cg.VizOptions(mode="impact", target="no_such_symbol_xyz", fmt="dot"),
    )
    assert "digraph" in empty_dot

    # 4. sync_workspace with explicit paths bypasses incremental seed.
    scoped_stats = await cg.sync_workspace(
        pool, repo, repo_key=repo_key, workspace="paths-ws", paths=["python/app/schema.py"]
    )
    assert scoped_stats.files_unchanged == 1

    # 5. Overlay masking base file outline, container members, and tombstoned file sources.
    schema_file.write_text(
        "import pgdorm as pgd\n\nclass Widget(pgd.Table):\n    widget_id: int\n    label: str\n",
        encoding="utf-8",
    )
    models_file = repo / "python" / "pgdorm" / "models.py"
    models_file.unlink()
    await cg.sync_workspace(pool, repo, repo_key=repo_key, workspace="overlay-ws")

    file_det = await cg.get_node(
        pool, "python/app/schema.py", repo_key=repo_key, workspace="overlay-ws"
    )
    assert file_det is not None
    assert any(m.name == "Widget" for m in file_det.members)

    cls_det = await cg.get_node(pool, "Widget", repo_key=repo_key, workspace="overlay-ws")
    assert cls_det is not None
    assert any(m.name == "label" for m in cls_det.members)

    ws_overlay = await _overlay.resolve_workspace(pool, repo_key=repo_key, workspace="overlay-ws")
    assert ws_overlay is not None
    tomb_sources = await _outline.fetch_file_sources(pool, ws_overlay, ["python/pgdorm/models.py"])
    assert "python/pgdorm/models.py" not in tomb_sources

    # 6. ingest_churn_hotspots returns 0 when no matching function/method rows exist.
    zero_hotspots = await cg.ingest_churn_hotspots(
        pool, repo_key=repo_key, churn={"python/app/no_such_file.py": 5}
    )
    assert zero_hotspots == 0

    # 7. Query usage log with empty query_text (is_empty=True) and error call (is_error=True).
    assert await _usage.record_query_log(
        pool,
        _usage.QueryLogEntry(
            repo_key=repo_key,
            workspace="main",
            surface="cli",
            tool_name="query",
            query_text="",
            is_empty=True,
            is_error=False,
        ),
    )
    assert await _usage.record_query_log(
        pool,
        _usage.QueryLogEntry(
            repo_key=repo_key,
            workspace="main",
            surface="mcp",
            tool_name="pgdorm_cg_node",
            query_text="bad",
            is_empty=False,
            is_error=True,
        ),
    )
    usage_rep = await cg.fetch_usage_stats(pool, repo_key=repo_key, days=7)
    assert usage_rep.empty_calls >= 1
    assert usage_rep.error_calls >= 1

    # 8. Overlay-only repo (no base workspace): load_effective_seed base_id=None & missing ws.
    only_overlay_repo = "overlay_only_repo"
    await cg.sync_workspace(
        pool,
        repo,
        repo_key=only_overlay_repo,
        workspace="feat-only",
        paths=["python/app/schema.py"],
    )
    seed_feat = await _writes.load_effective_seed(
        pool, repo_key=only_overlay_repo, workspace="feat-only"
    )
    assert seed_feat is not None
    assert "python/app/schema.py" in seed_feat[0]
    seed_none = await _writes.load_effective_seed(
        pool, repo_key=only_overlay_repo, workspace="other-missing-ws"
    )
    assert seed_none is None
