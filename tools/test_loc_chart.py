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


def test_collect_categories_splits_rust_and_python_with_sql_coverage(
    repo_categories: tuple[Category, ...],
) -> None:
    by_name = {cat.name: cat for cat in repo_categories}

    assert "Core" not in by_name
    assert {"Rust", "Python", "Tests", "Docs & Examples", "Tools & Bench"} <= set(by_name)

    rust_labels = {s.label for s in by_name["Rust"].slices}
    assert {
        "SQL & DDL compiler",
        "Wire protocol & Arrow",
        "SQL branch coverage",
        "Schema IR & ERD",
        "PyO3 FFI bridge",
    } == rust_labels

    python_labels = {s.label for s in by_name["Python"].slices}
    assert {
        "Schema migrations & assimilation",
        "Models, types & routines",
        "Typed query builder",
        "Pools, pipelines & runtime",
        "SQL coverage & testing",
    } == python_labels

    test_labels = {s.label for s in by_name["Tests"].slices}
    assert "SQL branch coverage tests" in test_labels

    for cat in repo_categories:
        assert cat.sloc > 0
        assert cat.sloc == sum(s.sloc for s in cat.slices)
        assert all(s.sloc > 0 for s in cat.slices)


def test_label_classifiers_bucket_sql_coverage_paths() -> None:
    assert loc_chart.rust_label(("crates", "pgdorm-compiler", "src", "coverage", "extract.rs")) == (
        "SQL branch coverage"
    )
    assert loc_chart.rust_label(("crates", "pgdorm-wire", "src", "conn", "probe.rs")) == (
        "SQL branch coverage"
    )
    assert loc_chart.rust_label(("crates", "pgdorm-py", "src", "query", "coverage.rs")) == (
        "SQL branch coverage"
    )
    assert loc_chart.rust_label(("crates", "pgdorm-compiler", "src", "ddl.rs")) == (
        "SQL & DDL compiler"
    )
    assert loc_chart.rust_label(("crates", "pgdorm-ir", "src", "schema.rs")) == "Schema IR & ERD"

    assert loc_chart.python_label(("python", "pgdorm", "runtime", "_sql_cov.py")) == (
        "SQL coverage & testing"
    )
    assert loc_chart.python_label(("python", "pgdorm", "runtime", "_sql_cov_report.py")) == (
        "SQL coverage & testing"
    )
    assert loc_chart.python_label(("python", "pgdorm", "testing", "_pytest_plugin.py")) == (
        "SQL coverage & testing"
    )
    assert loc_chart.python_label(("python", "_pgdorm_pytest", "__init__.py")) == (
        "SQL coverage & testing"
    )
    assert loc_chart.python_label(("python", "pgdorm", "runtime", "_pool.py")) == (
        "Pools, pipelines & runtime"
    )
    assert loc_chart.python_label(("python", "pgdorm", "migrate", "_plan", "_diff.py")) == (
        "Schema migrations & assimilation"
    )
    assert loc_chart.python_label(("python", "pgdorm", "query", "_select.py")) == (
        "Typed query builder"
    )
    assert loc_chart.python_label(("python", "pgdorm", "_pgdorm.pyi")) == (
        "Models, types & routines"
    )

    assert loc_chart.tests_label(("tests", "unit", "test_sql_coverage_plugin.py")) == (
        "SQL branch coverage tests"
    )
    assert (
        loc_chart.tests_label(
            ("tests", "integration", "testing", "test_sql_branch_coverage_live.py")
        )
        == "SQL branch coverage tests"
    )
    assert loc_chart.tests_label(("tests", "unit", "migrate", "test_migrate_pure.py")) == (
        "Migration tests"
    )
    assert loc_chart.tests_label(("tests", "unit", "query", "test_query_compile.py")) == (
        "ORM & runtime tests"
    )
    assert loc_chart.tests_label(("tests", "cases", "test_case.py")) == "Real-app cases"
    assert loc_chart.tests_label(("tests", "architecture", "test_layers.py")) == (
        "Architecture & support"
    )


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_collect_categories_prunes_skipped_dirs_and_splits_rust_tests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_text(
        tmp_path / "crates/pgdorm-compiler/src/ddl.rs",
        "// comment\npub fn emit() {}\n\n"
        "#[cfg(test)]\nmod tests {\n    fn it_works() {}\n}\n"
        "#[cfg(test)] use super::emit;\n"
        "#[cfg(test)] fn inline_helper() { emit(); }\n",
    )
    _write_text(
        tmp_path / "crates/pgdorm-compiler/src/coverage/extract.rs",
        "pub fn probe() -> usize {\n    1\n}\n",
    )
    _write_text(tmp_path / "crates/pgdorm-compiler/tests/sql_coverage_test.rs", "fn t() {}\n")
    _write_text(tmp_path / "python/pgdorm/query/_select.py", "# comment\nx = 1\ny = 2\n")
    _write_text(tmp_path / "tests/unit/migrate/test_plan.py", "assert True\n")
    _write_text(tmp_path / "docs/index.md", "# Title\n\nBody\n")
    _write_text(tmp_path / "examples/demo.py", "print(1)\n")
    _write_text(tmp_path / "tools/check.py", "VALUE = 1\n")
    _write_text(tmp_path / "bench/run.py", "RUN = 1\n")
    _write_text(tmp_path / "top_level_ignored.py", "IGNORED = 1\n")

    # Populate top-level and nested skipped directories with noise files.
    skipped_files = (
        "target/debug/huge.rs",
        ".venv/lib/site.py",
        ".research/notes.md",
        ".git/config.txt",
        ".jj/repo/op.txt",
        "dist/pkg.py",
        ".cache/entry.py",
        "bench/rust_seaorm/target/release/generated.rs",
        "crates/pgdorm-compiler/target/debug/build.rs",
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
        "Rust": {"SQL & DDL compiler": 1, "SQL branch coverage": 3},
        "Python": {"Typed query builder": 2},
        "Tests": {
            "Migration tests": 1,
            "SQL branch coverage tests": 1,
            "Rust crate tests": 6,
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

    # Synthetic check: 40% Rust + 20% Python = 60% prod -> 40% tests, docs & tools.
    synthetic = (
        Category(
            name="Rust", color="#c2410c", slices=(Slice(label="r", sloc=400, color="#c2410c"),)
        ),
        Category(
            name="Python", color="#3b4bdb", slices=(Slice(label="p", sloc=200, color="#3b4bdb"),)
        ),
        Category(
            name="Tests", color="#0c8f78", slices=(Slice(label="t", sloc=400, color="#0c8f78"),)
        ),
    )
    synth_svg = loc_chart.render_svg(synthetic)
    assert "40% tests, docs &amp; tools" in synth_svg
