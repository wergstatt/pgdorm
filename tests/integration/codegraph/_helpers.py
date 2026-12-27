"""Shared synthetic extraction records for live CodeGraph integration tests."""

from dataclasses import dataclass
from pathlib import Path

import pgdorm.codegraph as cg


@dataclass(frozen=True, kw_only=True, slots=True)
class _FileRec:
    file_path: str
    language_id: int = int(cg.LanguageType.PYTHON)
    content_hash: str
    size_bytes: int = 12
    mtime_ns: int = 100
    source_text: str = "def f(): pass\n"


@dataclass(frozen=True, kw_only=True, slots=True)
class _SymbolRec:
    file_path: str
    symbol_key: str
    kind_id: int = int(cg.NodeKindType.FUNCTION)
    language_id: int = int(cg.LanguageType.PYTHON)
    name: str
    qualified_name: str
    signature: str = "() -> None"
    start_line: int = 1
    end_line: int = 5
    is_exported: bool = True
    metadata: tuple[tuple[str, str | int | bool], ...] = ()
    cognitive_complexity: int | None = None
    param_count: int | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class _EdgeRec:
    file_path: str
    source_key: str
    target_key: str
    kind_id: int = int(cg.EdgeKindType.CALLS)
    provenance_id: int = int(cg.ProvenanceType.AST)
    line: int = 2
    confidence: int = 100
    detail: str = ""


@dataclass(frozen=True, kw_only=True, slots=True)
class _Extraction:
    files: tuple[_FileRec, ...]
    symbols: tuple[_SymbolRec, ...]
    edges: tuple[_EdgeRec, ...]


def write_fixture_repo(root: Path) -> None:
    """Populate a compact multi-layer pure-Python + ORM + Doc fixture repository."""
    (root / "pyproject.toml").write_text(
        '[tool.hatch.build.targets.wheel]\npackages = ["python/pgdorm", "python/app"]\n',
        encoding="utf-8",
    )

    py_pkg = root / "python" / "pgdorm"
    py_pkg.mkdir(parents=True)
    (py_pkg / "__init__.py").write_text(
        "from .models import Table, select\nfrom .runtime import Pool\n",
        encoding="utf-8",
    )
    (py_pkg / "models.py").write_text(
        "class Table:\n    pass\n\ndef select(t):\n    return t\n",
        encoding="utf-8",
    )
    (py_pkg / "runtime.py").write_text(
        "class Pool:\n"
        "    def execute(self) -> int:\n"
        "        return self._send_wire()\n\n"
        "    def _send_wire(self) -> int:\n"
        "        return 1\n",
        encoding="utf-8",
    )

    app_dir = root / "python" / "app"
    app_dir.mkdir(parents=True)
    (app_dir / "schema.py").write_text(
        "import pgdorm as pgd\n\n"
        "class Widget(pgd.Table):\n"
        "    widget_id: pgd.Col[int] = pgd.pk()\n"
        "    label_text: pgd.Col[str] = pgd.col()\n",
        encoding="utf-8",
    )
    (app_dir / "service.py").write_text(
        "import pgdorm as pgd\n"
        "from app.schema import Widget\n"
        "from pgdorm import Pool\n\n"
        "def run_query(pool: Pool):\n"
        "    pgd.select(Widget).columns(Widget.label_text)\n"
        "    return pool.execute()\n\n"
        "def ping_a():\n"
        "    return ping_b()\n\n"
        "def ping_b():\n"
        "    return ping_a()\n",
        encoding="utf-8",
    )

    unit_dir = root / "tests" / "unit"
    unit_dir.mkdir(parents=True)
    (unit_dir / "test_service.py").write_text(
        "from app.service import run_query\n"
        "from pgdorm import Pool\n\n"
        "def test_run():\n"
        "    # --- doc:test_run ---\n"
        "    assert run_query(Pool())\n",
        encoding="utf-8",
    )
    int_dir = root / "tests" / "integration"
    int_dir.mkdir(parents=True)
    (int_dir / "test_live.py").write_text(
        "from app.service import run_query\n"
        "from pgdorm import Pool\n\n"
        "def test_live():\n"
        "    assert run_query(Pool())\n",
        encoding="utf-8",
    )
    ex_dir = root / "examples"
    ex_dir.mkdir(parents=True)
    (ex_dir / "widget_demo.py").write_text(
        "from app.service import run_query\n"
        "from pgdorm import Pool\n\n"
        "def main():\n"
        "    return run_query(Pool())\n",
        encoding="utf-8",
    )

    docs_dir = root / "docs"
    docs_dir.mkdir(parents=True)
    (docs_dir / "guide.md").write_text(
        "# Pool Guide\n\n"
        "<!-- dorm:test-code tests/unit/test_service.py#test_run -->\n\n"
        "Uses `pgd.Pool` and `Widget`.\n",
        encoding="utf-8",
    )
