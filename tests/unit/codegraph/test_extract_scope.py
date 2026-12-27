"""Unit tests for Python recall: methods, typed calls, dynamic imports, ORM, and fixtures."""

import importlib
from pathlib import Path
from typing import Any

_extract: Any = importlib.import_module("pgdorm.codegraph._extract")
_linker: Any = importlib.import_module("pgdorm.codegraph._extract._linker")
_md_extract: Any = importlib.import_module("pgdorm.codegraph._extract._md_extract")
_py_constraints: Any = importlib.import_module("pgdorm.codegraph._extract._py_constraints")

EdgeKind = _extract.EdgeKind
ExistingFileMeta = _extract.ExistingFileMeta
LanguageKind = _extract.LanguageKind
NodeKind = _extract.NodeKind
ProvenanceKind = _extract.ProvenanceKind
SeedSymbol = _extract.SeedSymbol
extract_incremental = _extract.extract_incremental
extract_repository = _extract.extract_repository


def test_python_scoped_call_resolution_prefers_local_definition(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.hatch.build.targets.wheel]\npackages = ["python/app", "plain_pkg"]\n',
        encoding="utf-8",
    )
    app = tmp_path / "python" / "app"
    app.mkdir(parents=True)
    (app / "__init__.py").write_text("", encoding="utf-8")
    (app / "a.py").write_text(
        "def helper():\n    return 1\n\ndef call_local():\n    return helper()\n",
        encoding="utf-8",
    )
    (app / "b.py").write_text(
        "def helper():\n    return 2\n\ndef call_other():\n    return helper()\n",
        encoding="utf-8",
    )

    res = extract_repository(tmp_path)
    calls = {(e.source_key, e.target_key) for e in res.edges if e.kind_id == EdgeKind.CALLS}
    assert ("py:app.a.call_local", "py:app.a.helper") in calls
    assert ("py:app.b.call_other", "py:app.b.helper") in calls
    assert ("py:app.a.call_local", "py:app.b.helper") not in calls


def test_python_method_calls_typed_vars_dynamic_imports_orm_migrations_and_fixtures(
    tmp_path: Path,
) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.hatch.build.targets.wheel]\npackages = ["python/app"]\n',
        encoding="utf-8",
    )
    app = tmp_path / "python" / "app"
    migs = app / "migrations"
    migs.mkdir(parents=True)
    (app / "__init__.py").write_text(
        'import importlib\nreexp_mod = importlib.import_module(".models", __name__)\n',
        encoding="utf-8",
    )
    (app / "models.py").write_text(
        "import pgdorm as pgd\n\n"
        'class Guest(pgd.Table, schema="dorm"):\n'
        "    guest_id: pgd.Col[int] = pgd.pk()\n"
        "    phone: pgd.Col[str] = pgd.col()\n"
        "    contact_phone: pgd.Col[str] = pgd.col()\n"
        "    badge: pgd.Col[str] = pgd.col()\n\n"
        'class Room(pgd.Table, schema="dorm"):\n'
        "    room_id: pgd.Col[int] = pgd.pk()\n\n"
        'class Stay(pgd.Table, schema="dorm"):\n'
        "    stay_id: pgd.Col[int] = pgd.pk()\n"
        "    guest_id: pgd.Col[int] = pgd.fk(Guest)\n"
        "    room_id: pgd.Col[int] = pgd.fk(Room)\n\n"
        "LocalAlias = pgd.aliased(Guest)\n"
        "BadAlias = pgd.aliased(Guest())\n",
        encoding="utf-8",
    )
    (app / "engine.py").write_text(
        "class BaseEngine:\n"
        "    def inherited_step(self) -> int:\n"
        "        return 1\n\n"
        "class Engine(BaseEngine):\n"
        "    def run(self) -> int:\n"
        "        return self.unique_dispatch_hook()\n\n"
        "    def unique_dispatch_hook(self) -> int:\n"
        "        return self.inherited_step()\n\n"
        "    @classmethod\n"
        "    def build(cls) -> 'Engine':\n"
        "        return cls.make_default()\n\n"
        "    @classmethod\n"
        "    def make_default(cls) -> 'Engine':\n"
        "        return cls()\n\n"
        "class DupOne:\n"
        "    def ambiguous_op(self) -> int:\n"
        "        return 1\n\n"
        "class DupTwo:\n"
        "    def ambiguous_op(self) -> int:\n"
        "        return 2\n\n"
        "class CycA(CycB):\n    pass\n"
        "class CycB(CycA):\n    pass\n"
        "class L0:\n    pass\n"
        "class L1(L0):\n    pass\n"
        "class L2(L1):\n    pass\n"
        "class L3(L2):\n    pass\n"
        "class L4(L3):\n    pass\n"
        "class L5(L4):\n    pass\n"
        "def trigger_deep(a: CycA, b: L5):\n"
        "    return a.no_such_m(), b.no_such_m()\n",
        encoding="utf-8",
    )
    (app / "service.py").write_text(
        "from typing import Annotated, Optional\n"
        "import pgdorm as pgd\n"
        "from pgdorm import aliased\n"
        "import app.engine as eng_mod\n"
        "from app.engine import Engine\n"
        "from app.models import Guest, Room, Stay\n\n"
        "GuestAlias = pgd.aliased(Guest)\n\n"
        "async def run_service(\n"
        "    pool: pgd.Pool,\n"
        "    eng: Engine | None,\n"
        "    eng_left: None | Engine,\n"
        "    eng_opt: Optional[Engine],\n"
        "    eng_union: Engine | Guest,\n"
        "    bad_ann: 1 + 2,\n"
        "    ghost: UnknownType,\n"
        "    count_n: int,\n"
        "    unknown_obj,\n"
        "):\n"
        "    local_eng = Engine()\n"
        "    mod_eng = eng_mod.Engine()\n"
        "    non_pgd = eng_mod.select(1)\n"
        "    copied_eng = local_eng\n"
        "    eng_ann: Annotated[Engine, 'tag'] | None = Engine()\n"
        "    local_room = pgd.aliased(Room)\n"
        "    bare_guest = aliased(Guest)\n"
        "    q = (\n"
        "        pgd.select(GuestAlias)\n"
        "        .include(local_room, through=Stay)\n"
        "        .where(GuestAlias.phone == 'x')\n"
        "    )\n"
        "    await pool.copy_in(Guest, [])\n"
        "    await pool.copy_in(table=Room)\n"
        "    await pool.copy_in(other=1)\n"
        "    await pool.copy_in(unknown_obj)\n"
        "    unknown_obj.unique_dispatch_hook()\n"
        "    unknown_obj.ambiguous_op()\n"
        "    unknown_obj.__str__()\n"
        "    local_eng.run()()\n"
        "    return (\n"
        "        eng.run(),\n"
        "        eng_left.run(),\n"
        "        eng_opt.run(),\n"
        "        eng_union,\n"
        "        bad_ann,\n"
        "        ghost,\n"
        "        non_pgd,\n"
        "        count_n,\n"
        "        mod_eng.run(),\n"
        "        copied_eng.run(),\n"
        "        eng_ann.run(),\n"
        "        bare_guest,\n"
        "        q,\n"
        "    )\n",
        encoding="utf-8",
    )
    (migs / "0001_evolve.py").write_text(
        "import pgdorm.migrate as pgdm\n\n"
        "MIGRATION = [\n"
        "    pgdm.CreateTable(\n"
        "        pgdm.TableSnapshot(\n"
        "            schema='dorm',\n"
        "            name='guest',\n"
        "            columns=(\n"
        "                pgdm.ColumnSnapshot(name='phone'),\n"
        "                'guest_id',\n"
        "                pgdm.ColumnSnapshot(),\n"
        "                123,\n"
        "            ),\n"
        "        )\n"
        "    ),\n"
        "    other_helper(),\n"
        "    pgdm.AddColumn(\n"
        "        table='dorm.guest',\n"
        "        column=pgdm.ColumnSnapshot(name='badge'),\n"
        "    ),\n"
        "    pgdm.AlterColumn(schema='dorm', table='guest', column='phone'),\n"
        "    pgdm.CreateIndex(\n"
        "        table='dorm.guest',\n"
        "        index=pgdm.IndexSnapshot(columns=('phone',)),\n"
        "    ),\n"
        "    pgdm.RenameColumn(\n"
        "        schema='dorm',\n"
        "        table='guest',\n"
        "        old_name='phone',\n"
        "        new_name='contact_phone',\n"
        "    ),\n"
        "    pgdm.CreateTable(dynamic_tbl),\n"
        "    pgdm.CreateIndex(table='dorm.guest', columns=None),\n"
        "]\n",
        encoding="utf-8",
    )
    tests_dir = tmp_path / "tests"
    unit_dir = tests_dir / "unit"
    unit_dir.mkdir(parents=True)
    (tests_dir / "conftest.py").write_text(
        "import pytest\n\n"
        "@pytest.fixture\n"
        "def dorm_db():\n"
        "    return 1\n\n"
        "@pytest.fixture(scope='module')\n"
        "def scoped_db():\n"
        "    return 2\n\n"
        "@pytest.fixture(name='custom_pool')\n"
        "def _make_custom(dorm_db):\n"
        "    return dorm_db\n",
        encoding="utf-8",
    )
    (unit_dir / "test_dynamic.py").write_text(
        "import importlib\n\n"
        "_svc = importlib.import_module('app.service')\n"
        "_rel1 = importlib.import_module('.engine', 'app')\n"
        "_rel2 = importlib.import_module('.models', package='app')\n"
        "_rel3 = importlib.import_module('.models', other='x')\n"
        "importlib.import_module('app.models')\n"
        "_dyn = importlib.import_module(dynamic_name)\n"
        "_empty = importlib.import_module('   ')\n\n"
        "def test_everything(dorm_db, scoped_db, custom_pool, tmp_path):\n"
        "    return _svc, _rel1, _rel2, _dyn, _empty, dorm_db, scoped_db, custom_pool, tmp_path\n",
        encoding="utf-8",
    )

    res = extract_repository(tmp_path)
    calls = {
        (e.source_key, e.target_key, e.provenance_id)
        for e in res.edges
        if e.kind_id == EdgeKind.CALLS
    }
    assert (
        "py:app.engine.Engine.run",
        "py:app.engine.Engine.unique_dispatch_hook",
        ProvenanceKind.AST,
    ) in calls
    assert (
        "py:app.engine.Engine.unique_dispatch_hook",
        "py:app.engine.BaseEngine.inherited_step",
        ProvenanceKind.AST,
    ) in calls
    assert (
        "py:app.service.run_service",
        "py:app.engine.Engine.run",
        ProvenanceKind.TYPE_RESOLVED,
    ) in calls
    assert (
        "py:app.service.run_service",
        "py:app.engine.Engine.unique_dispatch_hook",
        ProvenanceKind.HEURISTIC,
    ) in calls
    assert not any("ambiguous_op" in tgt for _, tgt, _ in calls)
    assert any(
        src == "py:app.service.run_service" and tgt.startswith("py:pgdorm.query.Select.")
        for src, tgt, _ in calls
    )

    # importlib.import_module dynamic import edges.
    imports = {(e.source_key, e.target_key) for e in res.edges if e.kind_id == EdgeKind.IMPORTS}
    assert ("file:tests/unit/test_dynamic.py", "py:app.service") in imports
    assert ("file:tests/unit/test_dynamic.py", "py:app.engine") in imports
    assert ("file:tests/unit/test_dynamic.py", "py:app.models") in imports

    # ORM copy_in, include(through=...), and aliased(Table).
    writes_tbl = {
        (e.source_key, e.target_key, e.detail)
        for e in res.edges
        if e.kind_id == EdgeKind.WRITES_TABLE
    }
    assert ("py:app.service.run_service", "py:app.models.Guest", "") in writes_tbl
    assert ("py:app.service.run_service", "py:app.models.Room", "") in writes_tbl
    reads_tbl = {
        (e.source_key, e.target_key) for e in res.edges if e.kind_id == EdgeKind.READS_TABLE
    }
    assert ("py:app.service.run_service", "py:app.models.Guest") in reads_tbl
    assert ("py:app.service.run_service", "py:app.models.Room") in reads_tbl
    assert ("py:app.service.run_service", "py:app.models.Stay") in reads_tbl

    # MigrationOp string table/column lineage.
    assert (
        "py:app.migrations.0001_evolve.MIGRATION",
        "py:app.models.Guest",
        "migration_op",
    ) in writes_tbl
    writes_col = {
        (e.source_key, e.target_key, e.detail)
        for e in res.edges
        if e.kind_id == EdgeKind.WRITES_COLUMN
    }
    assert (
        "py:app.migrations.0001_evolve.MIGRATION",
        "py:app.models.Guest.badge",
        "migration_op",
    ) in writes_col
    assert (
        "py:app.migrations.0001_evolve.MIGRATION",
        "py:app.models.Guest.phone",
        "migration_op",
    ) in writes_col
    assert (
        "py:app.migrations.0001_evolve.MIGRATION",
        "py:app.models.Guest.contact_phone",
        "migration_op",
    ) in writes_col

    # @pytest.fixture parameter-injection CALLS edges.
    assert (
        "py:tests.unit.test_dynamic.test_everything",
        "py:tests.conftest.dorm_db",
        ProvenanceKind.AST,
    ) in calls
    assert (
        "py:tests.unit.test_dynamic.test_everything",
        "py:tests.conftest._make_custom",
        ProvenanceKind.AST,
    ) in calls
    assert (
        "py:tests.conftest._make_custom",
        "py:tests.conftest.dorm_db",
        ProvenanceKind.AST,
    ) in calls
    assert not any("tmp_path" in tgt for _, tgt, _ in calls)

    # Direct helper edge branches for _linker, _md_extract, and _py_constraints.
    methods: dict[str, str | None] = {}
    _linker._record_unique_method(methods, "ping", "py:a.ping")
    _linker._record_unique_method(methods, "ping", "py:a.ping")
    assert methods["ping"] == "py:a.ping"
    st_edge = _linker.new_repo_state(tmp_path)
    assert _linker._resolve_inherited_method("nodot", st_edge) is None
    st_edge.py_star_reexports["pkg.root"] = ("pkg.a",)
    st_edge.py_star_reexports["pkg.a"] = ("pkg.b",)
    st_edge.py_star_reexports["pkg.b"] = ("pkg.a",)
    assert _linker._star_match("pkg.a", "missing", st_edge, set()) is None
    st_edge.py_seed_exports["pkg.b"] = {"seeded_sym"}
    assert _linker._star_match("pkg.root", "seeded_sym", st_edge, set()) == "pkg.b.seeded_sym"
    st_edge.py_exports["pkg.b"] = frozenset({"live_sym"})
    assert _linker._star_match("pkg.a", "live_sym", st_edge, set()) == "pkg.b.live_sym"
    shorts: dict[str, str | None] = {}
    _md_extract.record_api_short_name(shorts, "pgdorm.a.Dup", "Dup", "py:pgdorm.a.Dup", True)
    _md_extract.record_api_short_name(shorts, "pgdorm.b.Dup", "Dup", "py:pgdorm.b.Dup", True)
    assert shorts["Dup"] is None
    _py_constraints.emit_migration_op_edges(
        None, "NotAnOp", file_path="m.py", source_key="s", str_consts={}, edges=[]
    )
    _py_constraints.walk_migration_op_calls(
        None, file_path="m.py", source_key="s", str_consts={}, edges=[]
    )

    # Incremental extraction with seed fixture symbol.
    conftest_p = tests_dir / "conftest.py"
    st = conftest_p.stat()
    existing = {
        "tests/conftest.py": ExistingFileMeta(
            file_path="tests/conftest.py",
            content_hash="h",
            size_bytes=st.st_size,
            mtime_ns=st.st_mtime_ns,
            language_id=int(LanguageKind.PYTHON),
        )
    }
    seeds = [
        SeedSymbol(
            file_path="tests/conftest.py",
            symbol_key="py:tests.conftest.dorm_db",
            kind_id=int(NodeKind.ENTRYPOINT),
            language_id=int(LanguageKind.PYTHON),
            name="dorm_db",
            qualified_name="tests.conftest.dorm_db",
            is_fixture=True,
        )
    ]
    inc = extract_incremental(tmp_path, existing_files=existing, seed_symbols=seeds)
    assert any(e.target_key == "py:tests.conftest.dorm_db" for e in inc.edges)
