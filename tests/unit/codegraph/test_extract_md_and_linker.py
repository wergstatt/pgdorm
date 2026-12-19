"""Unit tests for Markdown doc extraction, doc anchors, and repository/FFI linking."""

import importlib
from pathlib import Path
from typing import Any

_ext: Any = importlib.import_module("pgdorm.codegraph._extract")
_md: Any = importlib.import_module("pgdorm.codegraph._extract._md_extract")
EdgeKind = _ext.EdgeKind
LanguageKind = _ext.LanguageKind
NodeKind = _ext.NodeKind
ProvenanceKind = _ext.ProvenanceKind
discover_source_files = _ext.discover_source_files
extract_markdown_file = _ext.extract_markdown_file
extract_repository = _ext.extract_repository
slugify_heading = _md.slugify_heading


def test_extract_markdown_sections_markers_and_refs() -> None:
    md = """# Guide Title

Intro mentions `pg.select` and `RustPool()` and `None` and `plain_text`.

<!-- dorm:code cookbook_demo#insert_rows -->
<!-- dorm:test-code tests/unit/test_demo.py#good_anchor title="Demo" -->
<!-- dorm:test-code tests/unit/test_file_only.py -->

## Section One

```python
# not a markdown heading
import pgdorm as pg
res = pg.update(Elephant)
```

```sql
SELECT 1;
```

## Section One

### Deep Dive

Inline `pgdorm.Table` ref.

```python
def broken(
```
"""
    assert slugify_heading("`pg.Pool` Setup!") == "pg-pool-setup"
    assert slugify_heading("!!!") == "section"

    res = extract_markdown_file("docs/guide.md", md)
    assert res.files[0].language_id == LanguageKind.MARKDOWN
    sections = [s for s in res.symbols if s.kind_id == NodeKind.DOC_SECTION]
    assert [s.qualified_name for s in sections] == [
        "docs/guide.md::#guide-title",
        "docs/guide.md::#section-one",
        "docs/guide.md::#section-one-2",
        "docs/guide.md::#deep-dive",
    ]
    # Heading end lines respect nesting levels.
    sec_by_q = {s.qualified_name: s for s in sections}
    assert sec_by_q["docs/guide.md::#guide-title"].end_line == len(md.splitlines())
    assert sec_by_q["docs/guide.md::#section-one"].end_line == 20
    assert sec_by_q["docs/guide.md::#deep-dive"].start_line == 23

    doc_targets = {e.target_key for e in res.edges if e.kind_id == EdgeKind.DOCUMENTS}
    assert all(
        e.provenance_id == ProvenanceKind.DOC_LINK
        for e in res.edges
        if e.kind_id == EdgeKind.DOCUMENTS
    )
    assert "doc_code:cookbook_demo#insert_rows" in doc_targets
    assert "doc_test:tests/unit/test_demo.py#good_anchor" in doc_targets
    assert "doc_test:tests/unit/test_file_only.py" in doc_targets
    assert "doc_ref:select" in doc_targets
    assert "doc_bare:RustPool" in doc_targets
    assert "doc_ref:update" in doc_targets
    assert "doc_bare:Elephant" in doc_targets
    assert "doc_ref:Table" in doc_targets
    assert "doc_ref:None" not in doc_targets
    assert "doc_ref:not-a-markdown-heading" not in doc_targets


def test_discover_and_extract_repository_full_stack(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.maturin]\npython-source = "python"\n', encoding="utf-8"
    )
    (tmp_path / ".gitignore").write_text(
        "# comment\n\n/\nignored_dir/\n*.gen.py\n!keep.gen.py\n/root_only.py\n",
        encoding="utf-8",
    )
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "skip.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "ignored_dir").mkdir()
    (tmp_path / "ignored_dir" / "nope.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "drop.gen.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "keep.gen.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "root_only.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "root_notes.md").write_text("# Ignore me\n", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("ignore\n", encoding="utf-8")

    # Python facade + re-export chain + pg.Table + pg.select(T) + .pyi stub.
    pkg = tmp_path / "python" / "pgdorm"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("from .models import Table, select\n", encoding="utf-8")
    (pkg / "models.py").write_text(
        "class Table:\n    pass\ndef select(t):\n    return t\n", encoding="utf-8"
    )
    (pkg / "_pgdorm.pyi").write_text(
        "class RustPool:\n    def execute(self) -> int: ...\n"
        "def parse_dsn(s: str) -> str: ...\n"
        "class PostgresError(Exception): ...\n",
        encoding="utf-8",
    )
    (tmp_path / "python" / "other.pyi").write_text("class Extra:\n    pass\n", encoding="utf-8")

    app_dir = tmp_path / "python" / "app"
    app_dir.mkdir(parents=True)
    (app_dir / "__init__.py").write_text(
        "from .domain import Elephant\nfrom .domain import Elephant as Elephant\n",
        encoding="utf-8",
    )
    (app_dir / "domain.py").write_text(
        "import pgdorm as pg\nclass Elephant(pg.Table):\n    pass\n", encoding="utf-8"
    )
    (app_dir / "queries.py").write_text(
        "import pgdorm as pg\nfrom app import Elephant\nfrom missing import ghost\n"
        "def list_elephants():\n    return pg.select(Elephant)\n",
        encoding="utf-8",
    )

    # Examples + tests with `# --- doc:<anchor> ---` markers.
    ex_dir = tmp_path / "examples"
    ex_dir.mkdir()
    (ex_dir / "demo_anchor.py").write_text("def run_demo():\n    return 1\n", encoding="utf-8")
    (ex_dir / "demo_marked.py").write_text(
        "# --- doc:top_anchor ---\ndef inner():\n    # --- doc:inner_anchor ---\n    return 2\n",
        encoding="utf-8",
    )
    (ex_dir / "demo_plain.py").write_text("X = 1\n", encoding="utf-8")
    (ex_dir / "README.md").write_text("# Examples\n", encoding="utf-8")

    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()
    (tests_dir / "test_sample.py").write_text(
        "def test_ok():\n    # --- doc:sample_anchor ---\n    assert True\n", encoding="utf-8"
    )
    (tests_dir / "README.md").write_text("# Tests\n", encoding="utf-8")

    # Docs linking examples, tests, pgdorm API, and unresolved symbol.
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    (docs_dir / "guide.md").write_text(
        "# Elephant Guide\n\n"
        "<!-- dorm:code demo_anchor#run_demo -->\n"
        "<!-- dorm:code demo_marked#inner_anchor -->\n"
        "<!-- dorm:code demo_plain#missing_sym -->\n"
        "<!-- dorm:code demo_plain -->\n"
        "<!-- dorm:code demo_pkg#fn_in_examples -->\n"
        "<!-- dorm:test-code tests/test_sample.py#sample_anchor -->\n"
        "<!-- dorm:test-code tests/test_sample.py -->\n"
        "Use `pg.select`, `pgdorm.models.Table`, `Elephant`, `RustPool`, `MissingSymbol`.\n",
        encoding="utf-8",
    )
    (ex_dir / "demo_pkg.py").write_text("def fn_in_examples():\n    pass\n", encoding="utf-8")
    (ex_dir / "__init__.py").write_text("", encoding="utf-8")

    # Rust PyO3 crate with renamed pyclass, renamed pymethod, pyfunction, and create_exception!.
    rs_dir = tmp_path / "crates" / "pgdorm-py" / "src"
    (rs_dir / "sub").mkdir(parents=True)
    (rs_dir / "lib.rs").write_text(
        "pub fn shared() {}\ncreate_exception!(pgdorm._pgdorm, PostgresError, PyException);\n",
        encoding="utf-8",
    )
    (rs_dir / "pool.rs").write_text(
        "use crate::shared;\nuse self::helper;\n"
        '#[pyclass(name = "RustPool")]\n'
        "pub struct PyPool {}\n"
        "#[pymethods]\n"
        "impl PyPool {\n"
        '    #[pyo3(name = "execute")]\n'
        "    pub fn exec_sql(&self) { shared(); }\n"
        "    pub fn unmapped(&self) {}\n"
        "}\n"
        "#[pyfunction]\n"
        "pub fn parse_dsn() {}\n"
        "fn helper() {}\n",
        encoding="utf-8",
    )
    (rs_dir / "sub" / "mod.rs").write_text("use super::shared;\n", encoding="utf-8")

    # Bare files covering standalone paths and 3-hop facade limit.
    (tmp_path / "standalone.rs").write_text("use external_crate::thing;\n", encoding="utf-8")
    (tmp_path / "root_script.py").write_text("x = 1\n", encoding="utf-8")
    for name, body in (
        ("h1", "from h2 import Target\n"),
        ("h2", "from h3 import Target\n"),
        ("h3", "from h4 import Target\n"),
        ("h4", "class Target:\n    pass\n"),
    ):
        d = tmp_path / name
        d.mkdir()
        (d / "__init__.py").write_text(body, encoding="utf-8")
    (tmp_path / "caller.py").write_text("from h1 import Target\n", encoding="utf-8")

    discovered = discover_source_files(tmp_path)
    rels = {p.relative_to(tmp_path).as_posix() for p in discovered}
    assert {"keep.gen.py", "docs/guide.md", "examples/README.md", "tests/README.md"} <= rels
    assert not (
        rels & {"drop.gen.py", "root_only.py", "ignored_dir/nope.py", "root_notes.md", "notes.txt"}
    )

    subset = discover_source_files(
        tmp_path,
        include_paths=[str(tmp_path / "docs" / "guide.md"), "python/app", "nope.py", "/etc/passwd"],
    )
    assert "docs/guide.md" in {p.relative_to(tmp_path).as_posix() for p in subset}

    res = extract_repository(tmp_path)
    assert any(s.kind_id == NodeKind.PG_TABLE and s.name == "Elephant" for s in res.symbols)
    assert any(
        e.kind_id == EdgeKind.QUERIES_TABLE and e.target_key == "py:app.domain.Elephant"
        for e in res.edges
    )

    ffi_pairs = {(e.source_key, e.target_key) for e in res.edges if e.kind_id == EdgeKind.FFI_BINDS}
    assert ("rs:pool::PyPool", "py:pgdorm._pgdorm.RustPool") in ffi_pairs
    assert ("rs:pool::PyPool::exec_sql", "py:pgdorm._pgdorm.RustPool.execute") in ffi_pairs
    assert ("rs:pool::parse_dsn", "py:pgdorm._pgdorm.parse_dsn") in ffi_pairs
    assert ("rs:PostgresError", "py:pgdorm._pgdorm.PostgresError") in ffi_pairs

    doc_targets = {e.target_key for e in res.edges if e.kind_id == EdgeKind.DOCUMENTS}
    assert "py:examples.demo_anchor.run_demo" in doc_targets
    assert "py:examples.demo_marked.inner" in doc_targets
    assert "file:examples/demo_plain.py" in doc_targets
    assert "py:examples.demo_pkg.fn_in_examples" in doc_targets
    assert "py:tests.test_sample.test_ok" in doc_targets
    assert "file:tests/test_sample.py" in doc_targets
    assert "py:pgdorm.models.select" in doc_targets
    assert "py:pgdorm.models.Table" in doc_targets
    assert "py:app.domain.Elephant" not in doc_targets
    assert "py:pgdorm._pgdorm.RustPool" in doc_targets
    assert not any(
        t.startswith(("doc_code:", "doc_test:", "doc_ref:", "doc_bare:")) for t in doc_targets
    )

    # Rust crate::, super::, self::, and external links.
    assert any(
        e.kind_id == EdgeKind.IMPORTS and e.target_key == "rs:shared"
        for e in res.edges
        if e.file_path.endswith("pool.rs")
    )
    assert any(
        e.kind_id == EdgeKind.IMPORTS and e.target_key == "rs:shared"
        for e in res.edges
        if e.file_path.endswith("sub/mod.rs")
    )
    assert any(
        e.kind_id == EdgeKind.IMPORTS and e.target_key == "rs:external_crate::thing"
        for e in res.edges
    )
    assert any(e.kind_id == EdgeKind.IMPORTS and e.target_key == "py:h4.Target" for e in res.edges)


def test_extract_repository_rust_module_link_and_bare_root(tmp_path: Path) -> None:
    (tmp_path / "crates" / "c" / "src" / "sub").mkdir(parents=True)
    (tmp_path / "crates" / "c" / "src" / "sub" / "mod.rs").write_text(
        "pub fn f() {}\n", encoding="utf-8"
    )
    (tmp_path / "crates" / "c" / "src" / "lib.rs").write_text(
        "use crate::sub;\nuse super::top;\n", encoding="utf-8"
    )
    # Cover root __init__.py (empty module_name), explicit non-source path, and examples root hit.
    (tmp_path / "__init__.py").write_text("V = 1\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        '[tool.pyright]\nextraPaths = ["examples"]\n', encoding="utf-8"
    )
    (tmp_path / "examples").mkdir()
    (tmp_path / "examples" / "s.py").write_text("def go():\n    pass\n", encoding="utf-8")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text("<!-- dorm:code s#go -->\n", encoding="utf-8")
    (tmp_path / "raw.txt").write_text("ignored\n", encoding="utf-8")
    res = extract_repository(
        tmp_path, paths=["crates", "__init__.py", "examples", "docs", "raw.txt"]
    )
    assert any(e.kind_id == EdgeKind.DOCUMENTS and e.target_key == "py:s.go" for e in res.edges)
    assert any(
        e.kind_id == EdgeKind.IMPORTS and e.target_key == "file:crates/c/src/sub/mod.rs"
        for e in res.edges
    )
    assert any(e.kind_id == EdgeKind.IMPORTS and e.target_key == "rs:top" for e in res.edges)
