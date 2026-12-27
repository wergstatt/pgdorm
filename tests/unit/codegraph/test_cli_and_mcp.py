"""Unit tests for codegraph CLI formatting and MCP JSON-RPC dispatch."""

import importlib
import io
import json
from typing import Any

import pytest

import pgdorm.codegraph as cg
from pgdorm._compat import frozendict
from tests.unit.codegraph._helpers import _sym

_fmt: Any = importlib.import_module("pgdorm.codegraph._cli._format")
_fmt_graph: Any = importlib.import_module("pgdorm.codegraph._cli._format")
_mcp: Any = importlib.import_module("pgdorm.codegraph._cli._mcp")
_mcp_exec: Any = importlib.import_module("pgdorm.codegraph._cli._mcp")
_cli: Any = importlib.import_module("pgdorm.codegraph._cli._app")

GraphStatus = cg.GraphStatus
NodeDetail = cg.NodeDetail
ImpactResult = cg.ImpactResult
AffectedResult = cg.AffectedResult
TraceStep = cg.TraceStep
TraceResult = cg.TraceResult
SyncStats = cg.SyncStats


def _status(
    *,
    workspace: str = "main",
    is_base: bool = True,
    indexed: bool = True,
    overlay_file_count: int = 0,
    tombstone_count: int = 0,
    fallback_to_base: bool = False,
) -> cg.GraphStatus:
    return GraphStatus(
        repo_key="demo",
        root_path="/repo" if indexed else "",
        workspace=workspace,
        is_base=is_base,
        indexed=indexed,
        file_count=5 if indexed else 0,
        node_count=10 if indexed else 0,
        edge_count=12 if indexed else 0,
        overlay_file_count=overlay_file_count,
        tombstone_count=tombstone_count,
        fallback_to_base=fallback_to_base,
    )


def test_truncation_pagination_and_formatters() -> None:
    assert _fmt.truncate_output("short", max_length=100) == "short"
    with_newlines = ("line\n" * 40).rstrip("\n")
    cut_nl = _fmt.truncate_output(with_newlines, max_length=100)
    assert cut_nl.endswith("\n\n... (output truncated)")
    assert len(cut_nl) < len(with_newlines) + 30
    no_nl = "x" * 120
    cut_hard = _fmt.truncate_output(no_nl, max_length=50)
    assert cut_hard == f"{'x' * 50}\n\n... (output truncated)"

    assert _fmt.format_pagination_footer(5, 5, "items") == ""
    assert _fmt.format_pagination_footer(2, 10, "items") == (
        "Showing 2 of 10 items; pass limit/offset to paginate."
    )
    assert _fmt.format_pagination_footer(3, 10, "items", offset=2) == (
        "Showing 3-5 of 10 items; pass limit/offset to paginate."
    )
    assert _fmt.format_pagination_footer(0, 10, "items", offset=10) == (
        "Showing 10-10 of 10 items; pass limit/offset to paginate."
    )

    stats = SyncStats(
        workspace="feat",
        is_base=False,
        files_upserted=1,
        files_tombstoned=1,
        files_deleted=0,
        files_unchanged=2,
        symbols_written=4,
        edges_written=3,
    )
    assert "overlay" in _fmt.format_sync_stats(stats, repo_key="demo")
    unindexed = _status(indexed=False)
    assert "not indexed yet" in _fmt.format_status(unindexed)
    assert "pgdorm_cg_search" in _fmt.format_status(unindexed, surface="mcp")
    indexed = _status(workspace="feat", is_base=False, overlay_file_count=2, tombstone_count=1)
    assert "workspace: feat (overlay)" in _fmt.format_status(indexed)
    fallback_st = _status(workspace="ws-new", is_base=False, fallback_to_base=True)
    assert "uninitialized overlay; reading base 'main'" in _fmt.format_status(fallback_st)
    base_st = _status(overlay_file_count=5)
    assert "workspace: main (base)" in _fmt.format_status(base_st)

    assert "no matches found" in _fmt.format_symbol_list([], 0, header="H")
    single = _fmt.format_symbol_list(
        [
            _sym("alpha", path="a.py", edge_kind="CALLS", line=12),
            _sym("alpha", path="a.py", edge_kind="CALLS", line=9),
            _sym("beta", path="a.py", edge_kind="CALLS", line=20),
        ],
        4,
        header="H",
        noun="callers",
    )
    assert "alpha @L9,L12 [CALLS], beta @L20 [CALLS]" in single
    assert "Showing 2 of 4 callers" in single

    callees_fmt = _fmt.format_symbol_list(
        [_sym("beta", path="python/tgt.py", start=40, edge_kind="CALLS", line=383)],
        1,
        header="Callees",
        noun="callees",
    )
    assert "beta [CALLS] -> python/tgt.py:40-42 (called @L383)" in callees_fmt
    callees_nolines = _fmt.format_symbol_list(
        [_sym("gamma", path="python/tgt.py", start=10, edge_kind="", line=0)],
        1,
        header="Callees",
        noun="callees",
    )
    assert "gamma -> python/tgt.py:10-12" in callees_nolines
    assert "(called" not in callees_nolines

    dupes = _fmt.format_symbol_list(
        [_sym("dup", path="a.py", line=2), _sym("dup", path="b.py", line=4)],
        2,
        header="H",
    )
    assert "- a.py: dup @L2" in dupes
    assert "- b.py: dup @L4" in dupes
    unique_list = _fmt.format_symbol_list(
        [_sym("uniq", path="a.py", line=2, edge_kind="CALLS")],
        1,
        header="H",
    )
    assert "pkg.uniq (FUNCTION) [CALLS] `a.py:2`" in unique_list

    assert "pgdorm-codegraph query" in _fmt.format_node_detail(
        None, symbol="missing", repo_key="demo", surface="cli"
    )
    assert "pgdorm_cg_search" in _fmt.format_node_detail(
        None, symbol="missing", repo_key="demo", surface="mcp"
    )
    container = NodeDetail(
        symbol=_sym("Widget", kind="CLASS", sig=""),
        snippet="",
        members=(_sym("run", kind="METHOD", sig="()", start=5),),
        callers=(
            _sym("caller_fn", path="python/c.py", edge_kind="REFERENCES", line=7),
            _sym("test_w", path="tests/unit/test_w.py", edge_kind="CALLS", line=3),
            _sym("DocW", path="docs/w.md", kind="DOC_SECTION", edge_kind="DOCUMENTS", line=2),
        ),
        callees=(_sym("callee_fn", path="d.py", edge_kind="CALLS", line=9),),
        is_container=True,
    )
    out_c = _fmt.format_node_detail(container, symbol="Widget", repo_key="demo")
    assert "## Members (1)" in out_c
    assert "## Code Callers (1)" in out_c
    assert "## Test Callers (1)" in out_c
    assert "## Doc References (1)" in out_c
    assert "## Callees (1)" in out_c

    # FILE outline formatting with complexity + caller counts.
    file_member_a = cg.SymbolMatch(
        symbol_key="py:a.fn_a",
        name="fn_a",
        qualified_name="a.fn_a",
        kind="FUNCTION",
        language="PYTHON",
        file_path="python/a.py",
        start_line=5,
        end_line=15,
        signature="(x: int) -> int",
        is_exported=True,
        cognitive_complexity=4,
    )
    file_member_b = _sym("CONST", path="python/a.py", kind="VARIABLE", sig="")
    doc_member = _sym(
        "Architecture", path="docs/arch.md", kind="DOC_SECTION", sig="## `Architecture` Guide"
    )
    file_det = NodeDetail(
        symbol=_sym("a.py", path="python/a.py", kind="FILE", sig=""),
        snippet="",
        members=(file_member_a, file_member_b, doc_member),
        callers=(),
        callees=(),
        is_container=True,
        member_caller_counts=frozendict({"py:a.fn_a": 3}),
        also_matched=(_sym("AltA", path="python/alt.py", qname="alt.AltA", start=12),),
    )
    file_out = _fmt.format_node_detail(file_det, symbol="python/a.py", repo_key="demo")
    assert "## Outline (3)" in file_out
    assert "L5-15 fn_a (FUNCTION) [c=4 callers=3]" in file_out
    assert "CONST (VARIABLE)" in file_out
    assert "## `Architecture` Guide" not in file_out
    assert "also matched: `alt.AltA` (python/alt.py:12)" in file_out

    # Callers & callees with inline source snippets (including out-of-range lines).
    snip_callers = _fmt.format_symbol_list(
        [
            _sym("alpha", path="python/a.py", edge_kind="CALLS", line=2),
            _sym("oob", path="python/a.py", edge_kind="CALLS", line=99),
            _sym("nolines", path="python/a.py", edge_kind="CALLS", line=0),
            _sym("nosrc", path="python/missing.py", edge_kind="CALLS", line=2),
        ],
        4,
        header="Callers",
        noun="callers",
        sources={"python/a.py": "l1\ndef alpha(): call()\nl3\n"},
    )
    assert "       2| def alpha(): call()" in snip_callers
    snip_callees = _fmt.format_symbol_list(
        [
            _sym("beta", path="python/tgt.py", start=2, edge_kind="CALLS", line=5),
            _sym("beta", path="python/tgt.py", start=2, edge_kind="REFERENCES", line=6),
            _sym("oob_tgt", path="python/tgt.py", start=99, edge_kind="CALLS", line=5),
            _sym("gamma", path="python/absent.py", start=2, edge_kind="CALLS", line=5),
        ],
        4,
        header="Callees",
        noun="callees",
        sources={"python/tgt.py": "l1\ndef beta(): pass\nl3\n"},
    )
    assert snip_callees.count("       2| def beta(): pass") == 1

    # Audit untransacted writes prioritize production python/ files ahead of examples/.
    audit_checks: Any = importlib.import_module("pgdorm.codegraph._query._audit")
    ex_fn = _sym("ex_fn", path="examples/demo.py")
    py_fn = _sym("py_fn", path="python/app/svc.py")
    tbl_a = _sym("TblA", path="python/app/m.py", kind="PG_TABLE")
    tbl_b = _sym("TblB", path="python/app/m.py", kind="PG_TABLE")
    node_map = {s.symbol_key: s for s in (ex_fn, py_fn, tbl_a, tbl_b)}
    edges = [
        audit_checks.EdgeView(
            file_path=src.file_path,
            source_key=src.symbol_key,
            target_key=tgt.symbol_key,
            edge_kind="WRITES_TABLE",
            line=ln,
            confidence=100,
            detail="",
        )
        for src in (ex_fn, py_fn)
        for ln, tgt in ((10, tbl_a), (11, tbl_b))
    ]
    findings = audit_checks.find_untransacted_writes(node_map, edges)
    assert findings[0].source.file_path == "python/app/svc.py"
    assert findings[-1].source.file_path == "examples/demo.py"

    callable_det = NodeDetail(
        symbol=_sym("fn", kind="FUNCTION"),
        snippet="   1| def fn(): pass",
        members=(),
        callers=(),
        callees=(),
        is_container=False,
    )
    assert "   1| def fn(): pass" in _fmt.format_node_detail(
        callable_det, symbol="fn", repo_key="demo"
    )
    no_code = NodeDetail(
        symbol=_sym("fn", kind="FUNCTION", sig=""),
        snippet="",
        members=(),
        callers=(),
        callees=(),
        is_container=False,
    )
    assert "```" not in _fmt.format_node_detail(no_code, symbol="fn", repo_key="demo")

    empty_imp = ImpactResult(
        focal_symbols=(), impacted=(), python_files=(),
        unit_tests=(), integration_tests=(), affected_docs=(), max_depth=4,
    )  # fmt: skip
    assert "not found" in _fmt_graph.format_impact(empty_imp, symbol="missing")
    many_py = tuple(f"python/m{i}.py" for i in range(25))
    many_docs = tuple(_sym(f"Doc{i}", path=f"docs/d{i}.md", kind="DOC_SECTION") for i in range(18))
    pop_imp = ImpactResult(
        focal_symbols=(_sym("fn"),),
        impacted=(_sym("caller"),),
        python_files=many_py,
        unit_tests=("tests/unit/test_x.py",),
        integration_tests=("tests/integration/test_y.py",),
        docs_tests=("tests/docs/test_docsgen.py",),
        affected_docs=many_docs,
        max_depth=4,
        hub_damped=("pgdorm.Table",),
    )
    imp_text = _fmt_graph.format_impact(pop_imp, symbol="fn")
    assert (
        "summary: unit=1 integration=1 docs_tests=1 docs=18 py=25 hub_damped=pgdorm.Table"
        in imp_text
    )
    assert "## Docs Tests (1)" in imp_text
    assert "## Affected Docs (18)" in imp_text
    assert "... (+5 more)" in imp_text
    assert "... (+3 more)" in imp_text
    assert imp_text.index("## Unit Tests") < imp_text.index("## Python Files")

    assert "pgdorm_cg_search" in _fmt_graph.format_impact(
        empty_imp, symbol="missing", surface="mcp"
    )

    aff = AffectedResult(
        changed_files=("a.py",),
        python_files=("a.py",),
        unit_tests=(),
        integration_tests=(),
        docs_tests=("tests/docs/test_examples.py -k demo",),
        affected_docs=(),
        max_depth=4,
        changed_symbols=(_sym("fn_changed", path="a.py"),),
        unreferenced_changed=(_sym("_dead_helper", path="a.py"),),
        suggested_commands=("uv run --no-sync ruff check a.py",),
        diff_range="@-",
    )
    aff_text = _fmt_graph.format_affected(aff)
    assert "[diff: @-]" in aff_text
    assert "summary: unit=0 integration=0 docs_tests=1 docs=0 py=1" in aff_text
    assert "changed: a.py" in aff_text
    assert "## Changed Symbols (1)" in aff_text
    assert "## Unreferenced Symbols (potential dead code) (1)" in aff_text
    assert "## Suggested Inner-Loop Commands" in aff_text

    # Trace formatter branches: missing source/target, no path, and found path with hops.
    assert "pgdorm-codegraph query" in _fmt_graph.format_trace(
        TraceResult(source=None, target=None, steps=(), found=False, max_depth=6),
        source="a",
        target="b",
        surface="cli",
    )
    assert "'b'" in _fmt_graph.format_trace(
        TraceResult(source=_sym("a"), target=None, steps=(), found=False, max_depth=6),
        source="a",
        target="b",
        surface="mcp",
    )
    assert "'a'" in _fmt_graph.format_trace(
        TraceResult(source=None, target=_sym("b"), steps=(), found=False, max_depth=6),
        source="a",
        target="b",
        surface="mcp",
    )
    assert _mcp_exec._direction_arg({"direction": "both"}) == "both"
    assert _mcp_exec._direction_arg({"direction": "forward"}) == "forward"
    assert _mcp_exec._direction_arg({"direction": "reverse"}) == "reverse"
    assert _mcp_exec._caller_scope_arg({}) == "all"
    assert _mcp_exec._caller_scope_arg({"scope": "code"}) == "code"
    assert _mcp_exec._caller_scope_arg({"scope": "tests"}) == "tests"
    assert _mcp_exec._caller_scope_arg({"scope": "docs"}) == "docs"
    with pytest.raises(ValueError, match="scope"):
        _mcp_exec._caller_scope_arg({"scope": "invalid"})
    assert _mcp_exec.opt_str_arg({}, "project_path") is None
    assert _mcp_exec.opt_str_arg({"project_path": "  "}, "project_path") is None
    assert _mcp_exec.opt_str_arg({"project_path": " /repo/ws "}, "project_path") == "/repo/ws"
    with pytest.raises(TypeError, match="project_path"):
        _mcp_exec.opt_str_arg({"project_path": 123}, "project_path")
    assert "No path found" in _fmt_graph.format_trace(
        TraceResult(source=_sym("a"), target=_sym("b"), steps=(), found=False, max_depth=4),
        source="a",
        target="b",
    )
    found_trace = TraceResult(
        source=_sym("a"),
        target=_sym("b"),
        steps=(
            TraceStep(symbol=_sym("a"), edge_kind="", line=0, depth=0),
            TraceStep(symbol=_sym("b"), edge_kind="CALLS", line=12, depth=1),
            TraceStep(symbol=_sym("c"), edge_kind="READS_TABLE", line=0, depth=2),
        ),
        found=True,
        max_depth=6,
    )
    tr_text = _fmt_graph.format_trace(found_trace, source="a", target="c")
    assert "(2 hop(s), max_depth=6)" in tr_text
    assert "--[CALLS @L12]-->" in tr_text
    assert "--[READS_TABLE]-->" in tr_text


async def test_mcp_protocol_and_error_handling() -> None:
    assert len(_mcp.MCP_TOOLS) == 10
    tool_names = {t["name"] for t in _mcp.MCP_TOOLS}
    assert tool_names == {
        "pgdorm_cg_explore",
        "pgdorm_cg_node",
        "pgdorm_cg_search",
        "pgdorm_cg_callers",
        "pgdorm_cg_callees",
        "pgdorm_cg_impact",
        "pgdorm_cg_affected",
        "pgdorm_cg_trace",
        "pgdorm_cg_schema",
        "pgdorm_cg_audit",
    }

    init_resp = await _mcp.dispatch_mcp_message(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize"}, pool=None, repo_key="demo"
    )
    assert init_resp["result"]["protocolVersion"] == _mcp.MCP_PROTOCOL_VERSION
    assert "pgdorm_cg_explore" in init_resp["result"]["instructions"]
    assert init_resp["result"]["serverInfo"]["version"] == "2"

    assert (
        await _mcp.dispatch_mcp_message(
            {"jsonrpc": "2.0", "method": "notifications/initialized"}, pool=None, repo_key="demo"
        )
        is None
    )
    ping_resp = await _mcp.dispatch_mcp_message(
        {"jsonrpc": "2.0", "id": 2, "method": "ping"}, pool=None, repo_key="demo"
    )
    assert ping_resp["result"] == {}

    list_resp = await _mcp.dispatch_mcp_message(
        {"jsonrpc": "2.0", "id": 3, "method": "tools/list"}, pool=None, repo_key="demo"
    )
    assert len(list_resp["result"]["tools"]) == 10

    for bad_msg, expected_code in (
        ({"jsonrpc": "2.0", "id": 4}, -32600),
        ({"jsonrpc": "2.0", "id": 5, "method": "nope"}, -32601),
        ({"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": "bad"}, -32602),
        ({"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": 123}}, -32602),
    ):
        resp = await _mcp.dispatch_mcp_message(bad_msg, pool=None, repo_key="demo")
        assert resp["error"]["code"] == expected_code
    no_pool = await _mcp.dispatch_mcp_message(
        {
            "jsonrpc": "2.0",
            "id": 8,
            "method": "tools/call",
            "params": {"name": "pgdorm_cg_search", "arguments": {"query": "x"}},
        },
        pool=None,
        repo_key="demo",
    )
    assert no_pool["result"]["isError"] is True

    raw_in = io.StringIO(
        "\n"
        "{not json}\n"
        "[1, 2]\n"
        '{"jsonrpc":"2.0","method":"notifications/initialized"}\n'
        '{"jsonrpc":"2.0","id":9,"method":"ping"}\n'
    )
    raw_out = io.StringIO()
    rc = await _mcp.serve_mcp(None, repo_key="demo", in_stream=raw_in, out_stream=raw_out)
    assert rc == 0
    replies = [json.loads(line) for line in raw_out.getvalue().splitlines()]
    assert replies[0]["error"]["code"] == -32700
    assert replies[1]["error"]["code"] == -32600
    assert replies[2]["id"] == 9
    assert replies[2]["result"] == {}


def test_codegraph_lazy_import_boundary() -> None:
    import os
    import subprocess
    import sys

    env = {k: v for k, v in os.environ.items() if not k.startswith(("COV_", "COVERAGE_"))}
    lazy_res = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys, pgdorm.codegraph; "
                "assert 'typer' not in sys.modules; "
                "assert 'rich' not in sys.modules"
            ),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert lazy_res.returncode == 0, lazy_res.stderr


async def test_cli_help_validation_and_missing_dsn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from typer.testing import CliRunner

    main_mod = importlib.import_module("pgdorm.codegraph.__main__")
    assert callable(main_mod.main)
    monkeypatch.delenv("PGDORM_CODEGRAPH_DSN", raising=False)
    out = io.StringIO()
    err = io.StringIO()
    assert await _cli.run_cli(["--help"], out_stream=out, err_stream=err) == 0
    assert await _cli.run_cli([], out_stream=out, err_stream=err) == 0
    assert await _cli.run_cli(["init"], out_stream=out, err_stream=err) == 1
    assert "PGDORM_CODEGRAPH_DSN" in err.getvalue()

    typer_mod: Any = importlib.import_module("pgdorm.codegraph._cli._typer_app")
    assert typer_mod.APP.pretty_exceptions_show_locals is False
    runner = CliRunner()
    for ok_argv in (
        ["--help"],
        ["-h"],
        ["explore", "--help"],
        ["callers", "--help"],
        ["test", "--help"],
        ["viz", "--help"],
        ["audit"],
    ):
        res = runner.invoke(typer_mod.APP, ok_argv)
        assert res.exit_code == 0, f"{ok_argv}: {res.output}"

    for bad_argv in (
        ["explore", "--limit"],
        ["explore", "--bogus"],
        ["audit", "unexpected_pos"],
        ["callers", "Pool", "--scope", "invalid"],
        ["trace", "a", "b", "--direction", "diagonal"],
        ["test", "--tier", "bogus"],
        ["viz", "--mode", "nope"],
        ["viz", "--format", "png"],
        ["bogus-cmd"],
    ):
        res_bad = runner.invoke(typer_mod.APP, bad_argv)
        assert res_bad.exit_code == 2, f"{bad_argv}: expected exit 2, got {res_bad.exit_code}"

    # _run_connected_action dispatches run_connected vs _execute_query_action
    class _FakePool:
        async def close(self) -> None:
            pass

    async def _fake_connect(*_a: object, **_kw: object) -> _FakePool:
        return _FakePool()

    calls: list[str] = []

    async def _fake_query(*_a: object, **_kw: object) -> int:
        calls.append("query")
        return 3

    async def _fake_conn_cb(*_a: object, **_kw: object) -> int:
        calls.append("connected")
        return 5

    monkeypatch.setattr(typer_mod.Pool, "connect", _fake_connect)
    monkeypatch.setattr(typer_mod, "_execute_query_action", _fake_query)
    from pathlib import Path

    scope_opts = typer_mod.ScopeOpts(dsn="postgresql://u:p@127.0.0.1:5432/db")
    ec = typer_mod.ExecCtx(
        scope=cg.WorkspaceScope(repo_key="r", workspace="main"),
        root=Path(),
        scope_opts=scope_opts,
        in_stream=io.StringIO(),
        out=io.StringIO(),
    )
    rc1 = await typer_mod._run_connected_action(
        typer_mod.CliAction(scope_opts=scope_opts, run_connected=_fake_conn_cb),
        ec,
        err=io.StringIO(),
    )
    rc2 = await typer_mod._run_connected_action(
        typer_mod.CliAction(scope_opts=scope_opts, run_connected=None),
        ec,
        err=io.StringIO(),
    )
    assert (rc1, rc2) == (5, 3)
    assert calls == ["connected", "query"]

    # Unreachable/failing ensure_database or Pool.connect returns exit code 1 cleanly.
    async def _fail_connect(*_a: object, **_kw: object) -> object:
        raise RuntimeError("connect refused")

    monkeypatch.setattr(typer_mod.Pool, "connect", _fail_connect)
    err_conn = io.StringIO()
    rc_err = await typer_mod._run_connected_action(
        typer_mod.CliAction(scope_opts=scope_opts, run_connected=_fake_conn_cb),
        ec,
        err=err_conn,
    )
    assert rc_err == 1
    assert "Error: connect refused" in err_conn.getvalue()


async def test_mcp_and_cli_query_log_records_realistic_elapsed_ms(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time
    from pathlib import Path

    typer_mod: Any = importlib.import_module("pgdorm.codegraph._cli._typer_app")

    # 1. MCP _call_tool records realistic elapsed query_ms (t1 - t0, not t1 + t0)
    mcp_logged: list[Any] = []

    async def _rec_mcp(_pool: object, entry: object) -> None:
        mcp_logged.append(entry)

    async def _fast_handler(_ctx: object) -> str:
        return "ok"

    async def _resolve_ctx(*_a: object, **_kw: object) -> tuple[cg.WorkspaceScope, None]:
        return cg.WorkspaceScope(repo_key="demo", workspace="main"), None

    monkeypatch.setattr(_mcp, "record_query_log", _rec_mcp)
    monkeypatch.setattr(_mcp, "_resolve_context", _resolve_ctx)
    monkeypatch.setitem(_mcp._TOOL_HANDLERS, "pgdorm_cg_search", _fast_handler)
    t_mcp = time.monotonic()
    resp = await _mcp.dispatch_mcp_message(
        {
            "jsonrpc": "2.0",
            "id": 42,
            "method": "tools/call",
            "params": {
                "name": "pgdorm_cg_search",
                "arguments": {"query": "Pool", "auto_sync": False},
            },
        },
        pool=object(),
        repo_key="demo",
    )
    elapsed_mcp = int((time.monotonic() - t_mcp) * 1000)
    assert resp["result"]["isError"] is False
    assert len(mcp_logged) == 1
    assert 0 <= mcp_logged[0].query_ms <= elapsed_mcp + 500

    # 2. CLI _execute_query_action records realistic elapsed query_ms
    cli_logged: list[Any] = []

    async def _rec_cli(_pool: object, entry: object) -> None:
        cli_logged.append(entry)

    async def _run_q(_pool: object, _ec: object) -> str:
        return "cli-ok"

    monkeypatch.setattr(typer_mod, "record_query_log", _rec_cli)
    scope_opts = typer_mod.ScopeOpts(dsn="postgresql://u:p@127.0.0.1:5432/db")
    out_buf = io.StringIO()
    ec = typer_mod.ExecCtx(
        scope=cg.WorkspaceScope(repo_key="demo", workspace="main"),
        root=Path(),
        scope_opts=scope_opts,
        in_stream=io.StringIO(),
        out=out_buf,
    )
    action = typer_mod.CliAction(
        scope_opts=scope_opts,
        no_sync=True,
        query_tool="search",
        query_text="Pool",
        run_query=_run_q,
    )
    t_cli = time.monotonic()
    rc = await typer_mod._execute_query_action(object(), action, ec)
    elapsed_cli = int((time.monotonic() - t_cli) * 1000)
    assert rc == 0
    assert len(cli_logged) == 1
    assert 0 <= cli_logged[0].query_ms <= elapsed_cli + 500
