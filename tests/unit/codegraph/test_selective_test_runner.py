"""Unit tests for offline selective test runner, pgdorm-codegraph test CLI, and viz helpers."""

import importlib
import io
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import pytest

import pgdorm.codegraph as cg

_diff_parse: Any = importlib.import_module("pgdorm.codegraph._cli._diff_parse")
_discover: Any = importlib.import_module("pgdorm.codegraph._extract._discover")
_offline: Any = importlib.import_module("pgdorm.codegraph._query._offline")
_spans: Any = importlib.import_module("pgdorm.codegraph._query._spans")
_test_cmd: Any = importlib.import_module("pgdorm.codegraph._cli._test_cmd")
_viz: Any = importlib.import_module("pgdorm.codegraph._query._viz")


def _seed_python_app(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "pyproject.toml").write_text(
        '[tool.hatch.build.targets.wheel]\npackages = ["python/app"]\n',
        encoding="utf-8",
    )
    app = root / "python" / "app"
    app.mkdir(parents=True)
    (app / "__init__.py").write_text("from .models import Widget\n", encoding="utf-8")
    (app / "models.py").write_text(
        "import pgdorm as pgd\n\n"
        'class Widget(pgd.Table, schema="shop"):\n'
        "    widget_id: pgd.Col[int] = pgd.pk()\n"
        "    title: pgd.Col[str] = pgd.col()\n",
        encoding="utf-8",
    )
    (app / "service.py").write_text(
        "import pgdorm as pgd\n"
        "from app.models import Widget\n\n"
        "def load_widgets():\n"
        "    return pgd.select(Widget)\n",
        encoding="utf-8",
    )
    unit = root / "tests" / "unit"
    unit.mkdir(parents=True)
    (unit / "test_service.py").write_text(
        "from app.service import load_widgets\n\n"
        "def _helper():\n"
        "    return load_widgets()\n\n"
        "def test_load_widgets():\n"
        "    assert _helper() is not None\n"
        "    assert load_widgets() is not None\n"
        "    assert load_widgets() is not None\n\n"
        "class TestSuite:\n"
        "    def test_method_case(self):\n"
        "        assert load_widgets() is not None\n",
        encoding="utf-8",
    )
    integ = root / "tests" / "integration"
    integ.mkdir(parents=True)
    (integ / "test_live_widgets.py").write_text(
        "from app.service import load_widgets\n\n"
        "def test_live():\n"
        "    assert load_widgets() is not None\n",
        encoding="utf-8",
    )
    docs_tests = root / "tests" / "docs"
    docs_tests.mkdir(parents=True)
    (docs_tests / "test_docs_only.py").write_text(
        "from app.service import load_widgets\n\n"
        "def test_docs_case():\n"
        "    assert load_widgets() is not None\n",
        encoding="utf-8",
    )
    ex = root / "examples"
    ex.mkdir(parents=True)
    (ex / "widget_tour.py").write_text(
        "from app.service import load_widgets\n\nload_widgets()\nload_widgets()\n",
        encoding="utf-8",
    )
    docs = root / "docs"
    docs.mkdir(parents=True)
    (docs / "widgets.md").write_text("# Widgets\n\nUses `Widget`.\n", encoding="utf-8")


def test_offline_selection_column_impact_and_warm_cache_speed(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _seed_python_app(repo)
    cache_file = tmp_path / "cache.json"

    # Cold run builds cache and propagates PG_COLUMN -> parent PG_TABLE -> tests.
    cold = cg.select_tests_offline(
        repo,
        symbols=["Widget.title"],
        cache_path=cache_file,
    )
    assert cold.source == "offline"
    assert "tests/unit/test_service.py" in cold.unit_tests
    assert "tests/integration/test_live_widgets.py" in cold.integration_tests
    assert "tests/unit/test_service.py::test_load_widgets" in cold.test_node_ids
    assert "tests/unit/test_service.py::TestSuite::test_method_case" in cold.test_node_ids
    assert cache_file.is_file()

    # Warm run must reuse (mtime_ns, size) cache and run well under 80 ms.
    t0 = time.monotonic()
    warm = cg.select_tests_offline(
        repo,
        files=["python/app/models.py", "examples/widget_tour.py", "docs/widgets.md"],
        cache_path=cache_file,
    )
    elapsed_ms = (time.monotonic() - t0) * 1000.0
    assert elapsed_ms < 80.0
    assert "tests/unit/test_service.py" in warm.unit_tests
    assert "tests/docs/test_examples.py -k widget_tour" in warm.docs_tests
    assert "tests/docs/test_docsgen.py" in warm.docs_tests

    # Delete a doc and a unit test file; deleted test stays in changed_files, NOT runnable targets.
    (repo / "docs" / "widgets.md").unlink()
    deleted_test = "tests/unit/test_deleted_old.py"
    after_del = cg.select_tests_offline(
        repo,
        files=["python/app/service.py", "pyproject.toml", deleted_test, "docs/widgets.md"],
        cache_path=cache_file,
    )
    assert deleted_test in after_del.changed_files
    assert deleted_test not in after_del.unit_tests
    assert "tests/unit/test_service.py" in after_del.unit_tests
    assert "tests/docs/test_docsgen.py" in after_del.docs_tests

    # Warm stat-clean cache hit skips re-extraction completely.
    stat_clean = cg.select_tests_offline(
        repo, files=["python/app/service.py"], cache_path=cache_file
    )
    assert "tests/unit/test_service.py" in stat_clean.unit_tests

    # Exercise corrupt cache JSON, OSError save, hub dampening, and classification edge branches.
    assert _offline._load_cache(tmp_path / "missing.json") == ([], {})
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not-json", encoding="utf-8")
    assert _offline._load_cache(bad_json) == ([], {})
    bad_json.write_text('{"v": 999, "k": [], "files": {}}', encoding="utf-8")
    assert _offline._load_cache(bad_json) == ([], {})
    bad_json.write_text('{"v": 5, "k": [], "files": "nope"}', encoding="utf-8")
    assert _offline._load_cache(bad_json) == ([], {})
    assert _offline._decode_cached_edges([], {"bad": "not-dict", "ok": {"edges": "nope"}}) == {
        "ok": {"edges": []}
    }
    assert _offline._is_cache_stat_clean({"a.py": {"sz": 1, "mt": 2}}, {"a.py": (1, 9)}) is False
    existing, seeds = _offline._existing_meta_and_seeds(
        {"a.py": "not-a-dict", "b.py": {"syms": "not-a-list"}, "c.py": {"syms": [["short"]]}}
    )
    assert "b.py" in existing
    assert seeds == []
    # _intern_and_save_cache absorbs OSError when parent is a regular file.
    blocker = tmp_path / "not_a_dir"
    blocker.write_text("x", encoding="utf-8")
    _offline._intern_and_save_cache(blocker / "cache.json", {"x.py": {"edges": "nope"}})
    # _index_file_syms / _index_file_edges handle non-list gracefully.
    _offline._index_file_syms("a.py", None, collect_span=False, sym_info={}, by_file={})
    _offline._index_file_edges([], None, {})
    # Hub dampening + max_depth=0 + already visited in _bfs_offline_reverse.
    hub_adj = {"hub": [f"c{i}" for i in range(35)], "seed": ["hub", "seed"]}
    reached = _offline._bfs_offline_reverse(["seed"], hub_adj, max_depth=2)
    assert "hub" in reached
    assert "c0" not in reached
    assert _offline._bfs_offline_reverse(["seed"], hub_adj, max_depth=0) == {"seed"}
    assert (
        _offline._node_id_from_tuple(
            ("tests/unit/t.py", int(cg.NodeKindType.CLASS), "test_C", "t.test_C")
        )
        is None
    )
    _offline._add_symbol_seeds(["   "], {}, set(), [])
    py_f, u_t, i_t, d_t, nids = _offline._classify_offline_hits(
        ["tests/docs/test_d.py", "tests/integration/test_i.py", "pyproject.toml"],
        {"missing_key"},
        {},
        present_files={
            "tests/docs/test_d.py": {},
            "tests/integration/test_i.py": {},
            "pyproject.toml": {},
        },
    )
    assert py_f == ()
    assert u_t == ()
    assert i_t == ("tests/integration/test_i.py",)
    assert d_t == ("tests/docs/test_d.py",)
    assert nids == ()


async def test_cli_test_command_offline_tiers_json_dry_run_and_exec(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PGDORM_CODEGRAPH_DSN", raising=False)
    repo = tmp_path / "cli_repo"
    _seed_python_app(repo)
    cache_file = tmp_path / "cli_cache.json"

    # Dry-run with --node-ids and --tier unit.
    out = io.StringIO()
    cmd = _test_cmd.TestCmdOptions(
        files=("python/app/models.py",),
        tier="unit",
        node_ids=True,
        dry_run=True,
        no_sync=True,
    )
    scope = cg.WorkspaceScope(repo_key="cli_repo")
    rc = await _test_cmd.run_test_command(
        cmd, scope=scope, root=repo, out=out, cache_path=cache_file
    )
    assert rc == 0
    txt = out.getvalue()
    assert "source=offline" in txt
    assert "tests/unit/test_service.py::test_load_widgets" in txt
    assert "tests/integration/test_live_widgets.py" not in txt

    # --json output with --tier all + --diff using fake VCS runner.
    out_json = io.StringIO()
    (repo / ".jj").mkdir()
    cmd_json = _test_cmd.TestCmdOptions(stack=True, tier="all", as_json=True, dry_run=True)
    rc_j = await _test_cmd.run_test_command(
        cmd_json,
        scope=scope,
        root=repo,
        out=out_json,
        diff_runner=lambda _argv, **_kw: (
            "--- a/python/app/models.py\n+++ b/python/app/models.py\n@@ -1,3 +1,3 @@\n"
        ),
        cache_path=cache_file,
    )
    assert rc_j == 0
    payload = json.loads(out_json.getvalue())
    assert payload["source"] == "offline"
    assert payload["diff_range"] == "trunk()..@"
    assert "tests/unit/test_service.py" in payload["unit_tests"]
    assert "tests/integration/test_live_widgets.py" in payload["integration_tests"]

    # Non-dry-run invokes pytest_runner with plain + docs commands and returns non-zero on failure.
    seen_cmds: list[list[str]] = []

    def _ok_runner(argv: list[str], *, cwd: Path, capture: bool) -> int:
        assert cwd == repo.resolve()
        assert capture is False
        seen_cmds.append(list(argv))
        return 0

    cmd_exec = _test_cmd.TestCmdOptions(
        files=("python/app/models.py", "examples/widget_tour.py"), tier="all"
    )
    out_exec = io.StringIO()
    rc_e = await _test_cmd.run_test_command(
        cmd_exec,
        scope=scope,
        root=repo,
        out=out_exec,
        pytest_runner=_ok_runner,
        cache_path=cache_file,
    )
    assert rc_e == 0
    assert any("tests/unit/test_service.py" in c for c in seen_cmds)
    assert any("-k" in c and "widget_tour" in c for c in seen_cmds)

    # Text summary with diff_range and unreachable DSN fallback to offline.
    out_diff_txt = io.StringIO()
    cmd_diff_txt = _test_cmd.TestCmdOptions(
        stack=True, tier="unit", dry_run=True, dsn="postgresql://127.0.0.1:1/bad"
    )
    rc_dt = await _test_cmd.run_test_command(
        cmd_diff_txt,
        scope=scope,
        root=repo,
        out=out_diff_txt,
        diff_runner=lambda _argv, **_kw: (
            "--- a/python/app/models.py\n+++ b/python/app/models.py\n@@ -1,3 +1,3 @@\n"
        ),
        cache_path=cache_file,
    )
    assert rc_dt == 0
    assert "[diff: trunk()..@]" in out_diff_txt.getvalue()

    # Empty selection returns 0 without running pytest.
    out_empty = io.StringIO()
    cmd_empty = _test_cmd.TestCmdOptions(files=("README.md",), tier="unit")
    rc_empty = await _test_cmd.run_test_command(
        cmd_empty,
        scope=scope,
        root=repo,
        out=out_empty,
        pytest_runner=_ok_runner,
        cache_path=cache_file,
    )
    assert rc_empty == 0
    assert "no impacted tests found" in out_empty.getvalue()

    # Failing pytest runner propagates its exit code.
    def _fail_runner(_argv: list[str], *, cwd: Path, capture: bool) -> int:
        assert cwd == repo.resolve()
        assert capture is False
        return 1

    rc_fail = await _test_cmd.run_test_command(
        cmd_exec,
        scope=scope,
        root=repo,
        out=io.StringIO(),
        pytest_runner=_fail_runner,
        cache_path=cache_file,
    )
    assert rc_fail == 1

    # Invalid tier raises ValueError.
    with pytest.raises(ValueError, match="Invalid --tier"):
        await _test_cmd.run_test_command(
            _test_cmd.TestCmdOptions(tier="bogus"),
            scope=scope,
            root=repo,
            out=io.StringIO(),
        )

    # Tier filtering + fallback when file has no node_ids + default pytest runner.
    t_only = _test_cmd._targets_for_files(
        ["tests/unit/a.py"], [], use_node_ids=True, predicate=lambda _p: True
    )
    assert t_only == ["tests/unit/a.py"]
    sel_stub = _offline.TestSelectionResult(
        changed_files=("a.py",),
        seed_symbols=(),
        python_files=(),
        unit_tests=("tests/unit/u.py",),
        integration_tests=("tests/integration/i.py",),
        docs_tests=("tests/docs/test_docsgen.py",),
    )
    assert _test_cmd.build_tier_targets(sel_stub, tier="integration", use_node_ids=False) == (
        ["tests/integration/i.py"],
        [],
    )
    assert _test_cmd.build_tier_targets(sel_stub, tier="docs", use_node_ids=False) == (
        [],
        ["tests/docs/test_docsgen.py"],
    )
    assert (
        _test_cmd._default_pytest_runner(
            [sys.executable, "-m", "pytest", "--version"], cwd=tmp_path, capture=True
        )
        == 0
    )


def test_viz_layers_diff_and_spans_helpers(tmp_path: Path) -> None:
    assert _viz._complexity_heat_fill(16) == "#FADBD8"
    assert _viz._complexity_heat_fill(12) == "#FDEBD0"
    assert _viz._complexity_heat_fill(7) == "#FEF9E7"
    assert _viz._complexity_heat_fill(2) == "#EBF7EC"
    assert _viz._package_layer_name("python/pgdorm/query/_compile/a.py") == "pgdorm.query"
    assert _viz._package_layer_name("tools/impact.py") == "tools"
    assert _viz._package_layer_name("root.py") == "root"
    assert _viz._package_layer_name("") == "root"
    cyclic = _viz._detect_cycle_edges({("a", "b"): 2, ("b", "a"): 1, ("b", "c"): 3})
    assert cyclic == {("a", "b"), ("b", "a")}
    assert _viz._has_path({"a": {"b", "a"}, "b": {"c"}}, "a", "z") is False
    dot = _viz.render_dot_graph(
        "layers:demo",
        (_viz.DotNode(node_id="a", label="a", fillcolor="#FADBD8"),),
        (
            _viz.DotEdge(
                source_id="a", target_id="b", label="1 (CYCLE)", color="#C0392B", style="bold"
            ),
            _viz.DotEdge(source_id="b", target_id="c"),
        ),
    )
    assert 'fillcolor="#FADBD8"' in dot
    assert 'color="#C0392B"' in dot
    assert 'style="bold"' in dot

    # Schema node label with >8 columns triggers (+N more) truncation.
    tbl = cg.SymbolMatch(
        symbol_key="py:m.Big",
        name="Big",
        qualified_name="m.Big",
        kind="PG_TABLE",
        language="PYTHON",
        file_path="m.py",
        start_line=1,
        end_line=20,
        signature="class Big(Table)",
        is_exported=True,
        metadata=cg.SymbolMeta(schema_name="public", is_read_only=True),
    )
    cols = [
        cg.SymbolMatch(
            symbol_key=f"py:m.Big.c{i}",
            name=f"c{i}",
            qualified_name=f"m.Big.c{i}",
            kind="PG_COLUMN",
            language="PYTHON",
            file_path="m.py",
            start_line=i + 1,
            end_line=i + 1,
            signature="",
            is_exported=True,
            metadata=cg.SymbolMeta(is_pk=(i == 0), is_fk=(i == 1)),
        )
        for i in range(10)
    ]
    lbl, kind = _viz._format_schema_node_label(tbl, cols, 2)
    assert "(+2 more)" in lbl
    assert "read_only" in lbl
    assert "migrations:2" in lbl
    assert kind == "PG_TABLE"

    # Empty jj working copy AND empty @- returns empty spans cleanly.
    jj_dir = tmp_path / "jj_empty"
    (jj_dir / ".jj").mkdir(parents=True)
    res_empty = _diff_parse.collect_diff_result(jj_dir, runner=lambda _argv, **_kw: "")
    assert res_empty.spans == ()

    # Fast-bucket .gitignore matching (no negations) and OSError guards in _discover.
    gi_repo = tmp_path / "gi_repo"
    (gi_repo / "gen").mkdir(parents=True)
    (gi_repo / "skip_dir").mkdir()
    (gi_repo / ".gitignore").write_text("gen/*.py\n*_gen.py\nskip_dir/\n", encoding="utf-8")
    (gi_repo / "gen" / "auto.py").write_text("x = 1\n", encoding="utf-8")
    (gi_repo / "skip_dir" / "a.py").write_text("x = 1\n", encoding="utf-8")
    (gi_repo / "foo_gen.py").write_text("x = 1\n", encoding="utf-8")
    (gi_repo / "keep.py").write_text("x = 1\n", encoding="utf-8")
    assert set(_discover.discover_source_stats(gi_repo)) == {"keep.py"}
    assert _discover._stat_regular(tmp_path / "missing_regular.py") is None
    _discover._scan_dir(str(tmp_path / "missing_dir"), "", _discover._parse_gitignore(gi_repo), {})

    # _spans non-test helper inside test file + non-py seed file.
    helper_sym = cg.SymbolMatch(
        symbol_key="py:tests.unit.test_a.helper",
        name="helper",
        qualified_name="tests.unit.test_a.helper",
        kind="FUNCTION",
        language="PYTHON",
        file_path="tests/unit/test_a.py",
        start_line=1,
        end_line=2,
        signature="()",
        is_exported=True,
    )
    assert _spans._test_node_id_for_symbol(helper_sym) is None
    part = _spans.partition_impact_symbols([helper_sym], seed_files=["pyproject.toml"])
    assert "tests/unit/test_a.py" in part[1]

    # build_pytest_commands combines plain docs targets with plain_targets and splits `-k` docs
    cmds = _test_cmd.build_pytest_commands(
        ["tests/unit/test_a.py"],
        ["tests/integration/docs/test_plain.py", "tests/integration/docs/test_f.py -k smoke"],
        python_exe="py",
    )
    assert cmds == [
        [
            "py",
            "-m",
            "pytest",
            "-q",
            "tests/unit/test_a.py",
            "tests/integration/docs/test_plain.py",
        ],
        ["py", "-m", "pytest", "-q", "tests/integration/docs/test_f.py", "-k", "smoke"],
    ]

    # default_cache_path hashes resolved root under system temp dir
    offline_m = importlib.import_module("pgdorm.codegraph._query._offline")
    cp = offline_m.default_cache_path(Path.cwd())
    assert cp.parent.name == "pgdorm-codegraph"
    assert cp.name.startswith("index-")
    assert cp.suffix == ".json"

    # Touching a file without content changes updates cached mtime_ns so next call is stat-clean.
    touch_repo = tmp_path / "touch_repo"
    touch_repo.mkdir()
    mod_file = touch_repo / "app.py"
    mod_file.write_text("def alpha() -> int:\n    return 1\n", encoding="utf-8")
    touch_cache = tmp_path / "touch_cache.json"
    offline_m.select_tests_offline(touch_repo, files=("app.py",), cache_path=touch_cache)
    st0 = mod_file.stat()
    os.utime(mod_file, ns=(st0.st_atime_ns, st0.st_mtime_ns + 5_000_000))
    offline_m.select_tests_offline(touch_repo, files=("app.py",), cache_path=touch_cache)
    cache_mt1 = touch_cache.stat().st_mtime_ns
    # Second call after refresh hits stat-clean fast path and does not rewrite cache.
    offline_m.select_tests_offline(touch_repo, files=("app.py",), cache_path=touch_cache)
    assert touch_cache.stat().st_mtime_ns == cache_mt1
