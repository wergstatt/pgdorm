import ast
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLES_DIR = REPO_ROOT / "examples"
if str(REPO_ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "tools"))

from docsgen import lint as docs_lint  # noqa: E402
from docsgen import sync as docs_sync  # noqa: E402
from docsgen.examples import discover_examples  # noqa: E402
from docsgen.paths import ERD_DIR  # noqa: E402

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


def sync_names() -> int:
    renamed = 0
    for ex in discover_examples():
        expected_name = f"{ex.actual_loc:03d}_{ex.slug}.py"
        if ex.path.name != expected_name:
            ex.path.rename(ex.path.with_name(expected_name))
            print(f"renamed {ex.path.name} -> {expected_name}")
            renamed += 1
    for path in docs_sync.sync():
        print(f"synced {path}")
    return renamed


def gen_erds() -> None:
    import pgdorm as pg
    import schema as dorm_schema

    ERD_DIR.mkdir(parents=True, exist_ok=True)
    targets = {
        "schema_act1.svg": dorm_schema.ACT1_TABLES,
        "schema_act2.svg": dorm_schema.ACT2_TABLES,
        "schema_act4.svg": dorm_schema.ACT4_TABLES,
        "schema_full.svg": dorm_schema.ALL_TABLES,
    }
    for filename, tables in targets.items():
        out = ERD_DIR / filename
        out.write_text(pg.to_svg_erd(*tables), encoding="utf-8")
        print(f"wrote {out.relative_to(REPO_ROOT)} ({len(tables)} tables)")
    # Internship excerpts: each step's new tables in focus, their neighbours faded.
    so_far: tuple[type[pg.Table], ...] = ()
    for n, (_, new_tables) in enumerate(dorm_schema.INTERNSHIP_STEPS, start=1):
        so_far = (*so_far, *new_tables)
        out = ERD_DIR / f"schema_intern_{n}.svg"
        out.write_text(pg.to_svg_erd(*so_far, focus=new_tables), encoding="utf-8")
        print(f"wrote {out.relative_to(REPO_ROOT)} (focus: {len(new_tables)} tables)")


def _check_public_api_imports() -> list[str]:
    errors: list[str] = []
    for path in sorted(EXAMPLES_DIR.glob("*.py")):
        if path.name == "_tools.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            modules: list[str] = []
            if isinstance(node, ast.ImportFrom) and node.module:
                modules.append(node.module)
            elif isinstance(node, ast.Import):
                modules.extend(alias.name for alias in node.names)
            for mod in modules:
                internal = mod in {"pgdorm", "tests"} or mod.startswith(("pgdorm.", "tests."))
                if internal and mod not in ALLOWED_PGDORM_IMPORTS:
                    errors.append(
                        f"{path.relative_to(REPO_ROOT)}:{getattr(node, 'lineno', '?')}: "
                        f"examples must import only public `pgdorm` (found `{mod}`)"
                    )
    return errors


def check_all() -> list[str]:
    examples = discover_examples()
    if not examples:
        return ["No <NNN>_<slug>.py example scripts found in examples/"]
    errors: list[str] = []
    seen: set[str] = set()
    for ex in examples:
        if ex.slug in seen:
            errors.append(f"Duplicate example slug {ex.slug!r}")
        seen.add(ex.slug)
        if ex.prefix_loc != ex.actual_loc:
            errors.append(
                f"{ex.path.name}: line count is {ex.actual_loc:03d}, expected "
                f"{ex.actual_loc:03d}_{ex.slug}.py "
                "(run `uv run --no-sync python examples/_tools.py sync-names`)"
            )
    errors.extend(_check_public_api_imports())
    errors.extend(docs_lint.check_all())
    return errors


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    cmd = args[0] if args else "check"
    if cmd == "sync-names":
        sync_names()
        return 0
    if cmd == "gen-erds":
        gen_erds()
        return 0
    if cmd == "check":
        errors = check_all()
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        if errors:
            return 1
        print(f"OK: {len(discover_examples())} examples verified (LOC prefixes, imports, book).")
        return 0
    print(f"Unknown command: {cmd!r} (expected: check | sync-names | gen-erds)", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
