"""Unit tests for `tools/impact.py`."""

import sqlite3
from pathlib import Path

from impact import compute_impact


def _make_db(tmp_path: Path) -> Path:
    db_path = tmp_path / "codegraph.db"
    con = sqlite3.connect(db_path)
    con.executescript(
        """
        CREATE TABLE nodes (
            id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            name TEXT NOT NULL,
            file_path TEXT NOT NULL
        );
        CREATE TABLE edges (
            source TEXT NOT NULL,
            target TEXT NOT NULL,
            kind TEXT NOT NULL
        );
        CREATE TABLE files (
            path TEXT PRIMARY KEY
        );
        """
    )
    con.executemany(
        "INSERT INTO nodes (id, kind, name, file_path) VALUES (?, ?, ?, ?)",
        [
            ("n_rust_emit", "function", "emit_returning", "crates/pgdorm-compiler/src/emit/dml.rs"),
            ("n_pyo3_fn", "function", "compile_dml", "crates/pgdorm-py/src/query/specs.rs"),
            ("n_pyi_fn", "function", "compile_dml", "python/pgdorm/_pgdorm.pyi"),
            ("n_py_mod", "function", "build_returning", "python/pgdorm/query/_select_cols.py"),
            ("n_barrel", "file", "__init__.py", "python/pgdorm/__init__.py"),
            ("n_unit_test", "function", "test_returning", "tests/unit/query/test_query_compile.py"),
            ("n_noise_test", "function", "test_unrelated", "tests/unit/model/test_enums.py"),
            ("n_integ_test", "function", "test_live", "tests/integration/crud/test_crud_verbs.py"),
        ],
    )
    con.executemany(
        "INSERT INTO edges (source, target, kind) VALUES (?, ?, ?)",
        [
            ("n_pyo3_fn", "n_rust_emit", "calls"),
            ("n_py_mod", "n_pyi_fn", "calls"),
            ("n_unit_test", "n_py_mod", "calls"),
            ("n_integ_test", "n_py_mod", "calls"),
            # Barrel import edge that MUST NOT fan out to unrelated tests:
            ("n_barrel", "n_py_mod", "imports"),
            ("n_noise_test", "n_barrel", "imports"),
        ],
    )
    con.executemany(
        "INSERT INTO files (path) VALUES (?)",
        [
            ("crates/pgdorm-compiler/tests/ddl_golden.rs",),
            ("crates/pgdorm-compiler/src/emit/dml.rs",),
        ],
    )
    con.commit()
    con.close()
    return db_path


def test_compute_impact_bridges_pyo3_ffi_without_barrel_fanout(tmp_path: Path) -> None:
    db_path = _make_db(tmp_path)
    report = compute_impact(db_path, files=["crates/pgdorm-compiler/src/emit/dml.rs"])

    assert report.rust_crates == ("pgdorm-compiler", "pgdorm-py")
    assert report.rust_test_targets == (("pgdorm-compiler", "ddl_golden"),)
    assert len(report.ffi_hops) == 1
    assert report.ffi_hops[0].symbol == "compile_dml"
    assert report.py_unit_tests == ("tests/unit/query/test_query_compile.py",)
    assert report.py_integration_tests == ("tests/integration/crud/test_crud_verbs.py",)
    assert "tests/unit/model/test_enums.py" not in report.py_unit_tests
    assert report.needs_maturin is True


def test_compute_impact_by_symbol_name(tmp_path: Path) -> None:
    db_path = _make_db(tmp_path)
    report = compute_impact(db_path, symbols=["build_returning"])

    assert report.py_unit_tests == ("tests/unit/query/test_query_compile.py",)
    assert report.py_integration_tests == ("tests/integration/crud/test_crud_verbs.py",)
    assert report.needs_maturin is False


def test_compute_impact_pyi_includes_typing_invariants(tmp_path: Path) -> None:
    db_path = _make_db(tmp_path)
    report = compute_impact(db_path, files=["python/pgdorm/_pgdorm.pyi"])

    assert "tests/architecture/test_typing_invariants.py" in report.py_unit_tests
