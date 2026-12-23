"""Unit tests for codegraph query types, ranking, snippet formatting, and neighbor helpers."""

import importlib
from pathlib import Path
from typing import Any

import pgdorm.codegraph as cg
from tests.unit.codegraph._helpers import _sym

_types: Any = importlib.import_module("pgdorm.codegraph._query._types")
_overlay: Any = importlib.import_module("pgdorm.codegraph._query._overlay")
_inspect: Any = importlib.import_module("pgdorm.codegraph._query._inspect")
_outline: Any = importlib.import_module("pgdorm.codegraph._query._outline")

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
    assert _types.is_test_path("crates/pgdorm-wire/tests/live.rs") is True
    assert _types.is_test_path("crates/pgdorm-compiler/src/expr/tests.rs") is True
    assert _types.is_test_path("crates/pgdorm-ir/src/foo_tests.rs") is True
    assert _types.is_test_path("crates/pgdorm-ir/src/foo_test.rs") is True
    assert _types.is_test_path("crates/pgdorm-ir/src/lib.rs") is False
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

    assert _outline.format_snippet("", 1, 3) == ""
    assert _outline.format_snippet("line1\nline2", 10, 12) == ""
    assert _outline.format_snippet("a\nb\nc", 2, 3) == "   2| b\n   3| c"
    short_src = "\n".join(f"l{i}" for i in range(1, 10))
    padded = _outline.format_snippet(short_src, 4, 5, max_lines=35, pad_short=True)
    assert "   2| l2" in padded
    assert "   7| l7" in padded
    long_src = "\n".join(f"x{i}" for i in range(150))
    long_snip = _outline.format_snippet(long_src, 1, 140)
    assert "... (20 more lines)" in long_snip
    explore_snip = _outline.format_snippet(long_src, 1, 140, max_lines=35)
    assert "... (105 more lines)" in explore_snip

    # Callsite snippets & container snippet thresholds.
    assert _outline.extract_callsite_snippet("", 2) == ""
    assert _outline.extract_callsite_snippet("a\nb\nc", 0) == ""
    assert _outline.extract_callsite_snippet("a\nb\nc", 99) == ""
    cs_snip = _outline.extract_callsite_snippet("l1\nl2\nl3\nl4\nl5", 3)
    assert "       3| l3" in cs_snip
    assert "       2| l2" in cs_snip
    assert _outline.should_include_container_snippet(_sym("f.py", kind="FILE")) is False
    assert (
        _outline.should_include_container_snippet(_sym("ShortEnum", kind="ENUM", start=1)) is True
    )
    big_cls = cg.SymbolMatch(
        symbol_key="py:Big",
        name="Big",
        qualified_name="pkg.Big",
        kind="CLASS",
        language="PYTHON",
        file_path="python/big.py",
        start_line=1,
        end_line=80,
        signature="",
        is_exported=True,
    )
    assert _outline.should_include_container_snippet(big_cls) is False

    # Code-first explore match filtering + neighbor partitioning & scoping.
    doc_sym = _sym("Guide", path="docs/guide.md", kind="DOC_SECTION")
    test_sym = _sym("test_pool", path="tests/unit/test_pool.py", kind="FUNCTION")
    assert _overlay.select_explore_matches([doc_sym, test_sym, pub_impl], 5) == [pub_impl]
    assert _overlay.select_explore_matches([doc_sym, test_sym], 5) == [doc_sym, test_sym]
    assert _overlay.select_explore_matches([doc_sym, test_sym], 5, include_tests=True) == [test_sym]
    assert _overlay.select_explore_matches([doc_sym], 5) == [doc_sym]
    assert (
        len(
            _overlay.select_explore_matches(
                [doc_sym, test_sym, pub_impl], 5, include_docs=True, include_tests=True
            )
        )
        == 3
    )

    code_c = _sym("svc", path="python/svc.py", edge_kind="CALLS", line=10)
    test_c = _sym("test_svc", path="tests/unit/test_svc.py", edge_kind="CALLS", line=5)
    doc_c = _sym("DocSec", path="docs/g.md", kind="DOC_SECTION", edge_kind="DOCUMENTS", line=2)
    c_b, t_b, d_b = _types.partition_neighbors([doc_c, test_c, code_c])
    assert c_b == [code_c]
    assert t_b == [test_c]
    assert d_b == [doc_c]
    assert _types.filter_by_caller_scope([doc_c, test_c, code_c], "all") == [doc_c, test_c, code_c]
    assert _types.filter_by_caller_scope([doc_c, test_c, code_c], "code") == [code_c]
    assert _types.filter_by_caller_scope([doc_c, test_c, code_c], "tests") == [test_c]
    assert _types.filter_by_caller_scope([doc_c, test_c, code_c], "docs") == [doc_c]
    # group_neighbors sorts code before tests before docs.
    grouped_order = [g.symbol.file_path for g in _types.group_neighbors([doc_c, test_c, code_c])]
    assert grouped_order == ["python/svc.py", "tests/unit/test_svc.py", "docs/g.md"]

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

    # Explore block: FFI badges, code+test+doc callers, test-only callers, short snippet.
    ffi_peer = _sym("rs_exec", path="crates/pgdorm-py/src/lib.rs", edge_kind="FFI_BINDS", line=4)
    rich_det = NodeDetail(
        symbol=_sym("PoolMode", path="python/pgdorm/enums.py", kind="CLASS", sig=""),
        snippet="   1| class PoolMode(StrEnum):\n   2|     DIRECT = 'direct'",
        members=(_sym("DIRECT", kind="VARIABLE"),),
        callers=(code_c, test_c, doc_c, ffi_peer),
        callees=(),
        is_container=True,
    )
    rich_blk = _types.format_explore_block(rich_det)
    assert "class PoolMode" in rich_blk
    assert "ffi:" in rich_blk
    assert "callers (code):" in rich_blk
    assert "[+1 tests, +1 docs]" in rich_blk

    test_only_det = NodeDetail(
        symbol=_sym("only_tested", sig="()"),
        snippet="",
        members=(),
        callers=(test_c, doc_c),
        callees=(),
        is_container=False,
    )
    assert "callers (tests): test_svc (tests/unit/test_svc.py @L5) [+1 docs]" in (
        _types.format_explore_block(test_only_det)
    )
    doc_only_det = NodeDetail(
        symbol=_sym("only_documented", sig="()"),
        snippet="",
        members=(_sym("m1", kind="METHOD"),),
        callers=(doc_c,),
        callees=(),
        is_container=True,
    )
    doc_blk = _types.format_explore_block(doc_only_det)
    assert "members: m1" in doc_blk
    assert "callers (docs): DocSec" in doc_blk
    assert _types.format_callsite_lines(()) == ""
    assert _types.format_callsite_lines((1, 2, 3, 4, 5, 6, 7)) == "@L1,L2,L3,L4,L5,+2"

    impact_mod: Any = importlib.import_module("pgdorm.codegraph._query._impact")
    depths: dict[str, int] = {}
    impact_mod._record_path_depth(depths, "tests/unit/test_a.py", 2)
    impact_mod._record_path_depth(depths, "tests/unit/test_a.py", 1)
    impact_mod._record_path_depth(depths, "tests/unit/test_a.py", 3)
    assert depths == {"tests/unit/test_a.py": 1}

    # Dead candidate check & suggested commands builder.
    def _priv_sym(
        name: str,
        *,
        path: str = "python/a.py",
        kind: str = "FUNCTION",
        language: str = "PYTHON",
    ) -> Any:
        return cg.SymbolMatch(
            symbol_key=f"{path}::{name}",
            name=name,
            qualified_name=f"pkg.{name}",
            kind=kind,
            language=language,
            file_path=path,
            start_line=1,
            end_line=3,
            signature="()",
            is_exported=False,
        )

    assert impact_mod._is_dead_candidate(_priv_sym("_helper")) is True
    assert impact_mod._is_dead_candidate(_priv_sym("__repr__", kind="METHOD")) is False
    assert (
        impact_mod._is_dead_candidate(
            _priv_sym("fmt", path="crates/pgdorm-wire/src/lib.rs", kind="METHOD", language="RUST")
        )
        is False
    )
    assert (
        impact_mod._is_dead_candidate(
            _priv_sym("_rs_helper", path="crates/pgdorm-wire/src/lib.rs", language="RUST")
        )
        is True
    )
    assert impact_mod._is_dead_candidate(_sym("public_fn", path="python/a.py")) is False
    assert (
        impact_mod._is_dead_candidate(_priv_sym("_t_helper", path="tests/unit/test_a.py")) is False
    )
    assert impact_mod._is_dead_candidate(_priv_sym("_Cls", kind="CLASS")) is False
    cmds = impact_mod._build_suggested_commands(
        changed_files=("crates/pgdorm-ir/src/lib.rs", "python/a.py"),
        rust_crates=("pgdorm-ir", "pgdorm-py"),
        ffi_hops=(ffi_peer,),
        unit_tests=("tests/unit/test_a.py",),
        integration_tests=("tests/integration/test_a.py",),
    )
    assert any("cargo test -p pgdorm-ir" in c for c in cmds)
    assert any("maturin develop" in c for c in cmds)
    assert any("pytest -q tests/unit/test_a.py" in c for c in cmds)
    assert any("pytest -q tests/integration/test_a.py" in c for c in cmds)
    assert any("ruff check python/a.py" in c for c in cmds)
    rs_only_cmds = impact_mod._build_suggested_commands(
        changed_files=("crates/pgdorm-ir/src/lib.rs",),
        rust_crates=("pgdorm-ir",),
        ffi_hops=(),
        unit_tests=(),
        integration_tests=(),
    )
    assert len(rs_only_cmds) == 1
    assert "cargo test -p pgdorm-ir" in rs_only_cmds[0]


async def test_fetch_neighbors_and_sources_empty_keys() -> None:
    assert await _inspect._fetch_neighbors(None, None, (), incoming=True) == []
    assert await _outline.fetch_file_sources(None, None, ()) == {}


def test_discover_source_stats_and_ignore_rules(tmp_path: Path) -> None:
    discover_mod: Any = importlib.import_module("pgdorm.codegraph._extract._discover")
    (tmp_path / ".gitignore").write_text(
        "# comment\n\n!/\nexact_ignored.py\n*_gen.py\n!keep_gen.py\nbuild_out/\n/root_only.py\n",
        encoding="utf-8",
    )
    (tmp_path / "python").mkdir()
    (tmp_path / "python" / "app.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "python" / "exact_ignored.py").write_text("x = 2\n", encoding="utf-8")
    (tmp_path / "python" / "drop_gen.py").write_text("x = 3\n", encoding="utf-8")
    (tmp_path / "python" / "keep_gen.py").write_text("x = 4\n", encoding="utf-8")
    (tmp_path / "python" / "root_only.py").write_text("x = 5\n", encoding="utf-8")
    (tmp_path / "root_only.py").write_text("x = 6\n", encoding="utf-8")
    (tmp_path / "build_out").mkdir()
    (tmp_path / "build_out" / "skip.py").write_text("x = 7\n", encoding="utf-8")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "guide.md").write_text("# Hi\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("# Root\n", encoding="utf-8")
    (tmp_path / "Makefile").write_text("all:\n", encoding="utf-8")
    (tmp_path / ".env").write_text("A=1\n", encoding="utf-8")
    (tmp_path / "broken.py").symlink_to(tmp_path / "does_not_exist.py")

    stats = discover_mod.discover_source_stats(tmp_path)
    assert set(stats) == {
        "docs/guide.md",
        "python/app.py",
        "python/keep_gen.py",
        "python/root_only.py",
    }
    assert all(size > 0 and mtime > 0 for size, mtime in stats.values())
    files = discover_mod.discover_source_files(tmp_path, include_paths=["python"])
    assert {p.relative_to(tmp_path.resolve()).as_posix() for p in files} == {
        "python/app.py",
        "python/keep_gen.py",
        "python/root_only.py",
    }
