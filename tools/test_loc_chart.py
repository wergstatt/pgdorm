import re

from archmap import loc_chart
from archmap.loc_chart import Category, Slice

_VIEWBOX_RE = re.compile(r'viewBox="0 0 860 (\d+)"')
_LEGEND_TEXT_Y_RE = re.compile(r'<text x="(?:453|467|830)" y="([0-9.]+)"')


def test_collect_categories_splits_rust_and_python_with_sql_coverage() -> None:
    categories = loc_chart.collect_categories()
    by_name = {cat.name: cat for cat in categories}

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

    for cat in categories:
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


def test_render_svg_height_fits_all_legend_rows_and_tracks_non_prod_pct() -> None:
    categories = loc_chart.collect_categories()
    svg = loc_chart.render_svg(categories)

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
