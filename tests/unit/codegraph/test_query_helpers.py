"""Unit tests for codegraph query types, ranking, snippet formatting, and neighbor helpers."""

import importlib
from typing import Any

import pgdorm.codegraph as cg
from tests.unit.codegraph._helpers import _sym

_types: Any = importlib.import_module("pgdorm.codegraph._query._types")
_overlay: Any = importlib.import_module("pgdorm.codegraph._query._overlay")
_inspect: Any = importlib.import_module("pgdorm.codegraph._query._inspect")

NodeDetail = cg.NodeDetail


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
    assert _types.is_test_path("tests/test_support/pg_catalog.py") is True
    assert _types.is_test_path("tests/conftest.py") is True
    assert _types.is_test_path("python/a.py") is False

    assert _types.extract_rust_crate("crates/pgdorm-py/src/lib.rs") == "pgdorm-py"
    assert _types.extract_rust_crate("src/lib.rs") is None
    assert _types.extract_rust_crate("crates/pgdorm-py/README.md") is None

    assert _types.file_priority_rank("python/a.py") == 0
    assert _types.file_priority_rank("crates/pgdorm-ir/src/lib.rs") == 0
    assert _types.file_priority_rank("tools/sync.py") == 0
    assert _types.file_priority_rank("tests/unit/test_a.py") == 1
    assert _types.file_priority_rank("examples/demo.py") == 2
    assert _types.file_priority_rank("bench/run.py") == 2
    assert _types.file_priority_rank("docs/a.md") == 3

    assert _types.normalize_rel_path("././a\\b.py") == "a/b.py"
    assert _types.kind_name(7) == "FUNCTION"
    assert _types.language_name(2) == "RUST"
    assert _types.edge_kind_name(8) == "FFI_BINDS"

    assert _overlay.escape_like(r"a_b%c\d") == r"a\_b\%c\\d"
    s_key = _sym("foo", path="a.py", qname="a.foo")
    s_q = _sym("bar", path="a.py", qname="exact_q")
    s_n = _sym("exact_n", path="a.py", qname="other.q")
    s_file = _sym("fn", path="tools/sync.py", qname="tools.sync.fn")
    s_case = _sym("Exact_N", path="a.py", qname="other.case")
    s_sub = _sym("my_exact_n_fn", path="a.py", qname="other.sub")
    s_p = _sym("partial", path="examples/mig_blueprints_and_sync.py", qname="other.partial")
    assert _overlay.symbol_sort_key(s_key, focal_query=s_key.symbol_key)[0] == 0
    assert _overlay.symbol_sort_key(s_q, focal_query="exact_q")[0] == 1
    assert _overlay.symbol_sort_key(s_n, focal_query="exact_n")[0] == 2
    assert _overlay.symbol_sort_key(s_file, focal_query="sync.py")[0] == 3
    assert _overlay.symbol_sort_key(s_file, focal_query="sync")[0] == 3
    assert _overlay.symbol_sort_key(s_case, focal_query="exact_n")[0] == 4
    assert _overlay.symbol_sort_key(s_sub, focal_query="exact_n")[0] == 5
    assert _overlay.symbol_sort_key(s_p, focal_query="sync.py")[0] == 6
    assert _overlay.symbol_sort_key(s_key)[0] == 0

    # Private .pyi stub type aliases rank below impl symbols and are filtered in explore_area.
    priv_stub = cg.SymbolMatch(
        symbol_key="py:pgdorm._pgdorm._RawSelectSpec",
        name="_RawSelectSpec",
        qualified_name="pgdorm._pgdorm._RawSelectSpec",
        kind="TYPE_ALIAS",
        language="PYTHON",
        file_path="python/pgdorm/_pgdorm.pyi",
        start_line=10,
        end_line=10,
        signature="type _RawSelectSpec = ...",
        is_exported=False,
    )
    pub_impl = _sym("Pool", path="python/pgdorm/runtime/_pool/_pool.py", kind="CLASS")
    assert _overlay.symbol_sort_key(pub_impl, focal_query="python/pgdorm") < (
        _overlay.symbol_sort_key(priv_stub, focal_query="python/pgdorm")
    )
    assert _overlay.select_explore_matches([priv_stub, pub_impl], 5) == [pub_impl]
    assert _overlay.select_explore_matches([priv_stub], 5) == [priv_stub]

    assert _inspect._format_snippet("", 1, 3) == ""
    assert _inspect._format_snippet("line1\nline2", 10, 12) == ""
    assert _inspect._format_snippet("a\nb\nc", 2, 3) == "   2| b\n   3| c"
    short_src = "\n".join(f"l{i}" for i in range(1, 10))
    padded = _inspect._format_snippet(short_src, 4, 5, max_lines=35, pad_short=True)
    assert "   2| l2" in padded
    assert "   7| l7" in padded
    long_src = "\n".join(f"x{i}" for i in range(150))
    long_snip = _inspect._format_snippet(long_src, 1, 140)
    assert "... (20 more lines)" in long_snip
    explore_snip = _inspect._format_snippet(long_src, 1, 140, max_lines=35)
    assert "... (105 more lines)" in explore_snip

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
    bare_block = _types.format_explore_block(empty_det)
    assert "sig:" not in bare_block
    assert "callers:" not in bare_block
    assert "callees:" not in bare_block

    file_caller = _sym(
        "maps.py", path="python/maps.py", kind="FILE", edge_kind="REFERENCES", line=5
    )
    no_line_callee = _sym("target", path="python/tgt.py", edge_kind="CALLS", line=0)
    det_no_line = NodeDetail(
        symbol=_sym("caller", sig="() -> None"),
        snippet="",
        members=(),
        callers=(file_caller, _sym("maps.py", path="python/maps.py", kind="FILE", line=0)),
        callees=(no_line_callee, _sym("target2", path="python/tgt.py", edge_kind="CALLS", line=8)),
        is_container=False,
    )
    blk = _types.format_explore_block(det_no_line)
    assert "<module>" in blk
    assert "maps.py: maps.py" not in blk
    assert "python/tgt.py:1-3 called @L8" in blk
    assert _types.format_callsite_lines(()) == ""
    assert _types.format_callsite_lines((1, 2, 3, 4, 5, 6, 7)) == "@L1,L2,L3,L4,L5,+2"

    impact_mod: Any = importlib.import_module("pgdorm.codegraph._query._impact")
    depths: dict[str, int] = {}
    impact_mod._record_path_depth(depths, "tests/unit/test_a.py", 2)
    impact_mod._record_path_depth(depths, "tests/unit/test_a.py", 1)
    impact_mod._record_path_depth(depths, "tests/unit/test_a.py", 3)
    assert depths == {"tests/unit/test_a.py": 1}


async def test_fetch_neighbors_empty_keys() -> None:
    assert await _inspect._fetch_neighbors(None, None, (), incoming=True) == []
