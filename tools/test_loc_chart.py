import os
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

from archmap import loc_chart
from archmap.loc_chart import Category, Slice

_VIEWBOX_RE = re.compile(r'viewBox="0 0 860 (\d+)"')
_LEGEND_TEXT_Y_RE = re.compile(r'<text x="(?:453|467|830)" y="([0-9.]+)"')


@pytest.fixture(scope="module")
def repo_categories() -> tuple[Category, ...]:
    return loc_chart.collect_categories()


def test_collect_categories_splits_six_python_subsystems_and_four_test_tiers(
    repo_categories: tuple[Category, ...],
) -> None:
    by_name = {cat.name: cat for cat in repo_categories}

    assert set(by_name) == {"Python", "Tests", "Docs & Examples", "Tools & Bench"}

    python_labels = {s.label for s in by_name["Python"].slices}
    assert python_labels == {
        "Migrations & assimilation",
        "Typed SQL compiler & query AST",
        "1-RTT binary wire & runtime",
        "Models, schema IR & enums",
        "CodeGraph indexer & MCP",
        "SQL coverage & testing toolkit",
    }

    test_labels = {s.label for s in by_name["Tests"].slices}
    assert test_labels == {
        "Unit tests",
        "Integration tests (PG 18/19)",
        "Architecture, compat & support",
        "Docs & typing tests",
    }

    for cat in repo_categories:
        assert cat.sloc > 0
        assert cat.sloc == sum(s.sloc for s in cat.slices)
        assert all(s.sloc > 0 for s in cat.slices)


def test_label_classifiers_bucket_python_subsystems_and_test_tiers() -> None:
    assert loc_chart.python_label(("python", "pgdorm", "migrate", "_plan", "_diff.py")) == (
        "Migrations & assimilation"
    )
    assert loc_chart.python_label(("python", "pgdorm", "query", "_compile", "_select.py")) == (
        "Typed SQL compiler & query AST"
    )
    assert loc_chart.python_label(("python", "pgdorm", "runtime", "_pool", "_pool.py")) == (
        "1-RTT binary wire & runtime"
    )
    assert loc_chart.python_label(("python", "pgdorm", "model", "_schema", "_table.py")) == (
        "Models, schema IR & enums"
    )
    assert loc_chart.python_label(("python", "pgdorm", "_compat.py")) == (
        "Models, schema IR & enums"
    )
    assert loc_chart.python_label(("python", "pgdorm", "codegraph", "_cli", "_app.py")) == (
        "CodeGraph indexer & MCP"
    )
    assert loc_chart.python_label(("python", "pgdorm", "runtime", "_sql_cov", "_recorder.py")) == (
        "SQL coverage & testing toolkit"
    )
    assert loc_chart.python_label(("python", "pgdorm", "testing", "_pytest_plugin.py")) == (
        "SQL coverage & testing toolkit"
    )
    assert loc_chart.python_label(("python", "_pgdorm_pytest", "__init__.py")) == (
        "SQL coverage & testing toolkit"
    )

    assert loc_chart.tests_label(("tests", "unit", "query", "test_query_compile.py")) == (
        "Unit tests"
    )
    assert (
        loc_chart.tests_label(
            ("tests", "integration", "testing", "test_sql_branch_coverage_live.py")
        )
        == "Integration tests (PG 18/19)"
    )
    assert loc_chart.tests_label(("tests", "architecture", "test_layers.py")) == (
        "Architecture, compat & support"
    )
    assert loc_chart.tests_label(("tests", "compat", "test_compat.py")) == (
        "Architecture, compat & support"
    )
    assert loc_chart.tests_label(("tests", "conftest.py")) == "Architecture, compat & support"
    assert loc_chart.tests_label(("tests", "docs", "test_docs.py")) == "Docs & typing tests"
    assert loc_chart.tests_label(("tests", "typing", "test_typing.py")) == "Docs & typing tests"


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_collect_categories_prunes_skipped_dirs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_text(tmp_path / "python/pgdorm/query/_compile/_select.py", "# comment\nx = 1\ny = 2\n")
    _write_text(tmp_path / "python/pgdorm/codegraph/_sync/_sync.py", "a = 1\n")
    _write_text(tmp_path / "tests/unit/migrate/test_plan.py", "assert True\n")
    _write_text(tmp_path / "tests/integration/crud/test_crud.py", "assert True\n")
    _write_text(tmp_path / "tests/docs/test_examples.py", "assert True\n")
    _write_text(tmp_path / "tests/architecture/test_layers.py", "assert True\n")
    _write_text(tmp_path / "docs/index.md", "# Title\n\nBody\n")
    _write_text(tmp_path / "examples/demo.py", "print(1)\n")
    _write_text(tmp_path / "tools/check.py", "VALUE = 1\n")
    _write_text(tmp_path / "bench/run.py", "RUN = 1\n")
    _write_text(tmp_path / "top_level_ignored.py", "IGNORED = 1\n")

    skipped_files = (
        ".venv/lib/site.py",
        ".research/notes.md",
        ".git/config.txt",
        ".jj/repo/op.txt",
        "dist/pkg.py",
        ".cache/entry.py",
        "python/pgdorm/__pycache__/stale.py",
    )
    for rel in skipped_files:
        _write_text(tmp_path / rel, "line1\nline2\nline3\nline4\n")

    visited_dirs: list[Path] = []
    real_walk = os.walk

    def _recording_walk(
        top: Path | str,
    ) -> Iterator[tuple[str, list[str], list[str]]]:
        for dirpath, dirnames, filenames in real_walk(top):
            visited_dirs.append(Path(dirpath))
            yield dirpath, dirnames, filenames

    monkeypatch.setattr(loc_chart.os, "walk", _recording_walk)
    categories = loc_chart.collect_categories(tmp_path)

    for visited in visited_dirs:
        rel_parts = visited.relative_to(tmp_path).parts
        assert not any(part in loc_chart._SKIP_DIRS for part in rel_parts), (
            f"os.walk descended into skipped directory: {visited}"
        )

    by_name = {cat.name: {s.label: s.sloc for s in cat.slices} for cat in categories}
    assert by_name == {
        "Python": {
            "Typed SQL compiler & query AST": 2,
            "CodeGraph indexer & MCP": 1,
        },
        "Tests": {
            "Unit tests": 1,
            "Integration tests (PG 18/19)": 1,
            "Architecture, compat & support": 1,
            "Docs & typing tests": 1,
        },
        "Docs & Examples": {"Documentation": 2, "Executable examples & wire SQL": 1},
        "Tools & Bench": {"Docsgen, archmap & CI tools": 1, "ORM benchmark suite": 1},
    }

    out_svg = loc_chart.write_loc_chart(tmp_path, tmp_path / "out" / "codebase_loc.svg")
    assert out_svg.is_file()
    assert _VIEWBOX_RE.search(out_svg.read_text(encoding="utf-8")) is not None


def test_render_svg_height_fits_all_legend_rows_and_tracks_non_prod_pct(
    repo_categories: tuple[Category, ...],
) -> None:
    svg = loc_chart.render_svg(repo_categories)

    vb = _VIEWBOX_RE.search(svg)
    assert vb is not None
    height = int(vb.group(1))
    assert f'<rect width="860" height="{height}" rx="12" class="loc-bg"/>' in svg

    legend_ys = [float(m.group(1)) for m in _LEGEND_TEXT_Y_RE.finditer(svg)]
    assert legend_ys
    assert height >= max(legend_ys) + 20.0

    # Synthetic check: 60% Python prod -> 40% tests, docs & tools.
    synthetic = (
        Category(
            name="Python", color="#3b4bdb", slices=(Slice(label="p", sloc=600, color="#3b4bdb"),)
        ),
        Category(
            name="Tests", color="#0c8f78", slices=(Slice(label="t", sloc=400, color="#0c8f78"),)
        ),
    )
    synth_svg = loc_chart.render_svg(synthetic)
    assert "40% tests, docs &amp; tools" in synth_svg
