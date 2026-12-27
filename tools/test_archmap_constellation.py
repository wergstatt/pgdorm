"""Unit tests for the pure-Python 16:9 3-band architectural constellation renderer."""

from pathlib import Path

from archmap.constellation import CONSTELLATION_CSS, render_constellation_svg
from archmap.constellation_data import COMPONENTS, extract_constellation
from archmap.maps import DIAGRAMS
from archmap.svg import stamp_text
from repo_hygiene import check_svg_content


def _seed_mini_repo(root: Path) -> None:
    (root / "pyproject.toml").write_text(
        '[project]\nname = "pgdorm"\n\n[tool.pyright]\nextraPaths = ["python"]\n',
        encoding="utf-8",
    )
    py_root = root / "python" / "pgdorm"
    (py_root / "model" / "_schema").mkdir(parents=True)
    (py_root / "query" / "_compile").mkdir(parents=True)
    (py_root / "runtime" / "_exec").mkdir(parents=True)
    (py_root / "migrate" / "_plan").mkdir(parents=True)
    (py_root / "codegraph" / "_extract").mkdir(parents=True)
    (py_root / "testing").mkdir(parents=True)

    (py_root / "_compat.py").write_text(
        "def freeze(x: dict[str, int]) -> dict[str, int]:\n    return x\n", encoding="utf-8"
    )
    (py_root / "_compat.pyi").write_text(
        "def freeze(x: dict[str, int]) -> dict[str, int]: ...\n", encoding="utf-8"
    )
    (py_root / "enums.py").write_text("class Mode:\n    FAST = 1\n", encoding="utf-8")
    (py_root / "model" / "_schema" / "_table.py").write_text(
        "from pgdorm._compat import freeze\n"
        "from pgdorm.enums import Mode\n"
        "def make_table() -> int:\n    freeze({})\n    return Mode.FAST\n",
        encoding="utf-8",
    )
    (py_root / "query" / "_compile" / "_sql.py").write_text(
        "from pgdorm.model._schema._table import make_table\n"
        "def compile_sql() -> int:\n    return make_table()\n",
        encoding="utf-8",
    )
    (py_root / "runtime" / "_exec" / "_runner.py").write_text(
        "from pgdorm.query._compile._sql import compile_sql\n"
        "def run_query() -> int:\n    return compile_sql()\n",
        encoding="utf-8",
    )
    (py_root / "migrate" / "_plan" / "_ddl.py").write_text(
        "from pgdorm.query._compile._sql import compile_sql\n"
        "def plan_ddl() -> int:\n    return compile_sql()\n",
        encoding="utf-8",
    )
    (py_root / "__init__.py").write_text(
        "from pgdorm.runtime._exec._runner import run_query\n",
        encoding="utf-8",
    )
    (py_root / "typing.py").write_text("type Handle = int\n", encoding="utf-8")
    (py_root / "testing" / "__init__.py").write_text(
        "from pgdorm import run_query\n", encoding="utf-8"
    )
    (py_root / "codegraph" / "_extract" / "_py.py").write_text(
        "def extract() -> int:\n    return 1\n", encoding="utf-8"
    )
    # Non-production test files MUST be excluded from the constellation.
    tests_dir = root / "tests" / "unit"
    tests_dir.mkdir(parents=True)
    (tests_dir / "test_demo.py").write_text(
        "def test_ok() -> None:\n    assert True\n", encoding="utf-8"
    )


def test_constellation_classifies_three_pure_python_bands(tmp_path: Path) -> None:
    _seed_mini_repo(tmp_path)
    data = extract_constellation(tmp_path)
    by_path = {f.path: f for f in data.files}

    assert "tests/unit/test_demo.py" not in by_path
    assert "python/pgdorm/_compat.pyi" not in by_path

    # Band 1: Foundation & Schema IR
    assert by_path["python/pgdorm/_compat.py"].band == "band1"
    assert by_path["python/pgdorm/enums.py"].band == "band1"
    assert by_path["python/pgdorm/model/_schema/_table.py"].band == "band1"

    # Band 2: Typed SQL Compiler & 1-RTT Binary Wire Engine
    assert by_path["python/pgdorm/query/_compile/_sql.py"].band == "band2"
    assert by_path["python/pgdorm/runtime/_exec/_runner.py"].band == "band2"

    # Band 3: Migrations, Facade, Testing & CodeGraph
    assert by_path["python/pgdorm/migrate/_plan/_ddl.py"].band == "band3"
    assert by_path["python/pgdorm/__init__.py"].band == "band3"
    assert by_path["python/pgdorm/testing/__init__.py"].band == "band3"
    assert by_path["python/pgdorm/codegraph/_extract/_py.py"].band == "band3"

    assert set(COMPONENTS) == {
        "py:_compat",
        "py:enums",
        "py:model",
        "py:query",
        "py:runtime",
        "py:migrate",
        "py:pgdorm",
        "py:testing",
        "py:codegraph",
    }
    assert any(
        e.src == "python/pgdorm/runtime/_exec/_runner.py"
        and e.tgt == "python/pgdorm/query/_compile/_sql.py"
        for e in data.edges
    )


def test_constellation_svg_is_deterministic_valid_and_theme_scoped(tmp_path: Path) -> None:
    _seed_mini_repo(tmp_path)
    first = render_constellation_svg(tmp_path)
    second = render_constellation_svg(tmp_path)
    assert first == second
    assert stamp_text(first) is not None
    assert 'viewBox="0 0 1440 810"' in first
    assert "BAND 1 · FOUNDATION &amp; SCHEMA IR" in first
    assert "BAND 2 · TYPED SQL COMPILER &amp; 1-RTT BINARY WIRE ENGINE" in first
    assert "BAND 3 · MIGRATIONS, FACADE, TESTING &amp; CODEGRAPH" in first
    assert "@media (prefers-color-scheme: dark)" in first
    assert '[data-md-color-scheme="slate"]' in first
    assert ":root{" not in CONSTELLATION_CSS
    assert ".dorm-constellation" in CONSTELLATION_CSS
    assert (
        check_svg_content(
            Path("docs/assets/art/diagrams/arch-constellation.svg"), first.encode("utf-8")
        )
        == []
    )


def test_constellation_registered_in_archmap_diagrams() -> None:
    entry = next(d for d in DIAGRAMS if d.stem == "arch-constellation")
    assert entry.source == "python"
    assert entry.kind == "svg"
    assert all(d.source == "python" for d in DIAGRAMS)
