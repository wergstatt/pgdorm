"""Unit tests for `tools/impact.py`, `tools/impact_ffi.py`, and `codegraph.json`."""

import json
import sqlite3
from pathlib import Path

from impact import REPO_ROOT, compute_impact
from impact_ffi import parse_pyi_symbols, parse_pyo3_exports
from repo_hygiene import is_allowed_path


def _make_minimal_db(tmp_path: Path) -> Path:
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


def _seed_renamed_workspace(tmp_path: Path, *, include_pyi_nodes: bool) -> Path:
    (tmp_path / "crates/pgdorm-py/src").mkdir(parents=True)
    (tmp_path / "python/pgdorm").mkdir(parents=True)
    (tmp_path / "crates/pgdorm-py/src/pool.rs").write_text(
        '#[pyclass(name = "RustPool", frozen)]\n'
        "pub struct PyPool {}\n\n"
        "#[pymethods]\n"
        "impl PyPool {\n"
        '    #[pyo3(name = "connect_pool")]\n'
        "    fn rust_connect() {}\n"
        "    fn stats() {}\n"
        "}\n\n"
        "#[pyfunction]\n"
        '#[pyo3(name = "py_helper")]\n'
        "pub fn rs_helper() {}\n",
        encoding="utf-8",
    )
    (tmp_path / "crates/pgdorm-py/src/errors.rs").write_text(
        "pyo3::create_exception!(_pgdorm, PostgresError, PyRuntimeError);\n"
        "pub fn register_exceptions() {}\n",
        encoding="utf-8",
    )
    (tmp_path / "python/pgdorm/_pgdorm.pyi").write_text(
        "class RustPool:\n"
        "    def connect_pool(self) -> None: ...\n"
        "    def stats(self) -> None: ...\n"
        "def py_helper() -> None: ...\n"
        "class PostgresError(RuntimeError): ...\n",
        encoding="utf-8",
    )

    db_dir = tmp_path / ".codegraph"
    db_dir.mkdir()
    db_path = db_dir / "codegraph.db"
    con = sqlite3.connect(db_path)
    con.executescript(
        """
        CREATE TABLE nodes (
            id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            name TEXT NOT NULL,
            qualified_name TEXT NOT NULL,
            file_path TEXT NOT NULL
        );
        CREATE TABLE edges (
            source TEXT NOT NULL,
            target TEXT NOT NULL,
            kind TEXT NOT NULL
        );
        CREATE TABLE files (path TEXT PRIMARY KEY);
        CREATE TABLE unresolved_refs (
            from_node_id TEXT NOT NULL,
            reference_name TEXT NOT NULL,
            reference_kind TEXT NOT NULL,
            file_path TEXT NOT NULL
        );
        """
    )
    nodes = [
        ("r_wire", "method", "open_wire", "PgPool::open_wire", "crates/pgdorm-wire/src/pool.rs"),
        ("r_py_cls", "struct", "PyPool", "PyPool", "crates/pgdorm-py/src/pool.rs"),
        (
            "r_py_conn",
            "method",
            "rust_connect",
            "PyPool::rust_connect",
            "crates/pgdorm-py/src/pool.rs",
        ),
        ("r_py_fn", "function", "rs_helper", "rs_helper", "crates/pgdorm-py/src/pool.rs"),
        (
            "r_py_err",
            "function",
            "register_exceptions",
            "register_exceptions",
            "crates/pgdorm-py/src/errors.rs",
        ),
        ("r_ir_fn", "function", "check_ident", "check_ident", "crates/pgdorm-ir/src/ident.rs"),
        ("p_pool", "function", "open_pool", "open_pool", "python/pgdorm/runtime/_pool.py"),
        ("p_err", "function", "handle_err", "handle_err", "python/pgdorm/runtime/_errors.py"),
        ("p_test_pool", "function", "test_pool", "test_pool", "tests/unit/runtime/test_pool.py"),
        ("p_test_err", "function", "test_err", "test_err", "tests/unit/runtime/test_errors.py"),
    ]
    if include_pyi_nodes:
        nodes.extend(
            [
                ("pyi_cls", "class", "RustPool", "RustPool", "python/pgdorm/_pgdorm.pyi"),
                (
                    "pyi_conn",
                    "method",
                    "connect_pool",
                    "RustPool::connect_pool",
                    "python/pgdorm/_pgdorm.pyi",
                ),
                ("pyi_fn", "function", "py_helper", "py_helper", "python/pgdorm/_pgdorm.pyi"),
                ("pyi_err", "class", "PostgresError", "PostgresError", "python/pgdorm/_pgdorm.pyi"),
            ]
        )
    con.executemany(
        "INSERT INTO nodes (id, kind, name, qualified_name, file_path) VALUES (?, ?, ?, ?, ?)",
        nodes,
    )
    edges = [
        ("r_py_conn", "r_wire", "calls"),
        ("r_py_fn", "r_ir_fn", "calls"),
        ("p_test_pool", "p_pool", "calls"),
        ("p_test_err", "p_err", "calls"),
    ]
    if include_pyi_nodes:
        edges.append(("p_pool", "pyi_conn", "calls"))
    con.executemany("INSERT INTO edges (source, target, kind) VALUES (?, ?, ?)", edges)
    con.executemany(
        "INSERT INTO unresolved_refs (from_node_id, reference_name, reference_kind, file_path) "
        "VALUES (?, ?, ?, ?)",
        [
            ("p_pool", "RustPool.connect_pool", "calls", "python/pgdorm/runtime/_pool.py"),
            ("p_pool", "py_helper", "calls", "python/pgdorm/runtime/_pool.py"),
            ("p_err", "pg.PostgresError", "function_ref", "python/pgdorm/runtime/_errors.py"),
        ],
    )
    con.executemany(
        "INSERT INTO files (path) VALUES (?)",
        [
            ("crates/pgdorm-wire/tests/pool_wire.rs",),
            ("crates/pgdorm-ir/tests/ident_rules.rs",),
        ],
    )
    con.commit()
    con.close()
    return db_path


def test_compute_impact_bridges_pyo3_ffi_without_barrel_fanout(tmp_path: Path) -> None:
    db_path = _make_minimal_db(tmp_path)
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
    db_path = _make_minimal_db(tmp_path)
    report = compute_impact(db_path, symbols=["build_returning"])

    assert report.py_unit_tests == ("tests/unit/query/test_query_compile.py",)
    assert report.py_integration_tests == ("tests/integration/crud/test_crud_verbs.py",)
    assert report.needs_maturin is False


def test_compute_impact_pyi_includes_typing_invariants(tmp_path: Path) -> None:
    db_path = _make_minimal_db(tmp_path)
    report = compute_impact(db_path, files=["python/pgdorm/_pgdorm.pyi"])

    assert "tests/architecture/test_typing_invariants.py" in report.py_unit_tests


def test_codegraph_json_schema_and_pyi_mapping() -> None:
    cfg_path = REPO_ROOT / "codegraph.json"
    assert cfg_path.is_file()
    assert is_allowed_path(Path("codegraph.json"))

    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert cfg.get("extensions", {}).get(".pyi") == "python"
    excludes = set(cfg.get("exclude", []))
    assert {"docs/**", "starter/**", ".gitlab-ci.yml", ".pre-commit-config.yaml", "mkdocs.yml"} <= (
        excludes
    )
    deprioritize = set(cfg.get("deprioritize", []))
    assert {"bench/**", "examples/**"} <= deprioritize


def test_parse_pyo3_exports_handles_renamed_classes_methods_fns_and_exceptions(
    tmp_path: Path,
) -> None:
    _seed_renamed_workspace(tmp_path, include_pyi_nodes=True)
    ffi = parse_pyo3_exports(tmp_path)
    pyi = parse_pyi_symbols(tmp_path)

    assert ffi.rs_to_py.get("PyPool") == "RustPool"
    assert ffi.py_to_rs.get("RustPool") == "PyPool"
    assert ffi.rs_to_py.get("PyPool::rust_connect") == "RustPool::connect_pool"
    assert ffi.py_to_rs.get("RustPool::connect_pool") == "PyPool::rust_connect"
    assert ffi.rs_to_py.get("rs_helper") == "py_helper"
    assert ffi.py_to_rs.get("py_helper") == "rs_helper"
    assert ffi.exception_file.get("PostgresError") == "crates/pgdorm-py/src/errors.rs"
    assert {"RustPool", "RustPool::connect_pool", "py_helper", "PostgresError"} <= pyi


def test_bidirectional_ffi_rust_to_python_renamed_pyclass_and_exceptions(tmp_path: Path) -> None:
    db_path = _seed_renamed_workspace(tmp_path, include_pyi_nodes=True)

    wire_report = compute_impact(db_path, files=["crates/pgdorm-wire/src/pool.rs"], root=tmp_path)
    assert wire_report.rust_crates == ("pgdorm-py", "pgdorm-wire")
    assert wire_report.py_unit_tests == ("tests/unit/runtime/test_pool.py",)
    assert any(
        h.symbol == "PyPool::rust_connect -> RustPool::connect_pool" for h in wire_report.ffi_hops
    )
    assert wire_report.needs_maturin is True

    err_report = compute_impact(db_path, files=["crates/pgdorm-py/src/errors.rs"], root=tmp_path)
    assert err_report.py_unit_tests == ("tests/unit/runtime/test_errors.py",)
    assert any(h.symbol == "PostgresError" for h in err_report.ffi_hops)


def test_bidirectional_ffi_python_to_rust_and_stale_db_pyi_fallback(tmp_path: Path) -> None:
    db_path = _seed_renamed_workspace(tmp_path, include_pyi_nodes=False)

    py_report = compute_impact(db_path, files=["python/pgdorm/runtime/_pool.py"], root=tmp_path)
    assert py_report.rust_crates == ("pgdorm-ir", "pgdorm-py", "pgdorm-wire")
    assert py_report.rust_test_targets == (
        ("pgdorm-ir", "ident_rules"),
        ("pgdorm-wire", "pool_wire"),
    )
    hop_syms = {h.symbol for h in py_report.ffi_hops}
    assert "RustPool::connect_pool -> PyPool::rust_connect" in hop_syms
    assert "py_helper -> rs_helper" in hop_syms

    pyi_report = compute_impact(db_path, files=["python/pgdorm/_pgdorm.pyi"], root=tmp_path)
    assert pyi_report.rust_crates == ("pgdorm-ir", "pgdorm-py", "pgdorm-wire")
    assert "tests/unit/runtime/test_pool.py" in pyi_report.py_unit_tests
    assert "tests/unit/runtime/test_errors.py" in pyi_report.py_unit_tests
    assert "tests/architecture/test_typing_invariants.py" in pyi_report.py_unit_tests
