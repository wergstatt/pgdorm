"""Unit tests for Rust crate-DAG scoping, star re-exports, and doc-link collisions."""

import importlib
from pathlib import Path
from typing import Any

_ext: Any = importlib.import_module("pgdorm.codegraph._extract")
EdgeKind = _ext.EdgeKind
extract_repository = _ext.extract_repository


def test_crate_dag_isolation_star_reexports_and_doc_collisions(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.maturin]\npython-source = "python"\n', encoding="utf-8"
    )
    # Cargo workspace: compiler -> ir, py -> (compiler, ir). Compiler MUST NOT link into py!
    for crate, deps in (
        ("pgdorm-ir", ""),
        ("pgdorm-compiler", 'pgdorm-ir = { path = "../pgdorm-ir" }\n'),
        ("pgdorm-py", 'pgdorm-ir = { path = "../pgdorm-ir" }\n'),
    ):
        cdir = tmp_path / "crates" / crate / "src"
        cdir.mkdir(parents=True)
        (tmp_path / "crates" / crate / "Cargo.toml").write_text(
            f'[package]\nname = "{crate}"\nversion = "0.1.0"\n[dependencies]\n{deps}',
            encoding="utf-8",
        )
    # Broken Cargo.toml and missing [package].name ignored gracefully.
    bad_crate = tmp_path / "crates" / "broken"
    bad_crate.mkdir(parents=True)
    (bad_crate / "Cargo.toml").write_text("[broken", encoding="utf-8")
    nameless = tmp_path / "crates" / "nameless"
    nameless.mkdir(parents=True)
    (nameless / "Cargo.toml").write_text("[dependencies]\n", encoding="utf-8")

    (tmp_path / "crates" / "pgdorm-ir" / "src" / "ident").mkdir()
    (tmp_path / "crates" / "pgdorm-ir" / "src" / "ident" / "mod.rs").write_text(
        "pub fn quote_ident(s: &str) {\n}\n", encoding="utf-8"
    )
    (tmp_path / "crates" / "pgdorm-ir" / "src" / "lib.rs").write_text(
        "pub mod ident;\n"
        "pub use crate::ident::quote_ident;\n"
        "pub use crate::loop_a;\n"
        "pub use crate::loop_a as loop_b;\n"
        "pub struct SharedType {}\n"
        "pub fn dup_fn() {}\n",
        encoding="utf-8",
    )
    (tmp_path / "crates" / "pgdorm-ir" / "src" / "sub.rs").write_text(
        "use crate::SharedType;\n"
        "use crate::missing_item;\n"
        "impl SharedType {\n"
        "    pub fn ping() {}\n"
        "}\n"
        "pub trait Marker {}\n"
        "impl Marker for SharedType {}\n"
        "pub fn dup_fn() {}\n"
        "pub fn call_missing() {\n"
        "    nonexistent_ext();\n"
        "    missing_item();\n"
        "    loop_a();\n"
        "    SharedType::no_such_method();\n"
        "}\n",
        encoding="utf-8",
    )
    (tmp_path / "crates" / "pgdorm-compiler" / "src" / "ddl.rs").write_text(
        "use pgdorm_ir::quote_ident;\n"
        "pub fn emit() {\n"
        "    quote_ident();\n"
        "    pgdorm_ir::ident::quote_ident();\n"
        "    SharedType::ping();\n"
        "    dup_fn();\n"
        "}\n"
        "pub fn emit_direct() {\n"
        "    py_only_fn();\n"
        "    missing_dep::foo();\n"
        "}\n",
        encoding="utf-8",
    )
    (tmp_path / "crates" / "pgdorm-py" / "src" / "lib.rs").write_text(
        "pub fn quote_ident() {\n    pgdorm_ir::quote_ident();\n}\n",
        encoding="utf-8",
    )
    (tmp_path / "crates" / "pgdorm-py" / "src" / "py_mod.rs").write_text(
        "pub fn py_only_fn() {}\n",
        encoding="utf-8",
    )
    # Also test cross-file trait impl & unresolved owner.
    (tmp_path / "crates" / "pgdorm-compiler" / "src" / "ghost.rs").write_text(
        "impl UnknownType {\n    pub fn m() {}\n}\n",
        encoding="utf-8",
    )

    # Python 6-hop facade, star re-exports honoring __all__, and colliding doc short names.
    pkg = tmp_path / "python" / "pgdorm"
    (pkg / "a").mkdir(parents=True)
    (pkg / "b").mkdir(parents=True)
    (pkg / "_internal").mkdir(parents=True)
    (pkg / "__init__.py").write_text("from .star_pkg import *\n", encoding="utf-8")
    (pkg / "star_pkg").mkdir(parents=True)
    (pkg / "star_pkg" / "__init__.py").write_text("from .leaf import *\n", encoding="utf-8")
    (pkg / "star_pkg" / "leaf.py").write_text(
        '__all__ = ["Exported"]\nclass Exported:\n    pass\nclass Secret:\n    pass\n',
        encoding="utf-8",
    )
    (pkg / "a" / "__init__.py").write_text("class Collide:\n    pass\n", encoding="utf-8")
    (pkg / "b" / "__init__.py").write_text("class Collide:\n    pass\n", encoding="utf-8")
    (pkg / "_internal" / "__init__.py").write_text("class HiddenApi:\n    pass\n", encoding="utf-8")
    for idx in range(1, 7):
        d = tmp_path / "python" / f"hop{idx}"
        d.mkdir(parents=True)
        (d / "__init__.py").write_text(f"from hop{idx + 1} import Deep\n", encoding="utf-8")
    deep_d = tmp_path / "python" / "hop7"
    deep_d.mkdir(parents=True)
    (deep_d / "__init__.py").write_text("class Deep:\n    pass\n", encoding="utf-8")
    (tmp_path / "python" / "consumer.py").write_text(
        "import pgdorm as pgd\n"
        "from pgdorm import *\n"
        "from pgdorm import a\n"
        "from hop1 import Deep\n"
        "def run():\n"
        "    return Exported(), pgd.Secret(), a\n",
        encoding="utf-8",
    )
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "d.md").write_text(
        "Use `Collide`, `HiddenApi`, `Exported`, `Secret`, `pgdorm.Exported`.\n",
        encoding="utf-8",
    )

    res = extract_repository(tmp_path)
    ddl_calls = {
        (e.source_key, e.target_key)
        for e in res.edges
        if e.file_path == "crates/pgdorm-compiler/src/ddl.rs" and e.kind_id == EdgeKind.CALLS
    }
    assert ("rs:ddl::emit", "rs:ident::quote_ident") in ddl_calls
    assert ("rs:ddl::emit", "rs:sub::SharedType::ping") in ddl_calls
    assert not any(tgt == "rs:quote_ident" for _, tgt in ddl_calls)
    assert not any(tgt == "rs:py_mod::py_only_fn" for _, tgt in ddl_calls)
    assert ("rs:ddl::emit_direct", "rs:py_only_fn") in ddl_calls
    # Ensure pgdorm-py's quote_ident calls pgdorm-ir::ident::quote_ident (NOT itself).
    py_calls = {
        (e.source_key, e.target_key)
        for e in res.edges
        if e.file_path == "crates/pgdorm-py/src/lib.rs" and e.kind_id == EdgeKind.CALLS
    }
    assert ("rs:quote_ident", "rs:ident::quote_ident") in py_calls
    # Cross-file impl CONTAINS and IMPLEMENTS attached to SharedType.
    assert any(
        e.kind_id == EdgeKind.CONTAINS
        and e.source_key == "rs:SharedType"
        and e.target_key == "rs:sub::SharedType::ping"
        for e in res.edges
    )
    assert any(
        e.kind_id == EdgeKind.IMPLEMENTS
        and e.source_key == "rs:SharedType"
        and e.target_key == "rs:sub::Marker"
        for e in res.edges
    )
    # 6-hop facade resolves cleanly; star-export honors __all__.
    assert any(e.kind_id == EdgeKind.IMPORTS and e.target_key == "py:hop7.Deep" for e in res.edges)
    assert any(
        e.kind_id == EdgeKind.CALLS and e.target_key == "py:pgdorm.star_pkg.leaf.Exported"
        for e in res.edges
    )
    assert not any(
        e.kind_id == EdgeKind.CALLS and e.target_key == "py:pgdorm.star_pkg.leaf.Secret"
        for e in res.edges
    )
    # References to module `a` dropped.
    assert not any(
        e.kind_id == EdgeKind.REFERENCES and e.target_key == "file:python/pgdorm/a/__init__.py"
        for e in res.edges
    )
    # Doc collisions and private submodules do NOT link.
    doc_tgts = {e.target_key for e in res.edges if e.kind_id == EdgeKind.DOCUMENTS}
    assert "py:pgdorm.star_pkg.leaf.Exported" in doc_tgts
    assert "py:pgdorm.a.Collide" not in doc_tgts
    assert "py:pgdorm.b.Collide" not in doc_tgts
    assert "py:pgdorm._internal.HiddenApi" not in doc_tgts
    assert "py:pgdorm.star_pkg.leaf.Secret" not in doc_tgts


def test_rust_module_short_name_does_not_collide_with_calls(tmp_path: Path) -> None:
    src_dir = tmp_path / "crates" / "comp" / "src"
    visit_dir = src_dir / "visit"
    visit_dir.mkdir(parents=True)
    (tmp_path / "crates" / "comp" / "Cargo.toml").write_text(
        '[package]\nname = "comp"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    (visit_dir / "mod.rs").write_text("pub mod map;\n", encoding="utf-8")
    (visit_dir / "map.rs").write_text("pub fn rewrite() {}\n", encoding="utf-8")
    (src_dir / "lib.rs").write_text(
        "pub mod visit;\n"
        "pub mod other;\n"
        "use crate::visit::map;\n"
        "pub fn transform(xs: Vec<i32>) -> Vec<i32> {\n"
        "    map::rewrite();\n"
        "    xs.into_iter().map(|x| x + 1).collect()\n"
        "}\n",
        encoding="utf-8",
    )
    (src_dir / "other.rs").write_text(
        "pub fn map_items(xs: Vec<i32>) -> Vec<i32> {\n"
        "    xs.into_iter().map(|x| x * 2).collect()\n"
        "}\n",
        encoding="utf-8",
    )

    res = extract_repository(tmp_path)
    calls = {(e.source_key, e.target_key) for e in res.edges if e.kind_id == EdgeKind.CALLS}
    assert not any(tgt == "rs:visit::map" for _, tgt in calls)
    assert ("rs:transform", "rs:visit::map::rewrite") in calls
    assert ("rs:other::map_items", "rs:map") in calls
