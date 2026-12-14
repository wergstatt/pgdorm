import ast
import importlib
import sys
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from pathlib import Path

lazy import _variants
lazy import schema as dorm_schema

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLES_DIR = REPO_ROOT / "examples"
SCHEMA_PATH = EXAMPLES_DIR / "schema"
DEFAULT_GUIDE_SNIPPET_PATHS: tuple[Path, ...] = (
    REPO_ROOT / "tests/unit/docs/test_doc_guide_snippets.py",
    REPO_ROOT / "tests/integration/docs/test_doc_quickstart_and_library.py",
)
if str(REPO_ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "tools"))
if str(EXAMPLES_DIR) not in sys.path:
    sys.path.insert(0, str(EXAMPLES_DIR))

from _companions import COMPANIONS, CompanionCategory, CompanionEntry  # noqa: E402
from docsgen import lint as docs_lint  # noqa: E402
from docsgen.examples import discover_examples  # noqa: E402
from docsgen.paths import ERD_DIR  # noqa: E402
lazy import pgdorm as pg  # noqa: E402

ALLOWED_PGDORM_IMPORTS = frozenset(
    {
        "pgdorm",
        "pgdorm.model",
        "pgdorm.query",
        "pgdorm.runtime",
        "pgdorm.migrate",
        "pgdorm.typing",
        "pgdorm.testing",
    }
)
_TABLE_BASE_NAMES = frozenset(
    {
        "Table",
        "TypeTable",
        "CoreTable",
        "DeskTable",
        "OpsTable",
        "SecurityTable",
        "SecurityDeskLog",
    }
)


def _shop_erd_tables() -> tuple[pg.AnyTable, ...]:
    class RoomCategoryType(pg.TypeTable, schema="shop"):
        BUNK = 1
        POD = 2
        PRIVATE = 3

    class Dormitory(pg.Table, schema="shop"):
        dormitory_id: pg.Col[int] = pg.pk()
        email: pg.Col[str] = pg.col(unique=True)
        is_active: pg.Col[bool] = pg.col(default=True)
        created_at: pg.Col[datetime]

    class Room(pg.Table, schema="shop"):
        room_id: pg.Col[int] = pg.pk()
        dormitory_id: pg.Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
        room_category_type_id: pg.Col[RoomCategoryType]
        nightly_eur: pg.Col[Decimal] = pg.col(default=Decimal("0.00"))
        meta: pg.Col[pg.Jsonb[dict[str, str]]]

    class Amenity(pg.Table, schema="shop"):
        amenity_id: pg.Col[int] = pg.pk()
        name: pg.Col[str] = pg.col(unique=True)

    class RoomAmenity(pg.Table, schema="shop"):
        room_amenity_id: pg.Col[int] = pg.pk()
        room_id: pg.Col[int] = pg.fk(Room, on_delete=pg.enums.OnDelete.CASCADE)
        amenity_id: pg.Col[int] = pg.fk(Amenity, on_delete=pg.enums.OnDelete.CASCADE)

    return (RoomCategoryType, Dormitory, Room, Amenity, RoomAmenity)


def _load_bench_erd_tables() -> tuple[pg.AnyTable, ...] | None:
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    try:
        mod = importlib.import_module("bench.adapters.pgdorm_adapter")
    except ModuleNotFoundError:
        return None
    return getattr(mod, "BENCH_ERD_TABLES", None)


def gen_erds() -> None:
    ERD_DIR.mkdir(parents=True, exist_ok=True)
    act1_set = set(dorm_schema.ACT1_TABLES)
    act2_focus = tuple(t for t in dorm_schema.ACT2_TABLES if t not in act1_set)
    act4_tables = (*dorm_schema.ACT4_TABLES, *dorm_schema.TEMP_TABLES)
    act4_focus = tuple(t for t in act4_tables if t not in act1_set)
    renovated_names = {r.__name__ for step in _variants.RENOVATION_STEPS for r in step.replacements}
    renovated_focus = tuple(t for t in _variants.RENOVATED_TABLES if t.__name__ in renovated_names)
    full_focus = tuple(t for t in dorm_schema.ALL_TABLES if not issubclass(t, pg.TypeTable))
    targets: dict[str, tuple[Sequence[pg.AnyTable], Sequence[pg.AnyTable]]] = {
        "schema_act1.svg": (dorm_schema.ACT1_TABLES, ()),
        "schema_act2.svg": (dorm_schema.ACT2_TABLES, act2_focus),
        "schema_act4.svg": (act4_tables, act4_focus),
        "schema_full.svg": (dorm_schema.ALL_TABLES, full_focus),
        "schema_renovated.svg": (_variants.RENOVATED_TABLES, renovated_focus),
        "schema_core.svg": (dorm_schema.CORE_TABLES, ()),
        "schema_desk.svg": ((*dorm_schema.DESK_TABLES, *dorm_schema.TEMP_TABLES), ()),
        "schema_ops.svg": ((*dorm_schema.OPS_TABLES, *dorm_schema.UNLOGGED_TABLES), ()),
        "schema_security.svg": (dorm_schema.SECURITY_TABLES, ()),
        "schema_shop.svg": (_shop_erd_tables(), ()),
    }
    if (bench_tables := _load_bench_erd_tables()) is not None:
        targets["schema_bench.svg"] = (bench_tables, ())
    for filename, (tables, focus) in targets.items():
        out = ERD_DIR / filename
        out.write_text(pg.to_svg_erd(*tables, focus=focus), encoding="utf-8")
        print(f"wrote {out.relative_to(REPO_ROOT)} ({len(tables)} tables)")
    # Internship excerpts: each step's new tables in focus, their neighbours faded.
    so_far: tuple[pg.AnyTable, ...] = ()
    for n, (_, new_tables) in enumerate(dorm_schema.INTERNSHIP_STEPS, start=1):
        so_far = (*so_far, *new_tables)
        out = ERD_DIR / f"schema_intern_{n}.svg"
        out.write_text(pg.to_svg_erd(*so_far, focus=new_tables), encoding="utf-8")
        print(f"wrote {out.relative_to(REPO_ROOT)} (focus: {len(new_tables)} tables)")


def _is_table_subclass(node: ast.ClassDef) -> bool:
    return any(
        (isinstance(b, ast.Name) and b.id in _TABLE_BASE_NAMES)
        or (isinstance(b, ast.Attribute) and b.attr in _TABLE_BASE_NAMES)
        for b in node.bases
    )


def _col_call_info(value: ast.expr | None) -> tuple[str | None, set[str]]:
    if not isinstance(value, ast.Call):
        return None, set()
    fn = value.func
    name = fn.id if isinstance(fn, ast.Name) else fn.attr if isinstance(fn, ast.Attribute) else None
    return name, {kw.arg for kw in value.keywords if kw.arg is not None}


def _collect_table_columns(path: Path) -> dict[str, tuple[set[str], set[str]]]:
    paths = sorted(path.glob("*.py")) if path.is_dir() else [path]
    result: dict[str, tuple[set[str], set[str]]] = {}
    for file_path in paths:
        tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef) or not _is_table_subclass(node):
                continue
            plain: set[str] = set()
            generated: set[str] = set()
            for stmt in node.body:
                if not isinstance(stmt, ast.AnnAssign) or not isinstance(stmt.target, ast.Name):
                    continue
                call_name, kws = _col_call_info(stmt.value)
                (generated if call_name == "generated" or "generated" in kws else plain).add(
                    stmt.target.id
                )
            result[node.name] = (plain, generated)
    return result


def check_schema_dead_tables() -> list[str]:
    registered = {
        t.__pg_table__
        for t in (
            *dorm_schema.ALL_TABLES,
            *dorm_schema.TEMP_TABLES,
            *dorm_schema.UNLOGGED_TABLES,
            *dorm_schema.READ_ONLY_TABLES,
        )
    }
    return [
        f"examples/schema.py: {name} ({obj.__pg_table__!r}) is not in ALL_TABLES, TEMP_TABLES, "
        "UNLOGGED_TABLES or READ_ONLY_TABLES"
        for name, obj in vars(dorm_schema).items()
        if isinstance(obj, type)
        and issubclass(obj, pg.Table)
        and not issubclass(obj, (pg.View, pg.MaterializedView))
        and obj not in {pg.Table, pg.TypeTable}
        and (
            obj.__module__ == dorm_schema.__name__
            or obj.__module__.startswith(f"{dorm_schema.__name__}.")
        )
        and not obj.__pg_abstract__
        and obj.__pg_table__ not in registered
    ]


def check_schema_table_groups() -> list[str]:
    all_set = set(dorm_schema.ALL_TABLES)
    errors: list[str] = [
        f"examples/schema.py: {group} contains {t.__name__} not in ALL_TABLES"
        for group, tables in (
            ("ACT1_TABLES", dorm_schema.ACT1_TABLES),
            ("ACT2_TABLES", dorm_schema.ACT2_TABLES),
            ("ACT4_TABLES", dorm_schema.ACT4_TABLES),
        )
        for t in tables
        if t not in all_set
    ]
    intern_union: set[type] = set()
    for step_name, step_tables in dorm_schema.INTERNSHIP_STEPS:
        for t in step_tables:
            if t not in all_set:
                errors.append(
                    f"examples/schema.py: INTERNSHIP_STEPS[{step_name!r}] has {t.__name__} "
                    "not in ALL_TABLES"
                )
            intern_union.add(t)
    if missing := sorted(t.__name__ for t in all_set - intern_union):
        errors.append(f"examples/schema.py: INTERNSHIP_STEPS missing: {', '.join(missing)}")
    return errors


def check_example_companions(
    examples_dir: Path = EXAMPLES_DIR,
    companions: Sequence[CompanionEntry] = COMPANIONS,
) -> list[str]:
    found: set[tuple[str, str]] = set()
    for ex in discover_examples(examples_dir):
        tree = ast.parse(ex.path.read_text(encoding="utf-8"), filename=str(ex.path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef) and _is_table_subclass(node):
                found.add((ex.slug, node.name))
    errors: list[str] = []
    registered: set[tuple[str, str]] = set()
    valid_categories = set(CompanionCategory)
    for entry in companions:
        key = (entry.example_slug, entry.class_name)
        if entry.category not in valid_categories:
            errors.append(f"examples/_companions.py: invalid category for {key}")
        if key not in found:
            errors.append(
                f"examples/_companions.py: stale entry {entry.example_slug}:{entry.class_name}"
            )
        registered.add(key)
    errors.extend(
        f"examples/{slug}.py: unregistered local table {cls_name!r} "
        "(import from schema.py or register in examples/_companions.py)"
        for slug, cls_name in sorted(found - registered)
    )
    return errors


def check_guide_snippet_collisions(
    schema_path: Path = SCHEMA_PATH,
    snippet_paths: Sequence[Path] = DEFAULT_GUIDE_SNIPPET_PATHS,
) -> list[str]:
    canonical = _collect_table_columns(schema_path)
    errors: list[str] = []
    for path in snippet_paths:
        if not path.is_file():
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.ClassDef)
                and _is_table_subclass(node)
                and not node.name.startswith("_")
                and node.name in canonical
            ):
                errors.extend(_check_snippet_class(path, node, *canonical[node.name]))
    return errors


def _check_snippet_class(
    path: Path, node: ast.ClassDef, plain_cols: set[str], gen_cols: set[str]
) -> list[str]:
    errors: list[str] = []
    for stmt in node.body:
        if not isinstance(stmt, ast.AnnAssign) or not isinstance(stmt.target, ast.Name):
            continue
        col_name = stmt.target.id
        call_name, kws = _col_call_info(stmt.value)
        if call_name in {"pk", "generated"} or ({"pk", "primary_key", "generated"} & kws):
            continue
        if col_name in gen_cols:
            errors.append(
                f"{path.name}:{stmt.lineno}: {node.name}.{col_name} is declared as a plain "
                "column, contradicting its generated column in examples/schema.py"
            )
        elif col_name not in plain_cols:
            errors.append(
                f"{path.name}:{stmt.lineno}: {node.name}.{col_name} does not exist on "
                f"canonical examples/schema.py.{node.name}"
            )
    return errors


def _file_public_api_errors(path: Path) -> list[str]:
    errors: list[str] = []
    rel = path.relative_to(REPO_ROOT) if path.is_relative_to(REPO_ROOT) else path.name
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "_rust":
            errors.append(
                f"{rel}:{getattr(node, 'lineno', '?')}: "
                "examples must not access private `._rust` internals"
            )
            continue
        modules = (
            [node.module]
            if isinstance(node, ast.ImportFrom) and node.module
            else [alias.name for alias in node.names]
            if isinstance(node, ast.Import)
            else []
        )
        for mod in modules:
            internal = mod in {"pgdorm", "tests"} or mod.startswith(("pgdorm.", "tests."))
            if internal and mod not in ALLOWED_PGDORM_IMPORTS:
                errors.append(
                    f"{rel}:{getattr(node, 'lineno', '?')}: "
                    f"examples must import only public `pgdorm` (found `{mod}`)"
                )
    return errors


def check_public_api_imports(examples_dir: Path = EXAMPLES_DIR) -> list[str]:
    errors: list[str] = []
    for path in sorted(examples_dir.glob("*.py")):
        if path.name == "_tools.py":
            continue
        errors.extend(_file_public_api_errors(path))
    return errors


def check_all() -> list[str]:
    examples = discover_examples()
    if not examples:
        return ["No <slug>.py example scripts found in examples/"]
    errors: list[str] = []
    seen: set[str] = set()
    for ex in examples:
        if ex.slug in seen:
            errors.append(f"Duplicate example slug {ex.slug!r}")
        seen.add(ex.slug)
    try:
        errors.extend(check_schema_dead_tables())
        errors.extend(check_schema_table_groups())
    except ModuleNotFoundError as exc:
        if exc.name != "pgdorm":
            raise
    errors.extend(
        [
            *check_example_companions(),
            *check_guide_snippet_collisions(),
            *check_public_api_imports(),
            *docs_lint.check_all(),
        ]
    )
    return errors


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    cmd = args[0] if args else "check"
    if cmd == "gen-erds":
        gen_erds()
        return 0
    if cmd == "check":
        errors = check_all()
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        if errors:
            return 1
        print(f"OK: {len(discover_examples())} examples verified (imports, companions, book).")
        return 0
    print(f"Unknown command: {cmd!r} (expected: check | gen-erds)", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
