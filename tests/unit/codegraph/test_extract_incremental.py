"""Unit tests for `extract_incremental` and extractor edge-case branches."""

import importlib
from pathlib import Path
from typing import Any

_ext: Any = importlib.import_module("pgdorm.codegraph._extract")
EdgeKind = _ext.EdgeKind
LanguageKind = _ext.LanguageKind
NodeKind = _ext.NodeKind
extract_repository = _ext.extract_repository


def test_extract_incremental_stat_skip_hash_skip_and_parity(tmp_path: Path) -> None:
    ExistingFileMeta = _ext.ExistingFileMeta
    SeedSymbol = _ext.SeedSymbol
    extract_incremental = _ext.extract_incremental

    (tmp_path / "pyproject.toml").write_text(
        '[tool.maturin]\npython-source = "python"\n', encoding="utf-8"
    )
    pkg = tmp_path / "python" / "pgdorm"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("from .core import run_core\n", encoding="utf-8")
    (pkg / "core.py").write_text("def run_core():\n    return 1\n", encoding="utf-8")
    (pkg / "_pgdorm.pyi").write_text(
        "class Pool:\n    def ping(self) -> int: ...\n", encoding="utf-8"
    )
    rs_dir = tmp_path / "crates" / "pgdorm-py" / "src"
    rs_dir.mkdir(parents=True)
    (tmp_path / "crates" / "pgdorm-py" / "Cargo.toml").write_text(
        '[package]\nname = "pgdorm-py"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    (rs_dir / "lib.rs").write_text(
        '#[pyclass(name = "Pool")]\n'
        "pub struct PyPool {}\n"
        "#[pymethods]\n"
        "impl PyPool {\n"
        "    pub fn ping(&self) {}\n"
        "}\n",
        encoding="utf-8",
    )
    (tmp_path / "python" / "app.py").write_text(
        "import pgdorm as pg\ndef go():\n    return pg.run_core()\n", encoding="utf-8"
    )
    (tmp_path / "python" / "gone.py").write_text("def old():\n    pass\n", encoding="utf-8")

    full = extract_repository(tmp_path)
    meta = {
        f.file_path: ExistingFileMeta(
            file_path=f.file_path,
            content_hash=f.content_hash,
            size_bytes=f.size_bytes,
            mtime_ns=f.mtime_ns,
            language_id=f.language_id,
        )
        for f in full.files
    }
    seeds = tuple(
        SeedSymbol(
            file_path=s.file_path,
            symbol_key=s.symbol_key,
            kind_id=s.kind_id,
            language_id=s.language_id,
            name=s.name,
            qualified_name=s.qualified_name,
        )
        for s in full.symbols
    )

    # 1. Zero-change stat-first skip.
    inc0 = extract_incremental(tmp_path, existing_files=meta, seed_symbols=seeds)
    assert inc0.changed_files == ()
    assert inc0.symbols == ()
    assert inc0.edges == ()
    assert inc0.unchanged_count == len(full.files)

    # 2. Mtime bump with identical bytes skips parse via SHA-256 hash.
    app_p = tmp_path / "python" / "app.py"
    app_p.write_text(app_p.read_text(encoding="utf-8"), encoding="utf-8")
    stale_meta = dict(meta)
    prev_app = meta["python/app.py"]
    stale_meta["python/app.py"] = ExistingFileMeta(
        file_path=prev_app.file_path,
        content_hash=prev_app.content_hash,
        size_bytes=prev_app.size_bytes,
        mtime_ns=prev_app.mtime_ns - 999,
        language_id=prev_app.language_id,
    )
    inc_same = extract_incremental(tmp_path, existing_files=stale_meta, seed_symbols=seeds)
    assert inc_same.changed_files == ()
    assert inc_same.unchanged_count == len(full.files)

    # 3. Modify python/app.py + crates/pgdorm-py/src/lib.rs, delete python/gone.py.
    app_p.write_text(
        "import pgdorm as pg\ndef go():\n    return pg.run_core() + 1\n", encoding="utf-8"
    )
    (rs_dir / "lib.rs").write_text(
        '#[pyclass(name = "Pool")]\n'
        "pub struct PyPool {}\n"
        "#[pymethods]\n"
        "impl PyPool {\n"
        "    pub fn ping(&self) {\n"
        "        let _ = 1;\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )
    (tmp_path / "python" / "gone.py").unlink()
    inc1 = extract_incremental(tmp_path, existing_files=meta, seed_symbols=seeds)
    assert "python/gone.py" not in inc1.present_paths
    assert {f.file_path for f in inc1.changed_files} == {
        "python/app.py",
        "crates/pgdorm-py/src/lib.rs",
    }
    assert any(
        e.kind_id == EdgeKind.CALLS and e.target_key == "py:pgdorm.core.run_core"
        for e in inc1.edges
    )
    assert any(
        e.kind_id == EdgeKind.FFI_BINDS and e.target_key == "py:pgdorm._pgdorm.Pool.ping"
        for e in inc1.edges
    )


def test_edge_cases_for_branch_completeness(tmp_path: Path) -> None:
    ExistingFileMeta = _ext.ExistingFileMeta
    SeedSymbol = _ext.SeedSymbol
    extract_incremental = _ext.extract_incremental
    rs_scope = importlib.import_module("pgdorm.codegraph._extract._rs_scope")
    linker = importlib.import_module("pgdorm.codegraph._extract._linker")

    # 1. `crate_name_for_path` edge case with bare `"crates"`, no `crates/` dir.
    assert rs_scope.crate_name_for_path("crates") == ""
    assert rs_scope.load_crate_deps(tmp_path) == {}

    # 2. Duplicate same symbol key in short-name maps is idempotent.
    shorts: dict[str, str | None] = {}
    linker.record_api_short_name(shorts, "pgdorm.x.Item", "Item", "py:pgdorm.x.Item", True)
    linker.record_api_short_name(shorts, "pgdorm.x.Item", "Item", "py:pgdorm.x.Item", True)
    assert shorts["Item"] == "py:pgdorm.x.Item"
    rs_shorts: dict[str, str | None] = {}
    rs_scope._record_short_name(rs_shorts, "Foo", "rs:Foo", NodeKind.STRUCT)
    rs_scope._record_short_name(rs_shorts, "Foo", "rs:Foo", NodeKind.STRUCT)
    assert rs_shorts["Foo"] == "rs:Foo"

    # 3. 7-hop Rust pub-use chain terminates after _MAX_REEXPORT_DEPTH.
    sc = rs_scope.RustScopeIndex(
        crate_reexports={"c": {f"r{i}": f"r{i + 1}" for i in range(8)}},
        crate_symbols={"c": {"r8": "rs:r8"}},
    )
    assert rs_scope._lookup_in_crate("r0", "c", sc) is None

    # 4. Python facade cycles, star cycles, seed-export fallback, and incremental non-rust path.
    (tmp_path / "pyproject.toml").write_text(
        '[tool.pyright]\nextraPaths = ["python", "absent_dir"]\n', encoding="utf-8"
    )
    pkg = tmp_path / "python" / "pgdorm"
    (pkg / "cyc1").mkdir(parents=True)
    (pkg / "cyc2").mkdir(parents=True)
    (pkg / "s1").mkdir(parents=True)
    (pkg / "s2").mkdir(parents=True)
    (pkg / "__init__.py").write_text("from .s1 import *\n", encoding="utf-8")
    (pkg / "cyc1" / "__init__.py").write_text("from pgdorm.cyc2 import Loop\n", encoding="utf-8")
    (pkg / "cyc2" / "__init__.py").write_text("from pgdorm.cyc1 import Loop\n", encoding="utf-8")
    (pkg / "s1" / "__init__.py").write_text("from pgdorm.s2 import *\n", encoding="utf-8")
    (pkg / "s2" / "__init__.py").write_text("from pgdorm.s1 import *\n", encoding="utf-8")
    (pkg / "other.pyi").write_text("class Alt:\n    pass\n", encoding="utf-8")
    (tmp_path / "python" / "use_cyc.py").write_text(
        "from pgdorm.cyc1 import Loop\nfrom pgdorm import *\n"
        "def go():\n    return Missing(), Loop(), SeededOnly()\n",
        encoding="utf-8",
    )
    (tmp_path / "python" / "bare.py").write_text("x = 1\n", encoding="utf-8")

    # Seed includes a FILE symbol with qualified_name == file_path, an extra .pyi,
    # a seed-only exported symbol, and a bare file under `python/`.
    full = extract_repository(tmp_path)
    meta = {
        f.file_path: ExistingFileMeta(
            file_path=f.file_path,
            content_hash=f.content_hash,
            size_bytes=f.size_bytes,
            mtime_ns=f.mtime_ns,
            language_id=f.language_id,
        )
        for f in full.files
    }
    seeds = [
        SeedSymbol(
            file_path=s.file_path,
            symbol_key=s.symbol_key,
            kind_id=s.kind_id,
            language_id=s.language_id,
            name=s.name,
            qualified_name=s.qualified_name,
        )
        for s in full.symbols
    ]
    seeds.append(
        SeedSymbol(
            file_path="python/bare.py",
            symbol_key="file:python/bare.py",
            kind_id=NodeKind.FILE,
            language_id=LanguageKind.PYTHON,
            name="bare.py",
            qualified_name="python/bare.py",
        )
    )
    seeds.append(
        SeedSymbol(
            file_path="python/pgdorm/__init__.py",
            symbol_key="py:pgdorm.s1.SeededOnly",
            kind_id=NodeKind.CLASS,
            language_id=LanguageKind.PYTHON,
            name="SeededOnly",
            qualified_name="pgdorm.s1.SeededOnly",
        )
    )
    # Mark `python/pgdorm/__init__.py` as unchanged in meta so we test _load_facades skipping
    # changed files when modifying `python/pgdorm/s1/__init__.py` and `python/use_cyc.py`.
    (tmp_path / "python" / "use_cyc.py").write_text(
        "from pgdorm.cyc1 import Loop\nfrom pgdorm import *\n"
        "def go():\n    return Missing(), Loop(), SeededOnly(), 2\n",
        encoding="utf-8",
    )
    (tmp_path / "python" / "pgdorm" / "s1" / "__init__.py").write_text(
        "from pgdorm.s2 import *\n# touch\n", encoding="utf-8"
    )
    inc = extract_incremental(tmp_path, existing_files=meta, seed_symbols=seeds)
    assert {f.file_path for f in inc.changed_files} == {
        "python/use_cyc.py",
        "python/pgdorm/s1/__init__.py",
    }

    # Test star_match seed_exports fallback and _is_star_exported seed_exports branch directly.
    st_seed = linker.new_repo_state(tmp_path)
    st_seed.py_star_reexports["pkg"] = ("pkg.sub",)
    st_seed.py_seed_exports["pkg.sub"] = {"Val"}
    st_seed.py_symbols["pkg.sub.Val"] = "py:pkg.sub.Val"
    st_seed.py_sym_keys.add("py:pkg.sub.Val")
    st_seed.py_file_stars["use.py"] = ("pkg.sub",)
    assert linker._star_match("pkg", "Val", st_seed, set()) == "pkg.sub.Val"
    assert linker._is_star_exported("pkg.sub", "Val", st_seed) is True
    assert linker._resolve_py_for_file("Val", "use.py", st_seed) == "py:pkg.sub.Val"
    # Direct test: parsed exports hit in _is_star_exported.
    st_seed.py_exports["pkg.exp"] = frozenset({"Pub"})
    assert linker._is_star_exported("pkg.exp", "Pub", st_seed) is True
    # Direct test: star export whose facade resolves to an unknown key falls through.
    st_seed.py_seed_exports["pkg.sub"].add("Ghost")
    assert linker._resolve_py_for_file("Ghost", "use.py", st_seed) == "py:Ghost"
    # Seeded-only module with no parsed exports resolves via `py_seed_exports`.
    st_seed.py_file_stars["use.py"] = ("pkg",)
    assert linker._is_star_exported("pkg", "Val", st_seed) is True
    assert linker._resolve_py_facade("pgdorm.cyc1.Loop", st_seed) == "py:pgdorm.cyc1.Loop"
    st_seed.py_reexports["c1"] = {"X": "c2.X"}
    st_seed.py_reexports["c2"] = {"X": "c1.X"}
    assert linker._resolve_py_facade("c1.X", st_seed) == "py:c1.X"
    # 9-hop facade exceeds _MAX_FACADE_DEPTH and returns unresolved final hop.
    for i in range(10):
        st_seed.py_reexports[f"d{i}"] = {"T": f"d{i + 1}.T"}
    assert linker._resolve_py_facade("d0.T", st_seed) == "py:d8.T"
    # Unchanged Rust crate + private Python seed symbol + Markdown seed symbol in incremental run.
    rs_dir = tmp_path / "crates" / "c" / "src"
    rs_dir.mkdir(parents=True)
    (tmp_path / "crates" / "c" / "Cargo.toml").write_text(
        '[package]\nname = "c"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    (rs_dir / "lib.rs").write_text("pub fn keep() {}\n", encoding="utf-8")
    (tmp_path / "python" / "priv.py").write_text("def _secret():\n    pass\n", encoding="utf-8")
    (tmp_path / "docs").mkdir(exist_ok=True)
    (tmp_path / "docs" / "note.md").write_text("# Note\n", encoding="utf-8")
    full2 = extract_repository(tmp_path)
    meta2 = {
        f.file_path: ExistingFileMeta(
            file_path=f.file_path,
            content_hash=f.content_hash,
            size_bytes=f.size_bytes,
            mtime_ns=f.mtime_ns,
            language_id=f.language_id,
        )
        for f in full2.files
    }
    seeds2 = [
        SeedSymbol(
            file_path=s.file_path,
            symbol_key=s.symbol_key,
            kind_id=s.kind_id,
            language_id=s.language_id,
            name=s.name,
            qualified_name=s.qualified_name,
        )
        for s in full2.symbols
    ]
    (tmp_path / "python" / "bare.py").write_text("x = 2\n", encoding="utf-8")
    inc2 = extract_incremental(tmp_path, existing_files=meta2, seed_symbols=seeds2)
    assert {f.file_path for f in inc2.changed_files} == {"python/bare.py"}
    # Root __init__.py (empty module name) does not populate py_reexports.
    assert (
        linker.ingest_python_facade(
            importlib.import_module("pgdorm.codegraph._extract._py_extract").extract_python_details(
                "__init__.py", "from pkg import a\n", module_name=""
            ),
            st_seed,
        )
        is None
    )


def test_incremental_promotes_cross_file_abstract_table_from_seed(tmp_path: Path) -> None:
    _ext = importlib.import_module("pgdorm.codegraph._extract")
    ExistingFileMeta = _ext.ExistingFileMeta
    NodeKind = _ext.NodeKind
    SeedSymbol = _ext.SeedSymbol
    extract_incremental = _ext.extract_incremental
    extract_repository = _ext.extract_repository

    pkg = tmp_path / "python" / "dorm"
    pkg.mkdir(parents=True)
    (tmp_path / "pyproject.toml").write_text(
        '[tool.pyright]\nextraPaths = ["python"]\n', encoding="utf-8"
    )
    (pkg / "__init__.py").write_text(
        'from dorm._bases import DeskTable\n__all__ = ["DeskTable"]\n', encoding="utf-8"
    )
    (pkg / "_bases.py").write_text(
        "import pgdorm as pg\n\n"
        'class DeskTable(pg.Table, abstract=True, schema="desk"):\n'
        "    pass\n",
        encoding="utf-8",
    )
    (pkg / "desk.py").write_text(
        "import pgdorm as pg\n"
        "from dorm import DeskTable\n\n"
        "class Guest(DeskTable):\n"
        "    guest_id: pg.Col[int] = pg.pk()\n",
        encoding="utf-8",
    )
    full = extract_repository(tmp_path)
    meta = {
        f.file_path: ExistingFileMeta(
            file_path=f.file_path,
            content_hash=f.content_hash,
            size_bytes=f.size_bytes,
            mtime_ns=f.mtime_ns,
            language_id=f.language_id,
        )
        for f in full.files
    }
    seeds = [
        SeedSymbol(
            file_path=s.file_path,
            symbol_key=s.symbol_key,
            kind_id=s.kind_id,
            language_id=s.language_id,
            name=s.name,
            qualified_name=s.qualified_name,
            schema_name=str(dict(s.metadata).get("schema_name", "")),
            is_abstract_table=dict(s.metadata).get("is_abstract_table") is True,
        )
        for s in full.symbols
    ]

    # Edit only a new/modified subclass file while _bases.py and __init__.py stay unchanged.
    (pkg / "vip.py").write_text(
        "import pgdorm as pg\n"
        "from dorm import DeskTable\n\n"
        "class VipGuest(DeskTable):\n"
        "    vip_id: pg.Col[int] = pg.pk()\n"
        "    badge: pg.Col[str] = pg.col()\n",
        encoding="utf-8",
    )
    inc = extract_incremental(tmp_path, existing_files=meta, seed_symbols=seeds)
    assert {f.file_path for f in inc.changed_files} == {"python/dorm/vip.py"}
    by_q = {s.qualified_name: s for s in inc.symbols}
    assert by_q["dorm.vip.VipGuest"].kind_id == NodeKind.PG_TABLE
    assert ("schema_name", "desk") in by_q["dorm.vip.VipGuest"].metadata
    assert by_q["dorm.vip.VipGuest.badge"].kind_id == NodeKind.PG_COLUMN
