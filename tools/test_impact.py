"""Unit tests for offline AST `tools/impact.py`."""

from pathlib import Path

from impact import _parse_diff_specs, compute_impact


def _seed_mini_workspace(tmp_path: Path) -> Path:
    (tmp_path / "python" / "pgdorm" / "query").mkdir(parents=True)
    (tmp_path / "python" / "pgdorm" / "model").mkdir(parents=True)
    (tmp_path / "tests" / "unit" / "query").mkdir(parents=True)
    (tmp_path / "tests" / "unit" / "model").mkdir(parents=True)
    (tmp_path / "tests" / "integration" / "crud").mkdir(parents=True)
    (tmp_path / "examples").mkdir(parents=True)
    (tmp_path / "docs" / "guide").mkdir(parents=True)

    (tmp_path / "pyproject.toml").write_text(
        '[tool.hatch.build.targets.wheel]\npackages = ["python/pgdorm"]\n',
        encoding="utf-8",
    )
    (tmp_path / "python" / "pgdorm" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "python" / "pgdorm" / "model" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "python" / "pgdorm" / "query" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "python" / "pgdorm" / "model" / "_tables.py").write_text(
        "class Table:\n    pass\n\n"
        "class Guest(Table, schema='dorm'):\n"
        "    guest_id: Col[int] = pk()\n"
        "    email: Col[str] = col()\n",
        encoding="utf-8",
    )
    (tmp_path / "python" / "pgdorm" / "query" / "_select_cols.py").write_text(
        "def emit_returning() -> str:\n"
        "    return 'RETURNING'\n\n"
        "def build_returning() -> str:\n"
        "    return emit_returning()\n",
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
    (tmp_path / "examples" / "returning_demo.py").write_text(
        "from pgdorm.query._select_cols import build_returning\n\n"
        "def run() -> str:\n"
        "    return build_returning()\n",
        encoding="utf-8",
    )
    (tmp_path / "docs" / "guide" / "queries.md").write_text(
        "# Queries\n\nUses `build_returning`.\n",
        encoding="utf-8",
    )
    return tmp_path


def test_compute_impact_traces_python_unit_integration_and_docs(tmp_path: Path) -> None:
    ws = _seed_mini_workspace(tmp_path)
    report = compute_impact(ws, files=["python/pgdorm/query/_select_cols.py"])

    assert report.source == "offline"
    assert report.py_unit_tests == ("tests/unit/query/test_query_compile.py",)
    assert report.py_integration_tests == ("tests/integration/crud/test_crud_verbs.py",)
    assert "tests/docs/test_examples.py -k returning_demo" in report.py_docs_tests
    assert "tests/unit/model/test_enums.py" not in report.py_unit_tests
    assert "tests/unit/query/test_query_compile.py::test_returning" in report.test_node_ids

    rep_del = compute_impact(
        ws,
        files=[
            "python/pgdorm/query/_select_cols.py",
            "tests/unit/query/test_deleted.py",
            "python/pgdorm/query/_deleted.py",
        ],
    )
    assert "tests/unit/query/test_deleted.py" in rep_del.changed_files
    assert "tests/unit/query/test_deleted.py" not in rep_del.py_unit_tests
    assert "python/pgdorm/query/_deleted.py" not in rep_del.py_changed_code


def test_compute_impact_by_symbol_and_docs_mapping(tmp_path: Path) -> None:
    ws = _seed_mini_workspace(tmp_path)
    by_sym = compute_impact(ws, symbols=["build_returning"])
    assert by_sym.py_unit_tests == ("tests/unit/query/test_query_compile.py",)
    assert by_sym.py_integration_tests == ("tests/integration/crud/test_crud_verbs.py",)

    doc_rep = compute_impact(ws, files=["docs/guide/queries.md"])
    assert doc_rep.py_docs_tests == ("tests/docs/test_docsgen.py",)


def test_impact_diff_spans(tmp_path: Path) -> None:
    ws = _seed_mini_workspace(tmp_path)
    span_rep = compute_impact(ws, files=["python/pgdorm/query/_select_cols.py:4-5"])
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


def test_compute_impact_follows_relative_imports(tmp_path: Path) -> None:
    ws = _seed_mini_workspace(tmp_path)
    (ws / "python" / "pgdorm" / "query" / "_rel_caller.py").write_text(
        "from ._select_cols import emit_returning\n\n"
        "def call_rel() -> str:\n"
        "    return emit_returning()\n",
        encoding="utf-8",
    )
    (ws / "tests" / "unit" / "query" / "test_rel_caller.py").write_text(
        "from pgdorm.query._rel_caller import call_rel\n\n"
        "def test_rel() -> None:\n"
        "    assert call_rel()\n",
        encoding="utf-8",
    )
    report = compute_impact(ws, files=["python/pgdorm/query/_select_cols.py:1-2"])
    assert "tests/unit/query/test_rel_caller.py" in report.py_unit_tests
