"""Unit tests for `tools/impact.py` backed by `pgdorm.codegraph`."""

from pathlib import Path

from impact import _default_live_dsn, _parse_diff_specs, compute_impact


def _seed_mini_workspace(tmp_path: Path) -> Path:
    (tmp_path / "crates" / "pgdorm-compiler" / "src").mkdir(parents=True)
    (tmp_path / "crates" / "pgdorm-compiler" / "tests").mkdir(parents=True)
    (tmp_path / "crates" / "pgdorm-py" / "src").mkdir(parents=True)
    (tmp_path / "python" / "pgdorm" / "query").mkdir(parents=True)
    (tmp_path / "tests" / "unit" / "query").mkdir(parents=True)
    (tmp_path / "tests" / "unit" / "model").mkdir(parents=True)
    (tmp_path / "tests" / "integration" / "crud").mkdir(parents=True)

    (tmp_path / "pyproject.toml").write_text(
        '[tool.maturin]\npython-source = "python"\n',
        encoding="utf-8",
    )
    (tmp_path / "crates" / "pgdorm-compiler" / "Cargo.toml").write_text(
        '[package]\nname = "pgdorm-compiler"\nversion = "0.1.0"\n',
        encoding="utf-8",
    )
    (tmp_path / "crates" / "pgdorm-py" / "Cargo.toml").write_text(
        '[package]\nname = "pgdorm-py"\nversion = "0.1.0"\n\n'
        '[dependencies]\npgdorm-compiler = { path = "../pgdorm-compiler" }\n',
        encoding="utf-8",
    )
    (tmp_path / "crates" / "pgdorm-compiler" / "src" / "dml.rs").write_text(
        'pub fn emit_returning() -> &\'static str { "RETURNING" }\n',
        encoding="utf-8",
    )
    (tmp_path / "crates" / "pgdorm-compiler" / "tests" / "ddl_golden.rs").write_text(
        "#[test]\nfn golden_smoke() {}\n",
        encoding="utf-8",
    )
    (tmp_path / "crates" / "pgdorm-py" / "src" / "specs.rs").write_text(
        "use pgdorm_compiler::dml::emit_returning;\n"
        "#[pyfunction]\n"
        '#[pyo3(name = "compile_dml")]\n'
        "pub fn rs_compile_dml() -> &'static str {\n"
        "    emit_returning()\n"
        "}\n",
        encoding="utf-8",
    )
    (tmp_path / "python" / "pgdorm" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "python" / "pgdorm" / "query" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "python" / "pgdorm" / "_pgdorm.pyi").write_text(
        "def compile_dml() -> str: ...\n",
        encoding="utf-8",
    )
    (tmp_path / "python" / "pgdorm" / "query" / "_select_cols.py").write_text(
        "from pgdorm._pgdorm import compile_dml\n\n"
        "def build_returning() -> str:\n"
        "    return compile_dml()\n",
        encoding="utf-8",
    )
    (tmp_path / "tests" / "unit" / "query" / "test_query_compile.py").write_text(
        "from pgdorm.query._select_cols import build_returning\n\n"
        "def test_returning() -> None:\n"
        "    assert build_returning()\n",
        encoding="utf-8",
    )
    (tmp_path / "tests" / "unit" / "model" / "test_enums.py").write_text(
        "def test_unrelated() -> None:\n    assert True\n",
        encoding="utf-8",
    )
    (tmp_path / "tests" / "integration" / "crud" / "test_crud_verbs.py").write_text(
        "from pgdorm.query._select_cols import build_returning\n\n"
        "def test_live() -> None:\n"
        "    assert build_returning()\n",
        encoding="utf-8",
    )
    return tmp_path


def test_compute_impact_bridges_rust_pyo3_and_python_without_noise(tmp_path: Path) -> None:
    ws = _seed_mini_workspace(tmp_path)
    report = compute_impact(ws, files=["crates/pgdorm-compiler/src/dml.rs"], dsn="")

    assert report.rust_crates == ("pgdorm-compiler", "pgdorm-py")
    assert ("pgdorm-compiler", "ddl_golden") in report.rust_test_targets
    assert any(h.symbol == "compile_dml" for h in report.ffi_hops)
    assert report.py_unit_tests == ("tests/unit/query/test_query_compile.py",)
    assert report.py_integration_tests == ("tests/integration/crud/test_crud_verbs.py",)
    assert "tests/unit/model/test_enums.py" not in report.py_unit_tests
    assert report.needs_maturin is True


def test_compute_impact_by_symbol_and_pyi_invariants(tmp_path: Path) -> None:
    ws = _seed_mini_workspace(tmp_path)
    by_sym = compute_impact(ws, symbols=["build_returning"], dsn="")
    assert by_sym.py_unit_tests == ("tests/unit/query/test_query_compile.py",)
    assert by_sym.py_integration_tests == ("tests/integration/crud/test_crud_verbs.py",)
    assert by_sym.needs_maturin is False

    pyi_rep = compute_impact(ws, files=["python/pgdorm/_pgdorm.pyi"], dsn="")
    assert "tests/architecture/test_typing_invariants.py" in pyi_rep.py_unit_tests


def test_impact_diff_spans_and_default_dsn(tmp_path: Path, monkeypatch: object) -> None:
    ws = _seed_mini_workspace(tmp_path)
    # Line-span spec targets only overlapping symbol in _select_cols.py.
    span_rep = compute_impact(ws, files=["python/pgdorm/query/_select_cols.py:3-4"], dsn="")
    assert span_rep.changed_files == ("python/pgdorm/query/_select_cols.py",)
    assert "build_returning" in span_rep.seed_symbols
    assert "tests/unit/query/test_query_compile.py" in span_rep.py_unit_tests

    diff_text = (
        "--- a/python/a.py\n"
        "+++ b/python/a.py\n"
        "@@ -10,0 +11,2 @@\n"
        "@@ -20,1 +22,0 @@\n"
        "--- a/python/gone.py\n"
        "+++ /dev/null\n"
    )
    assert _parse_diff_specs(diff_text) == ["python/a.py:11-12,~22", "python/gone.py"]

    mp: object = monkeypatch
    assert hasattr(mp, "setenv")
    assert _default_live_dsn("") == ""
    assert _default_live_dsn("postgresql://x@h/db") == "postgresql://x@h/db"
