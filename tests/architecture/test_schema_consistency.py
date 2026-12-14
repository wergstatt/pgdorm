import importlib.util
import re
import sys
from pathlib import Path
from types import ModuleType

from tests.architecture._common import REPO_ROOT


def _load_example_module(name: str, filename: str) -> ModuleType:
    if name in sys.modules:
        return sys.modules[name]
    path = REPO_ROOT / "examples" / filename
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None
    assert spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_schema_has_no_dead_tables() -> None:
    """Rule A: every concrete table in examples/schema.py is in ALL/TEMP/UNLOGGED/READ_ONLY."""
    tools = _load_example_module("_pgdorm_examples_tools", "_tools.py")
    errors: list[str] = tools.check_schema_dead_tables()
    assert not errors, "Dead tables in examples/schema.py:\n  " + "\n  ".join(errors)


def test_schema_table_groups_integrity() -> None:
    """Rule B: ACT1/ACT2/ACT4 and INTERNSHIP_STEPS are subsets of ALL_TABLES, covering all."""
    tools = _load_example_module("_pgdorm_examples_tools", "_tools.py")
    errors: list[str] = tools.check_schema_table_groups()
    assert not errors, "Table group mismatch in examples/schema.py:\n  " + "\n  ".join(errors)


def test_example_companions_guard_catches_unregistered_and_stale(tmp_path: Path) -> None:
    """Rule C: AST guard flags unregistered local/nested tables and stale companion entries."""
    tools = _load_example_module("_pgdorm_examples_tools", "_tools.py")
    entry_cls = tools.CompanionEntry
    category = tools.CompanionCategory

    (tmp_path / "valid_demo.py").write_text(
        "import pgdorm as pg\n\n"
        "class AllowedCompanion(pg.Table):\n"
        "    allowed_companion_id: pg.Col[int] = pg.col(pk=True)\n\n"
        "def build() -> None:\n"
        "    class NestedRogue(pg.Table):\n"
        "        nested_rogue_id: pg.Col[int] = pg.col(pk=True)\n",
        encoding="utf-8",
    )

    entries = (
        entry_cls(
            example_slug="valid_demo",
            class_name="AllowedCompanion",
            category=category.TYPE_DEMO,
            reason="Registered companion table",
        ),
        entry_cls(
            example_slug="removed_example",
            class_name="GhostTable",
            category=category.LEGACY,
            reason="Stale entry",
        ),
    )
    errors: list[str] = tools.check_example_companions(examples_dir=tmp_path, companions=entries)
    assert any("NestedRogue" in err for err in errors), errors
    assert any("removed_example:GhostTable" in err for err in errors), errors
    assert not any("AllowedCompanion" in err for err in errors), errors


def test_guide_snippet_guard_catches_column_collisions(tmp_path: Path) -> None:
    """Rule D: guide snippets reusing a schema.py table name cannot declare incompatible columns."""
    tools = _load_example_module("_pgdorm_examples_tools", "_tools.py")
    schema_file = tmp_path / "schema.py"
    schema_file.write_text(
        "import pgdorm as pg\n\n"
        "class Guest(pg.Table):\n"
        "    guest_id: pg.Col[int] = pg.col(pk=True)\n"
        "    first_name: pg.Col[str]\n"
        "    last_name: pg.Col[str]\n"
        "    full_name: pg.Col[str] = pg.col(generated='first_name')\n",
        encoding="utf-8",
    )

    good_snippet = tmp_path / "good_snippet.py"
    good_snippet.write_text(
        "import pgdorm as pg\n\n"
        "class Guest(pg.Table):\n"
        "    guest_id: pg.Col[int] = pg.col(pk=True)\n"
        "    first_name: pg.Col[str]\n\n"
        "class _Guest(pg.Table):\n"
        "    bogus_col: pg.Col[str]\n",
        encoding="utf-8",
    )
    assert tools.check_guide_snippet_collisions(schema_file, (good_snippet,)) == []

    bad_snippet = tmp_path / "bad_snippet.py"
    bad_snippet.write_text(
        "import pgdorm as pg\n\n"
        "class Guest(pg.Table):\n"
        "    guest_id: pg.Col[int] = pg.col(pk=True)\n"
        "    full_name: pg.Col[str]\n"
        "    unknown_field: pg.Col[int]\n",
        encoding="utf-8",
    )
    errors: list[str] = tools.check_guide_snippet_collisions(schema_file, (bad_snippet,))
    assert any("Guest.full_name" in err for err in errors), errors
    assert any("Guest.unknown_field" in err for err in errors), errors


def test_example_companions_registry_is_complete_and_fresh() -> None:
    """Rule C (live): every local table in examples/ is registered, with zero stale entries."""
    tools = _load_example_module("_pgdorm_examples_tools", "_tools.py")
    errors: list[str] = tools.check_example_companions()
    assert not errors, "Example companion drift:\n  " + "\n  ".join(errors)


def test_guide_snippets_match_canonical_schema() -> None:
    """Rule D (live): guide snippets reusing schema.py table names match canonical columns."""
    tools = _load_example_module("_pgdorm_examples_tools", "_tools.py")
    errors: list[str] = tools.check_guide_snippet_collisions()
    assert not errors, "Guide snippet schema collisions:\n  " + "\n  ".join(errors)


def test_renovation_steps_match_declared_deltas() -> None:
    """Rule E: each chained Renovation step's diff matches its declared expected op kinds."""
    import pgdorm.migrate as pgm

    examples_dir = str(REPO_ROOT / "examples")
    if examples_dir not in sys.path:
        sys.path.insert(0, examples_dir)
    variants = _load_example_module("_pgdorm_examples_variants", "_variants.py")
    for step in variants.RENOVATION_STEPS:
        prev = variants.renovated_tables(step.chapter - 1)
        curr = variants.renovated_tables(step.chapter)
        diff = pgm.diff_snapshots(
            pgm.snapshot_from_tables(*prev, schema="public"),
            pgm.snapshot_from_tables(*curr, schema="public"),
        )
        actual = tuple(sorted(type(op).__name__ for op in diff))
        expected = tuple(sorted(step.expected_op_kinds))
        assert actual == expected, (
            f"Renovation ch.{step.chapter} ({step.slug}) delta mismatch: "
            f"expected {expected}, got {actual}"
        )


def test_multi_schema_stitches_cleanly() -> None:
    """All four Dormitory sub-schemas stitch cleanly into one validated schema set and ERD."""
    from examples import schema

    import pgdorm as pg
    from pgdorm.model import validate_schema_set

    stitched = (
        *schema.CORE_TABLES,
        *schema.DESK_TABLES,
        *schema.OPS_TABLES,
        *schema.SECURITY_TABLES,
    )
    assert set(stitched) == set(schema.ALL_TABLES)
    validate_schema_set(stitched)
    svg = pg.to_svg_erd(*stitched)
    assert "<svg" in svg
    assert {t.__pg_schema__ for t in stitched} == {"core", "desk", "ops", "security"}


def test_feature_ledger_owners_exist_and_are_exercised() -> None:
    """Rule F: every FEATURES owner is a real Dormitory table/column, used by examples and tests."""
    from examples import schema

    import pgdorm as pg

    examples_dir = REPO_ROOT / "examples"
    if str(examples_dir) not in sys.path:
        sys.path.insert(0, str(examples_dir))
    features_mod = _load_example_module("_pgdorm_examples_features", "_features.py")
    views = tuple(
        v
        for v in vars(schema).values()
        if isinstance(v, type) and issubclass(v, pg.View) and v is not pg.View
    )
    canonical = {
        t.__name__: t
        for t in (
            *schema.ALL_TABLES,
            *schema.TEMP_TABLES,
            *schema.UNLOGGED_TABLES,
            *schema.READ_ONLY_TABLES,
            *views,
        )
    }
    example_sources = {
        p.name: p.read_text(encoding="utf-8")
        for p in sorted(examples_dir.glob("*.py"))
        if not p.name.startswith("_")
    }
    integration_sources = [
        p.read_text(encoding="utf-8")
        for p in sorted((REPO_ROOT / "tests" / "integration").rglob("test_*.py"))
    ]
    for feat, owner in features_mod.FEATURES.items():
        assert owner.table in canonical, f"Feature {feat!r} references unknown table {owner.table}"
        tbl = canonical[owner.table]
        if owner.column is not None:
            assert owner.column in tbl.__pg_columns__, (
                f"Feature {feat!r} references unknown column {owner.table}.{owner.column}"
            )
        assert any(owner.table in src for src in example_sources.values()), (
            f"Feature {feat!r} owner {owner.table} is not referenced by any example"
        )
        # Dormitory first: the owner is also exercised against PostgreSQL by an integration test.
        assert any(re.search(rf"\b{owner.table}\b", src) for src in integration_sources), (
            f"Feature {feat!r} owner {owner.table} is not used by any tests/integration test"
        )


def test_all_concrete_dormitory_tables_are_exercised_by_examples() -> None:
    """Inverse check: every concrete Dormitory table is referenced by at least one example."""
    from examples import schema

    import pgdorm as pg

    examples_dir = REPO_ROOT / "examples"
    example_sources = {
        p.name: p.read_text(encoding="utf-8")
        for p in sorted(examples_dir.glob("*.py"))
        if not p.name.startswith("_")
    }
    all_concrete = (
        *schema.ALL_TABLES,
        *schema.TEMP_TABLES,
        *schema.UNLOGGED_TABLES,
        *schema.READ_ONLY_TABLES,
    )
    direct_tables = {
        t
        for t in all_concrete
        if any(re.search(rf"\b{t.__name__}\b", src) for src in example_sources.values())
    }
    fk_referenced_type_tables = {
        (fk.ref_schema, fk.ref_table)
        for t in direct_tables
        if issubclass(t, pg.Table)
        for fk in t.__pg_resolved_fks__
    }
    for tbl in all_concrete:
        if tbl in direct_tables:
            continue
        is_used_type_table = (
            issubclass(tbl, pg.TypeTable)
            and (tbl.__pg_schema__, tbl.__pg_table__) in fk_referenced_type_tables
        )
        assert is_used_type_table, (
            f"Concrete Dormitory table {tbl.__name__} is not referenced by any examples/*.py script"
        )


def test_public_api_guard_flags_private_rust_access(tmp_path: Path) -> None:
    """Examples must never reach into private `._rust` internals."""
    tools = _load_example_module("_pgdorm_examples_tools", "_tools.py")
    (tmp_path / "bad_example.py").write_text(
        "async def run(tx) -> None:\n    await tx._rust.execute_ddl('SELECT 1')\n",
        encoding="utf-8",
    )
    errors: list[str] = tools.check_public_api_imports(examples_dir=tmp_path)
    assert any("._rust" in err for err in errors), errors
