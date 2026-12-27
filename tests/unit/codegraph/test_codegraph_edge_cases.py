"""Unit tests covering CodeGraph edge cases across CLI, extractors, query, schema, and sync."""

import importlib
import os
import stat
import sys
from pathlib import Path
from typing import Any, cast

import pytest

import pgdorm.codegraph as cg
from tests.unit.codegraph._helpers import _sym

_audit = importlib.import_module("pgdorm.codegraph._query._audit")
_cli = importlib.import_module("pgdorm.codegraph._cli._app")
_diff = importlib.import_module("pgdorm.codegraph._sync._diff")
_discover = importlib.import_module("pgdorm.codegraph._extract._discover")
_explore_fmt = importlib.import_module("pgdorm.codegraph._query._explore_fmt")
_fmt_audit = importlib.import_module("pgdorm.codegraph._cli._format")
_impact = importlib.import_module("pgdorm.codegraph._query._impact")
_inspect = importlib.import_module("pgdorm.codegraph._query._inspect")
_linker = importlib.import_module("pgdorm.codegraph._extract._linker")
_mcp = importlib.import_module("pgdorm.codegraph._cli._mcp")
_mcp_exec = importlib.import_module("pgdorm.codegraph._cli._mcp")
_md_extract = importlib.import_module("pgdorm.codegraph._extract._md_extract")
_meta = importlib.import_module("pgdorm.codegraph._schema._meta")
_models = importlib.import_module("pgdorm.codegraph._query._models")
_overlay = importlib.import_module("pgdorm.codegraph._query._overlay")
_py_extract = importlib.import_module("pgdorm.codegraph._extract._py_extract")
_spans = importlib.import_module("pgdorm.codegraph._query._spans")
_tele_parse = importlib.import_module("pgdorm.codegraph._sync._telemetry")
_types = importlib.import_module("pgdorm.codegraph._extract._types")
_viz = importlib.import_module("pgdorm.codegraph._query._viz")


def _write_exec_shim(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def test_cli_main_help_exits_zero() -> None:
    assert _cli.main(["--help"]) == 0


async def test_cli_parse_format_and_mcp_edge_cases(tmp_path: Path) -> None:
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
    err = resp["error"]
    assert isinstance(err, dict)
    assert err["code"] == -32602
    assert "'arguments' must be an object" in err["message"]

    assert _mcp_exec.opt_int_arg({"limit": 7}, "limit", 10) == 7

    # Offline `test` command catches diff-runner runtime failure cleanly (exit 1).
    import io

    out_buf, err_buf = io.StringIO(), io.StringIO()
    bad_root = tmp_path / "missing_repo_dir"
    rc_err = await _cli.run_cli(
        ["test", "--stack", "--root", str(bad_root)],
        out_stream=out_buf,
        err_stream=err_buf,
    )
    assert rc_err == 1
    assert "Error:" in err_buf.getvalue()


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
    _linker._load_unchanged_facades(tmp_path, frozenset({"pkg/__init__.py"}), set(), st)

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


def test_linker_and_markdown_edge_cases(tmp_path: Path) -> None:
    st = _linker.new_repo_state(tmp_path)

    # Module-less path (empty module_name) in ingest_py_details and ingest_seed_symbols.
    det_empty_mod = _py_extract.extract_python_details(
        "python/.py", "x = 1\n", root_names=("python",)
    )
    assert det_empty_mod.module_name == ""
    _linker.ingest_py_details(det_empty_mod, st)
    _linker.ingest_seed_symbols(
        (
            _types.SeedSymbol(
                file_path="__init__.py",
                symbol_key="file:__init__.py",
                kind_id=int(_types.NodeKind.FILE),
                language_id=int(_types.LanguageKind.PYTHON),
                name="__init__.py",
                qualified_name="__init__.py",
            ),
        ),
        st,
    )

    # resolve_doc_target: missing doc_code, root-level doc_code fallback, and unknown prefix.
    st.file_symbols["app.py"] = "file:app.py"
    st.doc_anchors[("app.py", "sec")] = "py:app.sec"
    assert _linker.resolve_doc_target("doc_code:missing#x", st) is None
    assert _linker.resolve_doc_target("doc_code:app#sec", st) == "py:app.sec"
    assert _linker.resolve_doc_target("custom:target", st) == "custom:target"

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
    assert await _overlay.search_symbols_in_ws(cast(Any, None), ws, "   ") == []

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

    # _spans.partition_impact_symbols: duplicate doc, docs_tests, examples, test_node_ids.
    doc_sym = _sym("Intro", path="docs/guide.md", kind="DOC_SECTION")
    ex_sym = _sym("run", path="examples/demo_slug.py", kind="FUNCTION")
    test_m = _sym(
        "test_m",
        path="tests/unit/test_m.py",
        kind="METHOD",
        qname="tests.unit.test_m.TestSuite.test_m",
    )
    docs_t_sym = _sym("test_ex", path="tests/docs/test_examples.py", kind="ENTRYPOINT")
    py_f, unit_t, _, _, _, docs_t, docs, nids = _spans.partition_impact_symbols(
        [doc_sym, doc_sym, ex_sym, test_m, docs_t_sym],
        seed_files=["docs/readme.md", "tests/unit/test_seed.py", "tests/integration/test_i.py"],
    )
    assert py_f == ("examples/demo_slug.py",)
    assert "tests/unit/test_m.py" in unit_t
    assert "tests/unit/test_seed.py" in unit_t
    assert "tests/docs/test_docsgen.py" in docs_t
    assert "tests/docs/test_examples.py -k demo_slug" in docs_t
    assert "tests/docs/test_examples.py" in docs_t
    assert "tests/unit/test_m.py::TestSuite::test_m" in nids
    assert len(docs) == 1

    fn_sym = _sym("target_fn", path="app/mod.py")
    span_a = _spans.parse_file_spec("app/mod.py:2-4")
    span_b = _spans.parse_file_spec("app/mod.py:3-5")
    assert span_a is not None
    assert span_b is not None
    seed_keys, _ = _impact._select_seeds_for_spans({fn_sym.symbol_key: fn_sym}, [span_a, span_b])
    assert seed_keys == [fn_sym.symbol_key]
    assert _impact._collect_reached_rows(
        [("py:seed", 3, 1, 1), ("py:a", 3, 2, 1), ("py:a", 3, 5, 2)], {"py:seed"}
    ) == {"py:a": (3, 2, 1)}

    # _spans: empty token, bad deletion/range, unmatched deletion, duplicate range/del.
    for bad in ("   ", "~abc", "a-3", "1-b"):
        with pytest.raises(ValueError, match="Invalid line span"):
            _spans._parse_single_token(bad)
    syms = [("py:fn", "FUNCTION", 5, 15), ("file:a.py", "FILE", 1, 20)]
    unmatched_del = _spans.parse_file_spec("a.py:~1")
    assert unmatched_del is not None
    assert _spans.select_span_seeds(syms, unmatched_del) == ["file:a.py"]
    dup_span = _spans.parse_file_spec("a.py:6,7,~8,~9")
    assert dup_span is not None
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


async def test_codegraph_dml_audit_freshness_impact_trace_and_drop_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace
    from typing import Any, cast

    import pgdorm as pgd

    extract_python_file = importlib.import_module(
        "pgdorm.codegraph._extract._py_extract"
    ).extract_python_file

    audit_mod = importlib.import_module("pgdorm.codegraph._query._audit")
    fresh_mod = importlib.import_module("pgdorm.codegraph._query._freshness")
    impact_mod = importlib.import_module("pgdorm.codegraph._query._impact")
    trace_mod = importlib.import_module("pgdorm.codegraph._query._trace")
    sync_mod = importlib.import_module("pgdorm.codegraph._sync._sync")

    # 1. _py_dml._handle_exec_update resolves target table from `by=` kwarg only
    src = (
        "import pgdorm as pgd\n"
        "class Guest(pgd.Table, schema='desk'):\n"
        "    guest_id: pgd.Col[int] = pgd.pk()\n"
        "    email: pgd.Col[str]\n"
        "async def f(pool, g):\n"
        "    await pool.update(g, by=Guest.email)\n"
    )
    py_dml_mod = importlib.import_module("pgdorm.codegraph._extract._py_dml")
    ext = extract_python_file("app/u.py", src)
    writes = {e.target_key for e in ext.edges if e.kind_id == int(py_dml_mod.EdgeKind.WRITES_TABLE)}
    assert "py:app.u.Guest" in writes

    # 2. _audit._build_col_to_table_map requires e.source_key in nodes
    tbl_sym = cg.SymbolMatch(
        symbol_key="pg:core.region",
        name="region",
        qualified_name="core.region",
        kind="PG_TABLE",
        language="PG",
        file_path="schema.py",
        start_line=1,
        end_line=5,
        signature="",
        is_exported=True,
    )
    e_ok = audit_mod.EdgeView(
        file_path="schema.py",
        source_key="pg:core.region",
        target_key="pg:core.region.code",
        edge_kind="CONTAINS",
        line=2,
        confidence=100,
        detail="",
    )
    e_dangling = audit_mod.EdgeView(
        file_path="schema.py",
        source_key="pg:missing.tbl",
        target_key="pg:missing.tbl.x",
        edge_kind="CONTAINS",
        line=3,
        confidence=100,
        detail="",
    )
    assert audit_mod._build_col_to_table_map({"pg:core.region": tbl_sym}, [e_ok, e_dangling]) == {
        "pg:core.region.code": "core.region"
    }

    # 3. _freshness.resolve_repo_root & ensure_fresh_sync full vs incremental seed branches
    class _FakeFreshPool:
        def __init__(self, row: tuple[str] | None, deleted: int = 0) -> None:
            self._row = row
            self._deleted = deleted

        async def one_or_none(self, _q: object) -> tuple[str] | None:
            return self._row

        async def execute(self, _q: object) -> int:
            return self._deleted

    assert await fresh_mod.resolve_repo_root(cast(Any, _FakeFreshPool(None)), repo_key="r") is None
    res_root = await fresh_mod.resolve_repo_root(
        cast(Any, _FakeFreshPool((str(tmp_path),))), repo_key="r"
    )
    assert res_root is not None
    assert res_root.name == tmp_path.name

    (tmp_path / "m.py").write_text("x = 1\n", encoding="utf-8")
    scope = cg.WorkspaceScope(repo_key="r", workspace="main")
    sync_calls: list[str] = []

    async def _fake_sync(*_a: object, **_kw: object) -> object:
        sync_calls.append("full")
        return SimpleNamespace(files_upserted=1, files_deleted=0, files_tombstoned=0)

    async def _fake_apply_inc(*_a: object, **_kw: object) -> object:
        sync_calls.append("inc")
        return SimpleNamespace(files_upserted=0, files_deleted=0, files_tombstoned=0)

    seed_val: object = None

    async def _fake_seed(*_a: object, **_kw: object) -> object:
        return seed_val

    monkeypatch.setattr(fresh_mod, "load_effective_seed", _fake_seed)
    monkeypatch.setattr(fresh_mod, "sync_workspace", _fake_sync)
    monkeypatch.setattr(fresh_mod, "sync_delta_extraction", _fake_apply_inc)
    r_full = await fresh_mod.ensure_fresh_sync(
        cast(Any, _FakeFreshPool(None)), tmp_path, scope=scope
    )
    assert r_full.synced is True
    seed_val = ({}, {})
    await fresh_mod.ensure_fresh_sync(cast(Any, _FakeFreshPool(None)), tmp_path, scope=scope)
    assert sync_calls == ["full", "inc"]

    # 4. _impact._build_recursive_walk_query uses strict `<` for hub in-degree threshold
    overlay_mod = importlib.import_module("pgdorm.codegraph._query._overlay")
    ws_obj = overlay_mod.ResolvedWorkspace(
        repo_id=1,
        repo_key="r",
        root_path=".",
        workspace="main",
        ws_id=1,
        base_ws_id=1,
        is_base=True,
        fallback_to_base=False,
        overlay_paths=frozenset(),
        tombstones=frozenset(),
    )
    imp_sql = pgd.compile(
        impact_mod._build_recursive_walk_query(ws_obj, ("py:a",), max_depth=2)
    ).sql
    assert "deg < " in imp_sql
    assert "deg <= " not in imp_sql
    assert "depth < " in imp_sql
    assert "depth <= " not in imp_sql

    # 5. _trace._build_trace_adjacency filters _SKIP_TRACE_EDGES and respects direction
    node_a = cg.SymbolMatch(
        symbol_key="py:a",
        name="a",
        qualified_name="a",
        kind="FUNCTION",
        language="PYTHON",
        file_path="python/a.py",
        start_line=1,
        end_line=2,
        signature="()",
        is_exported=True,
    )
    node_b = cg.SymbolMatch(
        symbol_key="py:b",
        name="b",
        qualified_name="b",
        kind="FUNCTION",
        language="PYTHON",
        file_path="python/b.py",
        start_line=1,
        end_line=2,
        signature="()",
        is_exported=True,
    )
    raw_edges = [
        ("python/a.py", "py:a", "py:b", "CALLS", 1, 100, ""),
        ("python/a.py", "py:a", "py:b", "CONTAINS", 1, 100, ""),
    ]
    fwd_only, _ = trace_mod._build_trace_adj(
        raw_edges, {"py:a": node_a, "py:b": node_b}, direction="forward", include_tests=False
    )
    assert "py:a" in fwd_only
    assert "py:b" not in fwd_only
    assert [e[1] for e in fwd_only["py:a"]] == ["CALLS"]
    rev_only, _ = trace_mod._build_trace_adj(
        raw_edges, {"py:a": node_a, "py:b": node_b}, direction="reverse", include_tests=False
    )
    assert "py:b" in rev_only
    assert "py:a" not in rev_only

    # 6. _sync.drop_workspace returns False on 0 deleted and True on 1 deleted
    assert (
        await sync_mod.drop_workspace(
            cast(Any, _FakeFreshPool(None, deleted=0)), repo_key="r", workspace="w"
        )
        is False
    )
    assert (
        await sync_mod.drop_workspace(
            cast(Any, _FakeFreshPool(None, deleted=1)), repo_key="r", workspace="w"
        )
        is True
    )
