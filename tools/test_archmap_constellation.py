"""Unit tests for the pure-Python 16:9 cross-FFI codebase constellation renderer."""

from pathlib import Path

from archmap.constellation import CONSTELLATION_CSS, render_constellation_svg
from archmap.constellation_data import extract_constellation
from archmap.maps import DIAGRAMS
from archmap.svg import stamp_text
from repo_hygiene import check_svg_content


def _seed_mini_repo(root: Path) -> None:
    (root / "pyproject.toml").write_text(
        '[tool.maturin]\npython-source = "python"\n', encoding="utf-8"
    )
    py_root = root / "python" / "pgdorm"
    (py_root / "migrate" / "_plan").mkdir(parents=True)
    (py_root / "runtime" / "_exec").mkdir(parents=True)
    (py_root / "enums.py").write_text("class Mode:\n    FAST = 1\n", encoding="utf-8")
    (py_root / "_pgdorm.pyi").write_text("def compile_ddl() -> str: ...\n", encoding="utf-8")
    (py_root / "migrate" / "_plan" / "_ddl.py").write_text(
        "from pgdorm._pgdorm import compile_ddl\ndef run() -> str:\n    return compile_ddl()\n",
        encoding="utf-8",
    )
    (py_root / "runtime" / "_exec" / "_runner.py").write_text(
        "from pgdorm.enums import Mode\ndef check() -> int:\n    return Mode.FAST\n",
        encoding="utf-8",
    )

    py_ddl = root / "crates" / "pgdorm-py" / "src" / "ddl"
    py_ddl.mkdir(parents=True)
    (py_ddl / "mod.rs").write_text(
        '#[pyfunction(name = "compile_ddl")]\npub fn compile_ddl() {}\n',
        encoding="utf-8",
    )
    comp_src = root / "crates" / "pgdorm-compiler" / "src"
    comp_src.mkdir(parents=True)
    (comp_src / "lib.rs").write_text("pub fn emit_ddl() {}\n", encoding="utf-8")
    # Rust test files MUST be excluded from production constellation counts.
    comp_tests = root / "crates" / "pgdorm-compiler" / "tests"
    comp_tests.mkdir(parents=True)
    (comp_tests / "golden.rs").write_text("fn test_emit() {}\n", encoding="utf-8")
    erd_src = root / "crates" / "pgdorm-erd" / "src"
    erd_src.mkdir(parents=True)
    (erd_src / "lib.rs").write_text("pub fn render() {}\n", encoding="utf-8")
    (erd_src / "tests.rs").write_text("fn test_render() {}\n", encoding="utf-8")


def test_constellation_excludes_rust_tests_and_resolves_ffi_one_hop(tmp_path: Path) -> None:
    _seed_mini_repo(tmp_path)
    data = extract_constellation(tmp_path)
    paths = {f.path for f in data.files}
    assert "crates/pgdorm-compiler/src/lib.rs" in paths
    assert "crates/pgdorm-compiler/tests/golden.rs" not in paths
    assert "crates/pgdorm-erd/src/tests.rs" not in paths
    assert data.ffi_binds == 1
    assert data.unresolved_ffi == 0
    assert any(
        e.src == "python/pgdorm/migrate/_plan/_ddl.py"
        and e.tgt == "crates/pgdorm-py/src/ddl/mod.rs"
        and e.fam == "ffi"
        for e in data.edges
    )


def test_constellation_svg_is_deterministic_valid_and_theme_scoped(tmp_path: Path) -> None:
    _seed_mini_repo(tmp_path)
    first = render_constellation_svg(tmp_path)
    second = render_constellation_svg(tmp_path)
    assert first == second
    assert stamp_text(first) is not None
    assert 'viewBox="0 0 1440 810"' in first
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
    assert not any(d.stem == "arch-fullstack" for d in DIAGRAMS)
