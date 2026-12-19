"""Unit tests for codegraph query helpers, CLI formatting, and MCP JSON-RPC dispatch."""

import importlib
import io
import json
from typing import Any

import pytest

_fmt: Any = importlib.import_module("pgdorm.codegraph._cli._format")
_mcp: Any = importlib.import_module("pgdorm.codegraph._cli._mcp")
_cli: Any = importlib.import_module("pgdorm.codegraph._cli._app")
_types: Any = importlib.import_module("pgdorm.codegraph._query._types")
_overlay: Any = importlib.import_module("pgdorm.codegraph._query._overlay")
_inspect: Any = importlib.import_module("pgdorm.codegraph._query._inspect")
_sync: Any = importlib.import_module("pgdorm.codegraph._sync")

GraphStatus = _types.GraphStatus
SymbolMatch = _types.SymbolMatch
NodeDetail = _types.NodeDetail
ImpactResult = _types.ImpactResult
AffectedResult = _types.AffectedResult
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


def test_query_type_and_path_helpers() -> None:
    assert _types.is_doc_path("docs/guide.md") is True
    assert _types.is_doc_path("examples/README.md") is True
    assert _types.is_doc_path("python/a.py") is False

    assert _types.is_integration_test_path("tests/integration/test_a.py") is True
    assert _types.is_unit_test_path("tests/integration/test_a.py") is False
    assert _types.is_unit_test_path("tests/unit/a.py") is True
    assert _types.is_unit_test_path("pkg/test_helper.py") is True
    assert _types.is_unit_test_path("pkg/helper.py") is False
    assert _types.is_test_path("tests/integration/test_a.py") is True
    assert _types.is_test_path("tests/unit/test_b.py") is True
    assert _types.is_test_path("python/a.py") is False

    assert _types.extract_rust_crate("crates/pgdorm-py/src/lib.rs") == "pgdorm-py"
    assert _types.extract_rust_crate("src/lib.rs") is None
    assert _types.extract_rust_crate("crates/pgdorm-py/README.md") is None

    assert _types.file_priority_rank("python/a.py") == 0
    assert _types.file_priority_rank("tests/unit/test_a.py") == 1
    assert _types.file_priority_rank("docs/a.md") == 2

    assert _types.normalize_rel_path("././a\\b.py") == "a/b.py"
    assert _types.kind_name(7) == "FUNCTION"
    assert _types.language_name(2) == "RUST"
    assert _types.edge_kind_name(8) == "FFI_BINDS"

    assert _overlay.escape_like(r"a_b%c\d") == r"a\_b\%c\\d"
    s_key = _sym("foo", path="a.py", qname="a.foo")
    s_q = _sym("bar", path="a.py", qname="exact_q")
    s_n = _sym("exact_n", path="a.py", qname="other.q")
    s_p = _sym("partial", path="a.py", qname="other.partial")
    assert _overlay.symbol_sort_key(s_key, focal_query=s_key.symbol_key)[0] == 0
    assert _overlay.symbol_sort_key(s_q, focal_query="exact_q")[0] == 1
    assert _overlay.symbol_sort_key(s_n, focal_query="exact_n")[0] == 2
    assert _overlay.symbol_sort_key(s_p, focal_query="exact_n")[0] == 3
    assert _overlay.symbol_sort_key(s_key)[0] == 0

    assert _inspect._format_snippet("", 1, 3) == ""
    assert _inspect._format_snippet("line1\nline2", 10, 12) == ""
    assert _inspect._format_snippet("a\nb\nc", 2, 3) == "   2| b\n   3| c"
    long_src = "\n".join(f"x{i}" for i in range(150))
    long_snip = _inspect._format_snippet(long_src, 1, 140)
    assert "... (20 more lines)" in long_snip

    dup_a = _sym("dup", path="a.py", edge_kind="CALLS", line=2)
    dup_b = _sym("dup", path="a.py", edge_kind="CALLS", line=2)
    assert _inspect._dedup_symbols([dup_a, dup_b]) == [dup_a]
    empty_det = NodeDetail(
        symbol=_sym("bare", sig=""),
        snippet="",
        members=(),
        callers=(),
        callees=(),
        is_container=False,
    )
    bare_block = _inspect._format_detail_block(empty_det)
    assert "sig:" not in bare_block
    assert "callers:" not in bare_block
    assert "callees:" not in bare_block


async def test_fetch_neighbors_empty_keys() -> None:
    assert await _inspect._fetch_neighbors(None, None, (), incoming=True) == []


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

    assert "no matches found" in _fmt.format_symbol_list([], 0, header="H")
    single = _fmt.format_symbol_list(
        [_sym("alpha", edge_kind="CALLS", line=9)],
        3,
        header="H",
        noun="callers",
    )
    assert "alpha" in single
    assert "[CALLS]" in single
    assert "Showing 1 of 3 callers" in single

    dupes = _fmt.format_symbol_list(
        [_sym("dup", path="a.py", line=2), _sym("dup", path="b.py", line=4)],
        2,
        header="H",
    )
    assert "- a.py: dup:2" in dupes
    assert "- b.py: dup:4" in dupes

    assert "not found" in _fmt.format_node_detail(None, symbol="missing", repo_key="demo")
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
    pop_imp = ImpactResult(
        focal_symbols=(_sym("fn"),),
        impacted=(_sym("caller"),),
        rust_crates=("pgdorm-py",),
        rust_files=("crates/pgdorm-py/src/lib.rs",),
        ffi_hops=(_sym("exec", edge_kind="FFI_BINDS"),),
        python_files=("python/pkg/mod.py",),
        unit_tests=("tests/unit/test_x.py",),
        integration_tests=("tests/integration/test_y.py",),
        affected_docs=(_sym("Guide", path="docs/guide.md", kind="DOC_SECTION"),),
        max_depth=4,
    )
    imp_text = _fmt.format_impact(pop_imp, symbol="fn")
    assert "## Rust Crates (1)" in imp_text
    assert "## Affected Docs (1)" in imp_text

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
    assert "changed: a.py" in _fmt.format_affected(aff)


async def test_mcp_protocol_and_error_handling() -> None:
    assert len(_mcp.MCP_TOOLS) == 7
    tool_names = {t["name"] for t in _mcp.MCP_TOOLS}
    assert tool_names == {
        "pgdorm_cg_explore",
        "pgdorm_cg_node",
        "pgdorm_cg_search",
        "pgdorm_cg_callers",
        "pgdorm_cg_callees",
        "pgdorm_cg_impact",
        "pgdorm_cg_affected",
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
    assert len(list_resp["result"]["tools"]) == 7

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
