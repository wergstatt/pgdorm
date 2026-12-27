"""Unit tests covering CodeGraph edge cases across CLI, extractors, query, schema, and sync."""

import importlib
import os
import stat
import sys
from pathlib import Path

import pytest

import pgdorm.codegraph as cg
from tests.unit.codegraph._helpers import _sym

_audit = importlib.import_module("pgdorm.codegraph._query._audit")
_cli = importlib.import_module("pgdorm.codegraph._cli._app")
_diff = importlib.import_module("pgdorm.codegraph._sync._diff")
_discover = importlib.import_module("pgdorm.codegraph._extract._discover")
_explore_fmt = importlib.import_module("pgdorm.codegraph._query._explore_fmt")
_fmt_audit = importlib.import_module("pgdorm.codegraph._cli._format_audit")
_impact = importlib.import_module("pgdorm.codegraph._query._impact")
_inspect = importlib.import_module("pgdorm.codegraph._query._inspect")
_linker = importlib.import_module("pgdorm.codegraph._extract._linker")
_linker_helpers = importlib.import_module("pgdorm.codegraph._extract._linker_helpers")
_mcp = importlib.import_module("pgdorm.codegraph._cli._mcp")
_mcp_exec = importlib.import_module("pgdorm.codegraph._cli._mcp_exec")
_md_extract = importlib.import_module("pgdorm.codegraph._extract._md_extract")
_meta = importlib.import_module("pgdorm.codegraph._schema._meta")
_models = importlib.import_module("pgdorm.codegraph._query._models")
_overlay = importlib.import_module("pgdorm.codegraph._query._overlay")
_parse = importlib.import_module("pgdorm.codegraph._cli._parse")
_py_extract = importlib.import_module("pgdorm.codegraph._extract._py_extract")
_rs_extract = importlib.import_module("pgdorm.codegraph._extract._rs_extract")
_rs_lex = importlib.import_module("pgdorm.codegraph._extract._rs_lex")
_rs_scope = importlib.import_module("pgdorm.codegraph._extract._rs_scope")
_rs_use = importlib.import_module("pgdorm.codegraph._extract._rs_use")
_spans = importlib.import_module("pgdorm.codegraph._query._spans")
_tele_parse = importlib.import_module("pgdorm.codegraph._sync._telemetry_parse")
_types = importlib.import_module("pgdorm.codegraph._extract._types")
_viz = importlib.import_module("pgdorm.codegraph._query._viz")


def _write_exec_shim(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def test_cli_main_help_exits_zero() -> None:
    with pytest.raises(SystemExit) as exc_info:
        _cli.main(["--help"])
    assert exc_info.value.code == 0


async def test_cli_parse_format_and_mcp_edge_cases() -> None:
    assert _cli._coerce_direction("forward") == "forward"
    assert _cli._coerce_direction("reverse") == "reverse"
    assert _cli._coerce_direction("both") == "both"
    with pytest.raises(ValueError, match="Invalid direction"):
        _cli._coerce_direction("diagonal")

    empty_schema = cg.SchemaInspectResult(
        repo_key="demo",
        workspace="main",
        indexed=True,
        tables=(),
    )
    assert _fmt_audit.format_schema_inspect(empty_schema, target=None) == (
        "No PG tables found in demo/main."
    )

    resp = await _mcp.dispatch_mcp_message(
        {
            "jsonrpc": "2.0",
            "id": 9,
            "method": "tools/call",
            "params": {"name": "pgdorm_cg_status", "arguments": ["not", "an", "object"]},
        },
        pool=None,
        repo_key="demo",
        workspace="main",
    )
    assert resp is not None
    assert resp["error"]["code"] == -32602
    assert "'arguments' must be an object" in resp["error"]["message"]

    assert _mcp_exec.opt_int_arg({"limit": 7}, "limit", 10) == 7

    with pytest.raises(ValueError, match="Missing value for --limit"):
        _parse.parse_cli_args(["explore", "--limit"])
    with pytest.raises(ValueError, match="Unknown option: --bogus"):
        _parse.parse_cli_args(["explore", "--bogus"])

    trace_one = _parse.parse_cli_args(["trace", "only_src"])
    assert trace_one is not None
    assert trace_one.source == "only_src"
    assert trace_one.target is None

    audit_extra = _parse.parse_cli_args(["audit", "ignored_pos"])
    assert audit_extra is not None
    assert audit_extra.name == "audit"

    assert _parse.parse_cli_args(["explore", "--help"]) is None


def test_discover_and_linker_edge_cases(tmp_path: Path) -> None:
    # Broken symlink inside directory exercises _stat_regular OSError handling.
    (tmp_path / "good.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "broken.py").symlink_to(tmp_path / "missing_target.py")
    # FIFO exists() is True, is_dir() is False, _stat_regular returns None.
    fifo = tmp_path / "stream.py"
    os.mkfifo(fifo)

    entries = _discover.discover_source_entries(tmp_path)
    assert [rel for rel, _, _, _ in entries] == ["good.py"]
    inc_entries = _discover.discover_source_entries(
        tmp_path, include_paths=["stream.py", "good.py"]
    )
    assert [rel for rel, _, _, _ in inc_entries] == ["good.py"]

    # Directory named __init__.py triggers OSError on read_text in _load_unchanged_facades.
    (tmp_path / "pkg" / "__init__.py").mkdir(parents=True)
    st = _linker.new_repo_state(tmp_path)
    _linker._load_unchanged_facades(tmp_path, set(), st)

    # _link_py_edge with non-py target_key leaves edge unchanged.
    edge_pg = _types.ExtractedEdge(
        file_path="a.py",
        source_key="py:a.fn",
        target_key="pg:users",
        kind_id=int(_types.EdgeKind.READS_TABLE),
        provenance_id=int(_types.ProvenanceKind.AST),
        line=1,
    )
    assert _linker._link_py_edge(edge_pg, st) == edge_pg

    # Unsupported file extension passed to extract_changed_files hits _extract_one_source else.
    txt_file = tmp_path / "notes.txt"
    txt_file.write_text("plain text\n", encoding="utf-8")
    inc = _linker.extract_changed_files(
        tmp_path,
        present_paths=frozenset({"notes.txt"}),
        changed=(("notes.txt", txt_file, 11, 1, "plain text\n"),),
        unchanged_count=0,
    )
    assert inc.changed_files == ()
    assert len(_types.sha256_text("hello")) == 64


def test_linker_helpers_and_markdown_edge_cases(tmp_path: Path) -> None:
    st = _linker.new_repo_state(tmp_path)
    # _register_pyi_symbol: METHOD without dot, and non-class/fn/method kind (VARIABLE).
    _linker_helpers._register_pyi_symbol(
        st,
        file_path="stub.pyi",
        kind_id=int(_types.NodeKind.METHOD),
        name="bare",
        qualified_name="bare",
        symbol_key="py:bare",
    )
    _linker_helpers._register_pyi_symbol(
        st,
        file_path="stub.pyi",
        kind_id=int(_types.NodeKind.VARIABLE),
        name="CONST",
        qualified_name="stub.CONST",
        symbol_key="py:stub.CONST",
    )
    assert st.pyi_symbols == {}

    # Module-less path (empty module_name) in ingest_py_details and _ingest_py_seed.
    det_empty_mod = _py_extract.extract_python_details(
        "python/.py", "x = 1\n", root_names=("python",)
    )
    assert det_empty_mod.module_name == ""
    _linker_helpers.ingest_py_details(det_empty_mod, st)
    _linker_helpers._ingest_py_seed(
        _types.SeedSymbol(
            file_path="__init__.py",
            symbol_key="file:__init__.py",
            kind_id=int(_types.NodeKind.FILE),
            language_id=int(_types.LanguageKind.PYTHON),
            name="__init__.py",
            qualified_name="__init__.py",
        ),
        st,
    )

    # resolve_doc_target: missing doc_code, root-level doc_code fallback, and unknown prefix.
    st.file_symbols["app.py"] = "file:app.py"
    st.doc_anchors[("app.py", "sec")] = "py:app.sec"
    assert _linker_helpers.resolve_doc_target("doc_code:missing#x", st) is None
    assert _linker_helpers.resolve_doc_target("doc_code:app#sec", st) == "py:app.sec"
    assert _linker_helpers.resolve_doc_target("custom:target", st) == "custom:target"

    # Markdown: duplicate ref on same line, blank/spaced code, ignored bare, non-pgd import.
    md = (
        "# Heading\n\n"
        "Use `pgd.Table` and `pgd.Table` with ` ` and `two words` and `pgd.None`.\n\n"
        "```python\n"
        "import os\n"
        "import pgdorm as pgd\n"
        "x = pgd.Table\n"
        "```\n"
    )
    md_res = _md_extract.extract_markdown_file("docs/guide.md", md)
    doc_targets = [
        e.target_key for e in md_res.edges if e.kind_id == int(_types.EdgeKind.DOCUMENTS)
    ]
    assert doc_targets.count("doc_ref:Table") >= 1
    assert "doc_ref:None" not in doc_targets


def test_python_extractor_constraints_dml_and_semantics_edge_cases() -> None:
    src = (
        "from typing import TYPE_CHECKING\n"
        "import pgdorm as pgd\n\n"
        "if TYPE_CHECKING:\n"
        "    MARKER = 1\n"
        "    import pathlib\n\n"
        'UQ_EMAIL = "uq_user_email"\n'
        "type _PrivateAlias = int\n\n"
        "class _PrivateHelper:\n"
        "    pass\n\n"
        "class User(pgd.Table):\n"
        "    user_id: int = pgd.pk()\n"
        "    email: str\n"
        "    @classmethod\n"
        "    def __constraints__(cls):\n"
        "        return (pgd.Unique(cls.email, name=UQ_EMAIL),)\n\n"
        "def annotate_non_dotted(x: get_mod().Type) -> None:\n"
        "    for item in (1, 2):\n"
        "        _ = item\n"
        "    for item in (1, 2):\n"
        "        _ = item\n"
        "    else:\n"
        "        _ = x\n\n"
        "async def run_edge_queries(pool, unknown_var, data) -> None:\n"
        "    _ = pgd.select(User._private_col)\n"
        "    _ = User(**data)\n"
        "    q = pgd.select(User).allow_seq_scan(extra=1, reason='audit')\n"
        "    _ = update(User).set(email='z@b.c')\n"
        "    _ = pgd.update(User).set(**data)\n"
        "    await pool.update(User, other=1, by=User.email)\n"
        "    await pool.insert_many()\n"
        "    await pool.insert_many(unknown_var)\n"
        "    await pool.insert_many([])\n"
        "    await pool.insert_many([unknown_var, User(email='a@b.c')])\n"
        "    _ = q\n"
    )
    det = _py_extract.extract_python_details("app/models.py", src, root_names=())
    edges = det.result.edges
    edge_pairs = {(e.kind_id, e.target_key) for e in edges}
    assert (int(_types.EdgeKind.USES_ESCAPE_HATCH), "hatch:allow_seq_scan") in edge_pairs
    assert (int(_types.EdgeKind.WRITES_TABLE), "py:app.models.User") in edge_pairs
    assert any(s.name == "uq_user_email" for s in det.result.symbols)
    # Private col read is ignored by record_col_read.
    assert not any(e.target_key.endswith("._private_col") for e in edges)


def test_rust_lexer_extractor_items_use_and_scope_edge_cases() -> None:
    # Lexer edge cases: EOF comment, trailing quote, multi-char/unterminated escape, bad b'.
    assert _rs_lex.strip_rust_comments_and_strings("fn a() {} // eof").startswith("fn a() {} ")
    assert _rs_lex.strip_rust_comments_and_strings("let c = '").endswith("'")
    assert _rs_lex.strip_rust_comments_and_strings(r"let c = '\x41';").endswith(";")
    assert _rs_lex.strip_rust_comments_and_strings("let c = '\\n").endswith("\\n")
    assert _rs_lex.strip_rust_comments_and_strings("let c = b'abc;").endswith("b'abc;")

    # Extractor + items edge cases: \r in comment, top-level macro, unparseable impl header,
    # keyword method call (.match()), macro inside impl block.
    rs_src = (
        "// split\rcarriage\n"
        "my_top_macro!(42);\n"
        "impl () {\n"
        "    fn ignored() {}\n"
        "}\n"
        "pub struct Widget;\n"
        "impl Widget {\n"
        "    inner_macro!(1);\n"
        "    pub fn work(&self) {\n"
        "        self.match();\n"
        "    }\n"
        "}\n"
    )
    rdet = _rs_extract.extract_rust_details("crates/demo/src/lib.rs", rs_src)
    sym_names = {s.name for s in rdet.result.symbols}
    assert "Widget" in sym_names
    assert "work" in sym_names

    # _rs_use edge cases: unclosed brace, missing semicolon, non-use statement.
    assert _rs_use.expand_use_tree("", "foo::{bar") == []
    is_pub, items, nxt = _rs_use.parse_use_statement(["use foo::bar"], 0)
    assert is_pub is False
    assert items == [("foo::bar", "bar")]
    assert nxt == 1
    assert _rs_use.parse_use_statement(["not_a_use;"], 0) == (False, [], 1)

    # _rs_scope edge cases: MODULE ignored in short names, src/ prefix, non-.rs suffix,
    # allow_short=False, cross-module short hit, dep_crate miss, non-rs target, src resolve.
    assert _rs_scope._module_prefix_for_mod_file("src/foo.rs") == "foo"
    assert _rs_scope._module_prefix_for_mod_file("src/foo.txt") == ""
    mod_shorts: dict[str, str | None] = {}
    _rs_scope._record_short_name(mod_shorts, "sub", "rs:app::sub", int(_types.NodeKind.MODULE))
    assert mod_shorts == {}

    idx = _rs_scope.RustScopeIndex()
    idx.crate_deps["app"] = frozenset({"dep"})
    _rs_scope.record_rust_symbol(
        idx,
        file_path="crates/app/src/sub.rs",
        symbol_key="rs:app::sub",
        kind_id=int(_types.NodeKind.MODULE),
        name="sub",
        qualified_name="sub",
    )
    _rs_scope.record_rust_symbol(
        idx,
        file_path="crates/dep/src/lib.rs",
        symbol_key="rs:dep::UniqueHelper",
        kind_id=int(_types.NodeKind.STRUCT),
        name="UniqueHelper",
        qualified_name="UniqueHelper",
    )
    _rs_scope.record_rust_symbol(
        idx,
        file_path="crates/app/src/types.rs",
        symbol_key="rs:app::types::Target",
        kind_id=int(_types.NodeKind.STRUCT),
        name="Target",
        qualified_name="types::Target",
    )
    # IMPORTS edge with unresolved bare ident -> allow_short=False returns None.
    imp_edge = _types.ExtractedEdge(
        file_path="crates/app/src/lib.rs",
        source_key="file:crates/app/src/lib.rs",
        target_key="rs:unresolved_bare",
        kind_id=int(_types.EdgeKind.IMPORTS),
        provenance_id=int(_types.ProvenanceKind.AST),
        line=1,
    )
    assert _rs_scope.resolve_rust_edge(imp_edge, idx) == imp_edge

    # IMPLEMENTS edge resolving source_key via _resolve_rust_path + cross-crate short-name target.
    impl_edge = _types.ExtractedEdge(
        file_path="crates/app/src/lib.rs",
        source_key="rs:Target",
        target_key="rs:UniqueHelper",
        kind_id=int(_types.EdgeKind.IMPLEMENTS),
        provenance_id=int(_types.ProvenanceKind.AST),
        line=2,
    )
    resolved_impl = _rs_scope.resolve_rust_edge(impl_edge, idx)
    assert resolved_impl.source_key == "rs:app::types::Target"
    assert resolved_impl.target_key == "rs:dep::UniqueHelper"

    # External crate in crate_deps missing symbol -> falls through to _lookup_method_or_short.
    miss_dep_edge = _types.ExtractedEdge(
        file_path="crates/app/src/lib.rs",
        source_key="file:crates/app/src/lib.rs",
        target_key="rs:dep::NoSuchThing",
        kind_id=int(_types.EdgeKind.CALLS),
        provenance_id=int(_types.ProvenanceKind.AST),
        line=3,
    )
    assert _rs_scope.resolve_rust_edge(miss_dep_edge, idx) == miss_dep_edge

    # Non-rs target_key passes through untouched.
    non_rs = _types.ExtractedEdge(
        file_path="crates/app/src/lib.rs",
        source_key="file:crates/app/src/lib.rs",
        target_key="py:demo.fn",
        kind_id=int(_types.EdgeKind.FFI_BINDS),
        provenance_id=int(_types.ProvenanceKind.FFI_ATTR),
        line=4,
    )
    assert _rs_scope.resolve_rust_edge(non_rs, idx) == non_rs


async def test_query_helpers_models_spans_and_meta_edge_cases() -> None:
    # _audit._matches_table_filter blank target.
    tbl_sym = _sym("User", path="app/models.py", kind="PG_TABLE")
    assert _audit._matches_table_filter(tbl_sym, "   ") is True

    # _explore_fmt with zero callers (neither code, test, nor doc callers).
    det = cg.NodeDetail(
        symbol=_sym("solo", path="app/solo.py"),
        snippet="def solo(): pass",
        members=(),
        callers=(),
        callees=(),
        is_container=False,
    )
    assert "solo" in _explore_fmt.format_explore_block(det)

    # _models unknown enum IDs fall back to str(id).
    assert _models.kind_name(9999) == "9999"
    assert _models.language_name(9999) == "9999"
    assert _models.edge_kind_name(9999) == "9999"

    # _overlay.search_symbols_in_ws with whitespace query returns [] before touching pool.
    ws = _overlay.ResolvedWorkspace(
        repo_id=1,
        repo_key="demo",
        root_path="/repo",
        workspace="main",
        ws_id=1,
        base_ws_id=1,
        is_base=True,
        fallback_to_base=False,
        overlay_paths=frozenset(),
        tombstones=frozenset(),
    )
    assert await _overlay.search_symbols_in_ws(None, ws, "   ") == []

    # _inspect._collect_neighbor_hits skips self-loops where peer is in key_set.
    out_neighbors: list[tuple[str, str, int]] = []
    _inspect._collect_neighbor_hits(
        ws,
        1,
        [("a.py", "py:a", "py:a", int(_types.EdgeKind.CALLS), 5)],
        {"py:a"},
        out_neighbors,
    )
    assert out_neighbors == []

    # _impact helpers: _record_damped(None/dup), missing node key, damp_focal_hubs,
    # rust bucket, duplicate doc, non-code seed_file, duplicate span key.
    seen_damped: set[str] = set()
    damped: list[str] = []
    _impact._record_damped(None, seen_damped, damped)
    hub_sym = _sym("hub", path="app/hub.py")
    _impact._record_damped(hub_sym, seen_damped, damped)
    _impact._record_damped(hub_sym, seen_damped, damped)
    assert damped == [hub_sym.qualified_name]

    nodes = {"py:hub": hub_sym}
    rev_adj = {
        "py:hub": [(f"py:caller_{i}", "CALLS", i) for i in range(_impact._HUB_IN_DEGREE)],
    }
    imp_damped, damped_names = _impact._bfs_reverse(
        ["py:hub"], nodes, rev_adj, max_depth=2, damp_focal_hubs=True
    )
    assert imp_damped == []
    assert damped_names == (hub_sym.qualified_name,)

    # Missing caller node key in _expand_reverse_node still enqueues caller_key without crashing.
    imp_missing, _ = _impact._bfs_reverse(
        ["py:hub"],
        nodes,
        {"py:hub": [("py:ghost", "CALLS", 1)]},
        max_depth=1,
        damp_focal_hubs=False,
    )
    assert imp_missing == []

    rs_sym = _sym("compile", path="crates/pgdorm-compiler/src/lib.rs", kind="FUNCTION")
    doc_sym = _sym("Intro", path="docs/guide.md", kind="DOC_SECTION")
    crates, rs_files, _, _, _, _, _, _, docs = _impact._partition_impact(
        [rs_sym, doc_sym, doc_sym], seed_files=["docs/readme.md"]
    )
    assert crates == ("pgdorm-compiler",)
    assert rs_files == ("crates/pgdorm-compiler/src/lib.rs",)
    assert len(docs) == 1

    fn_sym = _sym("target_fn", path="app/mod.py")
    span_a = _spans.parse_file_spec("app/mod.py:2-4")
    span_b = _spans.parse_file_spec("app/mod.py:3-5")
    seed_keys, _ = _impact._select_seeds_for_spans({fn_sym.symbol_key: fn_sym}, [span_a, span_b])
    assert seed_keys == [fn_sym.symbol_key]

    # _spans: empty token, bad deletion/range, unmatched deletion, duplicate range/del.
    for bad in ("   ", "~abc", "a-3", "1-b"):
        with pytest.raises(ValueError, match="Invalid line span"):
            _spans._parse_single_token(bad)
    syms = [("py:fn", "FUNCTION", 5, 15), ("file:a.py", "FILE", 1, 20)]
    unmatched_del = _spans.parse_file_spec("a.py:~1")
    assert _spans.select_span_seeds(syms, unmatched_del) == ["file:a.py"]
    dup_span = _spans.parse_file_spec("a.py:6,7,~8,~9")
    assert _spans.select_span_seeds(syms, dup_span) == ["py:fn"]

    # _schema._meta.symbol_meta_to_sparse_dict: empty -> None, populated -> sparse dict.
    assert _meta.symbol_meta_to_sparse_dict(cg.SymbolMeta()) is None
    sparse = _meta.symbol_meta_to_sparse_dict(
        cg.SymbolMeta(schema_name="app", is_pk=True, executions=4)
    )
    assert sparse == {"schema_name": "app", "is_pk": True, "executions": 4}


def test_viz_diff_and_telemetry_parse_edge_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # _diff: empty .git file triggers IndexError, directory .jj/repo triggers OSError.
    git_dir = tmp_path / "empty_git"
    git_dir.mkdir()
    (git_dir / ".git").write_text("", encoding="utf-8")
    assert _diff._detect_git_worktree_base(git_dir) is None

    jj_dir = tmp_path / "dir_jj"
    (jj_dir / ".jj" / "repo").mkdir(parents=True)
    assert _diff._detect_jj_base_repo(jj_dir) is None

    # _telemetry_parse: bad line type, no matching prefix, camel_to_snake, and OSError on shim.
    sites = _tele_parse.extract_callsites(
        {
            "callsites": [
                {"file": "a.py", "line": True},
                {"file": "a.py", "line": "7"},
                {"file": "src/a.py", "line": 12},
            ]
        },
        root_str="/other/root",
    )
    assert sites == [("src/a.py", 12)]
    assert _tele_parse.camel_to_snake("UserProfile") == "user_profile"

    bad_bin = tmp_path / "bad_bin"
    bad_bin.mkdir()
    bad_shebang = "#!/nonexistent/pgdorm_missing_interpreter\n"
    _write_exec_shim(bad_bin / "jj", bad_shebang)
    (tmp_path / ".jj").mkdir(exist_ok=True)
    monkeypatch.setenv("PATH", str(bad_bin))
    assert _tele_parse.collect_vcs_churn(tmp_path) == {}

    # _viz.render_svg_from_dot: OSError on tred, missing dot, OSError on dot.
    _write_exec_shim(bad_bin / "tred", bad_shebang)
    with pytest.raises(ValueError, match="Graphviz 'tred' is not available"):
        _viz.render_svg_from_dot("digraph G {}")

    ok_tred_only = tmp_path / "tred_only"
    ok_tred_only.mkdir()
    _write_exec_shim(
        ok_tred_only / "tred",
        f"#!{sys.executable}\nimport sys\nsys.stdout.write(sys.stdin.read())\n",
    )
    monkeypatch.setenv("PATH", str(ok_tred_only))
    with pytest.raises(ValueError, match="Graphviz 'dot' is not available on PATH"):
        _viz.render_svg_from_dot("digraph G {}")

    _write_exec_shim(ok_tred_only / "dot", bad_shebang)
    with pytest.raises(ValueError, match="Graphviz 'dot' is not available on PATH:"):
        _viz.render_svg_from_dot("digraph G {}")
