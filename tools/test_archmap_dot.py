"""Unit tests for archmap Graphviz DOT builders and theme CSS."""

from archmap.dot import packages_dot, rust_modules_dot
from archmap.pygraph import GROUPS, Edge, PyGraph
from archmap.rustgraph import RustModules
from archmap.svg import CSS, RENDERER_REV


def test_packages_dot_emits_nested_clusters_and_instability_badges() -> None:
    graph = PyGraph(
        modules=(
            "pgdorm",
            "pgdorm.enums",
            "pgdorm.typing",
            "pgdorm.testing",
            "pgdorm.model",
            "pgdorm.model._expr",
            "pgdorm.query",
            "pgdorm.runtime",
            "pgdorm.migrate",
            "pgdorm.codegraph",
        ),
        edges=(
            Edge(src="pgdorm.testing", dst="pgdorm", lazy=False),
            Edge(src="pgdorm.model", dst="pgdorm.model._expr", lazy=False),
            Edge(src="pgdorm.model._expr", dst="pgdorm.enums", lazy=False),
            Edge(src="pgdorm.model._expr", dst="pgdorm._pgdorm", lazy=False),
        ),
    )
    dot = packages_dot(graph)
    assert "newrank=true" in dot
    assert "compound=true" in dot
    assert "concentrate=true" in dot
    for cluster in (
        "cluster_codegraph",
        "cluster_testing",
        "cluster_facades",
        "cluster_migrate",
        "cluster_runtime",
        "cluster_query",
        "cluster_model",
        "cluster_foundation",
    ):
        assert f"subgraph {cluster} " in dot
    assert "I=1.00" in dot  # testing: Ce=1, Ca=0
    assert "I=0.00" in dot  # enums & _pgdorm: Ce=0, Ca=1
    assert "I=0.67" in dot  # model._expr: Ce=2, Ca=1
    assert "mod · I=" in dot
    for group in GROUPS:
        assert f'"{group}"' in dot


def test_rust_modules_dot_clusters_namespaces_and_breaks_root_cycles() -> None:
    mods = RustModules(
        crate="pgdorm-compiler",
        modules=(
            "pgdorm_compiler",
            "pgdorm_compiler::ast",
            "pgdorm_compiler::ast::select",
            "pgdorm_compiler::coverage",
            "pgdorm_compiler::coverage::probe_dml::insert",
            "pgdorm_compiler::refs",
        ),
        edges=(
            ("pgdorm_compiler::ast", "pgdorm_compiler"),
            ("pgdorm_compiler::coverage::probe_dml::insert", "pgdorm_compiler"),
            ("pgdorm_compiler::ast::select", "pgdorm_compiler::coverage"),
            ("pgdorm_compiler::coverage::probe_dml::insert", "pgdorm_compiler::refs"),
        ),
    )
    dot = rust_modules_dot(mods)
    assert 'subgraph "cluster_ast"' in dot
    assert 'subgraph "cluster_coverage"' in dot
    assert 'subgraph "cluster_refs"' not in dot
    assert 'label="probe_dml::insert"' in dot
    assert 'label="mod.rs"' in dot
    assert 'label="refs"' in dot
    assert '-> "pgdorm_compiler"' not in dot
    assert '"pgdorm_compiler::ast::select" -> "pgdorm_compiler::coverage"' in dot
    assert '"pgdorm_compiler::coverage::probe_dml::insert" -> "pgdorm_compiler::refs"' in dot


def test_svg_css_has_theme_tints() -> None:
    assert RENDERER_REV == "2"
    assert "@media (prefers-color-scheme: dark)" in CSS
    for cls in (".c-codegraph", ".c-testing", ".c-migrate", ".c-foundation", ".c-ffi", ".c-pg"):
        assert cls in CSS
