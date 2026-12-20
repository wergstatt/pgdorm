"""Unit tests for codegraph CLI formatting and MCP JSON-RPC dispatch."""

import importlib
import io
import json
from typing import Any

import pytest

_fmt: Any = importlib.import_module("pgdorm.codegraph._cli._format")
_mcp: Any = importlib.import_module("pgdorm.codegraph._cli._mcp")
_cli: Any = importlib.import_module("pgdorm.codegraph._cli._app")
_types: Any = importlib.import_module("pgdorm.codegraph._query._types")
_trace: Any = importlib.import_module("pgdorm.codegraph._query._trace")
_sync: Any = importlib.import_module("pgdorm.codegraph._sync")

GraphStatus = _types.GraphStatus
SymbolMatch = _types.SymbolMatch
NodeDetail = _types.NodeDetail
ImpactResult = _types.ImpactResult
AffectedResult = _types.AffectedResult
TraceStep = _trace.TraceStep
TraceResult = _trace.TraceResult
SyncStats = _sync.SyncStats


def _sym(
    name: str,
    *,
    path: str = "python/pkg/mod.py",
    kind: str = "FUNCTION",
    qname: str | None = None,
    sig: str = "() -> None",
    start: int = 1,
    edge_kind: str = "",
    line: int = 0,
) -> Any:
    return SymbolMatch(
        symbol_key=f"{path}::{qname or name}",
        name=name,
        qualified_name=qname or f"pkg.{name}",
        kind=kind,
        language="PYTHON",
        file_path=path,
        start_line=start,
        end_line=start + 2,
        signature=sig,
        is_exported=True,
        edge_kind=edge_kind,
        line=line,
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
    unindexed = GraphStatus(
        repo_key="demo",
        root_path="",
        workspace="main",
        is_base=True,
        indexed=False,
        file_count=0,
        node_count=0,
        edge_count=0,
        overlay_file_count=0,
        tombstone_count=0,
    )
    assert "not indexed yet" in _fmt.format_status(unindexed)
    assert "pgdorm_cg_search" in _fmt.format_status(unindexed, surface="mcp")
    indexed = GraphStatus(
        repo_key="demo",
        root_path="/repo",
        workspace="feat",
        is_base=False,
        indexed=True,
        file_count=5,
        node_count=10,
        edge_count=12,
        overlay_file_count=2,
        tombstone_count=1,
    )
    assert "workspace: feat (overlay)" in _fmt.format_status(indexed)
    fallback_st = GraphStatus(
        repo_key="demo",
        root_path="/repo",
        workspace="ws-new",
        is_base=False,
        indexed=True,
        file_count=5,
        node_count=10,
        edge_count=12,
        overlay_file_count=0,
        tombstone_count=0,
        fallback_to_base=True,
    )
    assert "uninitialized overlay; reading base 'main'" in _fmt.format_status(fallback_st)
    base_st = GraphStatus(
        repo_key="demo",
        root_path="/repo",
        workspace="main",
        is_base=True,
        indexed=True,
        file_count=5,
        node_count=10,
        edge_count=12,
        overlay_file_count=5,
        tombstone_count=0,
    )
    assert "workspace: main (base)" in _fmt.format_status(base_st)

    assert "no matches found" in _fmt.format_symbol_list([], 0, header="H")
    single = _fmt.format_symbol_list(
        [
            _sym("alpha", edge_kind="CALLS", line=12),
            _sym("alpha", edge_kind="CALLS", line=9),
        ],
        3,
        header="H",
        noun="callers",
    )
    assert "alpha @L9,L12 [CALLS]" in single
    assert "Showing 2 of 3 callers" in single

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
        callers=(_sym("caller_fn", path="c.py", edge_kind="REFERENCES", line=7),),
        callees=(_sym("callee_fn", path="d.py", edge_kind="CALLS", line=9),),
        is_container=True,
    )
    out_c = _fmt.format_node_detail(container, symbol="Widget", repo_key="demo")
    assert "## Members (1)" in out_c
    assert "## Callers (1)" in out_c
    assert "## Callees (1)" in out_c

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
        focal_symbols=(), impacted=(), rust_crates=(), rust_files=(), ffi_hops=(),
        python_files=(), unit_tests=(), integration_tests=(), affected_docs=(), max_depth=4,
    )  # fmt: skip
    assert "not found" in _fmt.format_impact(empty_imp, symbol="missing")
    many_py = tuple(f"python/m{i}.py" for i in range(25))
    many_docs = tuple(_sym(f"Doc{i}", path=f"docs/d{i}.md", kind="DOC_SECTION") for i in range(18))
    pop_imp = ImpactResult(
        focal_symbols=(_sym("fn"),),
        impacted=(_sym("caller"),),
        rust_crates=("pgdorm-py",),
        rust_files=("crates/pgdorm-py/src/lib.rs",),
        ffi_hops=(_sym("exec", edge_kind="FFI_BINDS"),),
        python_files=many_py,
        unit_tests=("tests/unit/test_x.py",),
        integration_tests=("tests/integration/test_y.py",),
        affected_docs=many_docs,
        max_depth=4,
        hub_damped=("pgdorm.Table",),
    )
    imp_text = _fmt.format_impact(pop_imp, symbol="fn")
    assert "summary: crates=1 ffi=1 unit=1 integration=1 docs=18 py=25 hub_damped=pgdorm.Table" in (
        imp_text
    )
    assert "## Rust Crates (1)" in imp_text
    assert "## Affected Docs (18)" in imp_text
    assert "... (+5 more)" in imp_text
    assert "... (+3 more)" in imp_text
    assert imp_text.index("## Unit Tests") < imp_text.index("## Python Files")

    assert "pgdorm_cg_search" in _fmt.format_impact(empty_imp, symbol="missing", surface="mcp")

    aff = AffectedResult(
        changed_files=("a.py",),
        rust_crates=(),
        ffi_hops=(),
        python_files=("a.py",),
        unit_tests=(),
        integration_tests=(),
        affected_docs=(),
        max_depth=4,
    )
    aff_text = _fmt.format_affected(aff)
    assert "summary: crates=0 ffi=0 unit=0 integration=0 docs=0 py=1" in aff_text
    assert "changed: a.py" in aff_text

    # Trace formatter branches: missing source/target, no path, and found path with hops.
    assert "pgdorm-codegraph query" in _fmt.format_trace(
        TraceResult(source=None, target=None, steps=(), found=False, max_depth=6),
        source="a",
        target="b",
        surface="cli",
    )
    assert "'b'" in _fmt.format_trace(
        TraceResult(source=_sym("a"), target=None, steps=(), found=False, max_depth=6),
        source="a",
        target="b",
        surface="mcp",
    )
    assert "'a'" in _fmt.format_trace(
        TraceResult(source=None, target=_sym("b"), steps=(), found=False, max_depth=6),
        source="a",
        target="b",
        surface="mcp",
    )
    assert _mcp._direction_arg({"direction": "both"}) == "both"
    assert _mcp._direction_arg({"direction": "forward"}) == "forward"
    assert _mcp._direction_arg({"direction": "reverse"}) == "reverse"
    assert "No path found" in _fmt.format_trace(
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
            TraceStep(symbol=_sym("c"), edge_kind="FFI_BINDS", line=0, depth=2),
        ),
        found=True,
        max_depth=6,
    )
    tr_text = _fmt.format_trace(found_trace, source="a", target="c")
    assert "(2 hop(s), max_depth=6)" in tr_text
    assert "--[CALLS @L12]-->" in tr_text
    assert "--[FFI_BINDS]-->" in tr_text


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

    assert (
        await _mcp.dispatch_mcp_message({"jsonrpc": "2.0", "id": 4}, pool=None, repo_key="demo")
    )["error"]["code"] == -32600
    assert (
        await _mcp.dispatch_mcp_message(
            {"jsonrpc": "2.0", "id": 5, "method": "nope"}, pool=None, repo_key="demo"
        )
    )["error"]["code"] == -32601
    assert (
        await _mcp.dispatch_mcp_message(
            {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": "bad"},
            pool=None,
            repo_key="demo",
        )
    )["error"]["code"] == -32602
    assert (
        await _mcp.dispatch_mcp_message(
            {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": 123}},
            pool=None,
            repo_key="demo",
        )
    )["error"]["code"] == -32602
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


async def test_cli_help_and_missing_dsn(monkeypatch: pytest.MonkeyPatch) -> None:
    main_mod = importlib.import_module("pgdorm.codegraph.__main__")
    assert callable(main_mod.main)
    monkeypatch.delenv("PGDORM_CODEGRAPH_DSN", raising=False)
    out = io.StringIO()
    err = io.StringIO()
    assert await _cli.run_cli(["--help"], out_stream=out, err_stream=err) == 0
    assert await _cli.run_cli(["init"], out_stream=out, err_stream=err) == 1
    assert "PGDORM_CODEGRAPH_DSN" in err.getvalue()
