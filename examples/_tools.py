import ast
import re
import sys
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLES_DIR = REPO_ROOT / "examples"
DOCS_DIR = REPO_ROOT / "docs"
ASSETS_DIR = DOCS_DIR / "assets"

EXAMPLE_FILE_RE = re.compile(r"^(\d{3})_([a-z][a-z0-9_]*)\.py$")
DIRECTIVE_RE = re.compile(r"\{\{\s*(code|schema|erd):\s*([^}]+?)\s*\}\}")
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

# Maps story slug -> (chapter title, relative doc link) for examples/README.md
CHAPTER_INDEX: dict[str, tuple[str, str]] = {
    "hello_dorm": ("Act I · Ch. 1 — First Night Shift (CRUD)", "../docs/story/01_hello_dorm.md"),
    "patch_and_returning": (
        "Act I · Ch. 2 — PATCH, RETURNING OLD/NEW & Guardrails",
        "../docs/story/02_patch_and_returning.md",
    ),
    "bulk_insert_and_upsert": (
        "Act I · Ch. 3 — Outfitting 20 Rooms & Herd Upserts",
        "../docs/story/03_bulk_insert_and_upsert.md",
    ),
    "column_types_and_ddl": (
        "Act I · Ch. 4 — Species, UUIDv7, Virtual Columns & JSONB",
        "../docs/story/04_column_types_and_ddl.md",
    ),
    "joins_and_folios": (
        "Act II · Ch. 5 — Herd Bookings, Links & 2-RTT Folios",
        "../docs/story/05_joins_and_folios.md",
    ),
    "temporal_bookings": (
        "Act II · Ch. 6 — No Double Bookings (WITHOUT OVERLAPS)",
        "../docs/story/06_temporal_bookings.md",
    ),
    "inheritance_payments_tasks": (
        "Act II · Ch. 7 — Payments (STI) & Staff Tasks (CTI)",
        "../docs/story/07_inheritance_payments_tasks.md",
    ),
    "transactions_locks_queue": (
        "Act II · Ch. 8 — Savepoints, SKIP LOCKED & LISTEN/NOTIFY",
        "../docs/story/08_transactions_locks_queue.md",
    ),
    "keyset_pagination_plans": (
        "Act III · Ch. 9 — Keyset Pagination & LATERAL JSONB",
        "../docs/story/09_keyset_pagination_plans.md",
    ),
    "pipelining_prepared_stream": (
        "Act III · Ch. 10 — 1-RTT Pipelines, pg.prepare() & Streaming",
        "../docs/story/10_pipelining_prepared_stream.md",
    ),
    "analytics_revenue_report": (
        "Act III · Ch. 11 — Revenue Analytics (FILTER, ROLLUP & QUALIFY)",
        "../docs/story/11_analytics_revenue_report.md",
    ),
    "hierarchy_regions_cte": (
        "Act III · Ch. 12 — Regional Trees (recursive_cte & Set Ops)",
        "../docs/story/12_hierarchy_regions_cte.md",
    ),
    "staging_and_merge_import": (
        "Act IV · Ch. 13 — Nightly Feeds (pg_temp Staging & MERGE)",
        "../docs/story/13_staging_and_merge_import.md",
    ),
    "multitenancy_rls": (
        "Act IV · Ch. 14 — Multi-Dormitory Isolation (RLS & PgBouncer)",
        "../docs/story/14_multitenancy_rls.md",
    ),
    "partitioning_door_events": (
        "Act IV · Ch. 15 — Monthly Range Partitioning & Pruning",
        "../docs/story/15_partitioning_door_events.md",
    ),
    "arrow_polars_analytics": (
        "Act IV · Ch. 16 — Polar Bears Meet the Elephants (Polars)",
        "../docs/story/16_arrow_polars_analytics.md",
    ),
    "arrow_duckdb_lakehouse": (
        "Act IV · Ch. 17 — When Ducks & Polar Bears Audit the Dorm",
        "../docs/story/17_arrow_duckdb_lakehouse.md",
    ),
    "web_api_and_telemetry": (
        "Act V · Ch. 18 — FastAPI Booking Desk & Pool Telemetry",
        "../docs/story/18_web_api_and_telemetry.md",
    ),
    "online_migrations": (
        "Act V · Ch. 19 — Zero-Downtime Online Migrations",
        "../docs/story/19_online_migrations.md",
    ),
    "testing_your_app": (
        "Act V · Ch. 20 — Testing Your App (With Moby the Whale)",
        "../docs/story/20_testing_your_app.md",
    ),
}


@dataclass(frozen=True, kw_only=True, slots=True)
class ExampleMeta:
    path: Path
    prefix_loc: int
    actual_loc: int
    slug: str
    headline: str


def count_lines(path: Path) -> int:
    text = path.read_text(encoding="utf-8")
    return len(text.splitlines())


def first_comment_headline(path: Path) -> str:
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            return stripped.lstrip("#").strip()
        break
    return path.stem


def discover_examples() -> list[ExampleMeta]:
    items: list[ExampleMeta] = []
    for path in sorted(EXAMPLES_DIR.glob("*.py")):
        match = EXAMPLE_FILE_RE.match(path.name)
        if match is None:
            continue
        items.append(
            ExampleMeta(
                path=path,
                prefix_loc=int(match.group(1)),
                actual_loc=count_lines(path),
                slug=match.group(2),
                headline=first_comment_headline(path),
            )
        )
    return items


def find_example_by_slug(slug: str) -> Path:
    matches = [ex.path for ex in discover_examples() if ex.slug == slug]
    if not matches:
        raise FileNotFoundError(f"No example script matching slug {slug!r} in {EXAMPLES_DIR}")
    if len(matches) > 1:
        raise ValueError(f"Duplicate example slug {slug!r}: {[p.name for p in matches]}")
    return matches[0]


def extract_symbol_source(path: Path, symbol: str) -> str:
    """Extract a top-level def/async def/class (including leading comment block) via AST."""
    source = path.read_text(encoding="utf-8")
    lines = source.splitlines()
    tree = ast.parse(source, filename=str(path))
    for node in tree.body:
        if (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and node.name == symbol
        ):
            start = node.lineno - 1
            if node.decorator_list:
                start = min(start, *(d.lineno - 1 for d in node.decorator_list))
            # Pull immediately adjacent leading `#` comments (stops on blank line or code).
            while start > 0 and lines[start - 1].lstrip().startswith("#"):
                start -= 1
            end = node.end_lineno or node.lineno
            return "\n".join(lines[start:end])
    raise KeyError(f"Symbol {symbol!r} not found in {path.name}")


def render_examples_readme(examples: list[ExampleMeta]) -> str:
    lines = [
        "# `pgdorm` Examples — The Elephant Dormitory",
        "",
        "Every numbered file in this folder is a standalone, runnable PostgreSQL 18 program "
        "prefixed with its **exact zero-padded line count (`<NNN>_<slug>.py`)** so the directory "
        "reads naturally from trivial CRUD up to partitioned Arrow/Polars pipelines.",
        "",
        "All examples share one canonical schema in [schema.py](./schema.py) and are woven into "
        "an illustrated narrative tutorial in [docs/story/](../docs/story/00_prologue.md).",
        "",
        "## Quickstart",
        "",
        "```bash",
        "docker run -d --name dorm-pg -e POSTGRES_PASSWORD=dorm -p 5432:5432 postgres:18",
        "export DATABASE_URL=postgresql://postgres:dorm@localhost:5432/postgres",
    ]
    first_example = examples[0].path.name if examples else "035_hello_dorm.py"
    lines.extend(
        [
            f"uv run --no-sync python examples/{first_example}",
            "```",
            "",
            "Each script drops and recreates only its own `ex_<slug>` schema and includes inline "
            "`# =>` output expectations checked live against PostgreSQL 18 by "
            "[tests/test_examples.py](../tests/test_examples.py).",
            "",
            "## Complexity Index",
            "",
            "| Lines | Script | Story Chapter | Summary |",
            "| :---: | :--- | :--- | :--- |",
        ]
    )
    for ex in sorted(examples, key=lambda e: (e.actual_loc, e.slug)):
        chapter_title, chapter_link = CHAPTER_INDEX.get(ex.slug, ("—", ""))
        chapter_cell = f"[{chapter_title}]({chapter_link})" if chapter_link else chapter_title
        lines.append(
            f"| `{ex.actual_loc:03d}` | [`{ex.path.name}`](./{ex.path.name}) "
            f"| {chapter_cell} | {ex.headline} |"
        )
    lines.extend(
        [
            "",
            "> Keep line-count prefixes and this index synced after edits with "
            "`uv run --no-sync python examples/_tools.py sync-names`.",
            "",
        ]
    )
    return "\n".join(lines)


def sync_names() -> int:
    renamed = 0
    for ex in discover_examples():
        expected_name = f"{ex.actual_loc:03d}_{ex.slug}.py"
        if ex.path.name != expected_name:
            target = ex.path.with_name(expected_name)
            ex.path.rename(target)
            print(f"renamed {ex.path.name} -> {expected_name}")
            renamed += 1
    refreshed = discover_examples()
    readme_path = EXAMPLES_DIR / "README.md"
    readme_path.write_text(render_examples_readme(refreshed), encoding="utf-8")
    print(f"updated {readme_path.relative_to(REPO_ROOT)} ({len(refreshed)} examples)")
    return renamed


def gen_erds() -> None:
    if str(EXAMPLES_DIR) not in sys.path:
        sys.path.insert(0, str(EXAMPLES_DIR))
    import pgdorm as pg
    import schema as dorm_schema

    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    targets = {
        "schema_act1.svg": dorm_schema.ACT1_TABLES,
        "schema_act2.svg": dorm_schema.ACT2_TABLES,
        "schema_act4.svg": dorm_schema.ACT4_TABLES,
        "schema_full.svg": dorm_schema.ALL_TABLES,
    }
    for filename, tables in targets.items():
        svg = pg.to_svg_erd(*tables)
        out = ASSETS_DIR / filename
        out.write_text(svg, encoding="utf-8")
        print(f"wrote {out.relative_to(REPO_ROOT)} ({len(tables)} tables)")


def _check_public_api_imports() -> list[str]:
    errors: list[str] = []
    for path in sorted(EXAMPLES_DIR.glob("*.py")):
        if path.name == "_tools.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            modules: list[str] = []
            lineno: int | None = None
            if isinstance(node, ast.ImportFrom) and node.module:
                modules.append(node.module)
                lineno = node.lineno
            elif isinstance(node, ast.Import):
                modules.extend(alias.name for alias in node.names)
                lineno = node.lineno
            for mod in modules:
                if (
                    mod == "pgdorm"
                    or mod.startswith("pgdorm.")
                    or mod == "tests"
                    or mod.startswith("tests.")
                ) and mod not in ALLOWED_PGDORM_IMPORTS:
                    errors.append(
                        f"{path.relative_to(REPO_ROOT)}:{lineno}: "
                        f"examples must import only public `pgdorm` (found `{mod}`)"
                    )
    return errors


def _check_docs_directives() -> list[str]:
    errors: list[str] = []
    if not DOCS_DIR.exists():
        return errors
    schema_path = EXAMPLES_DIR / "schema.py"
    for md_path in sorted(DOCS_DIR.rglob("*.md")):
        text = md_path.read_text(encoding="utf-8")
        for match in DIRECTIVE_RE.finditer(text):
            kind, arg = match.group(1), match.group(2).strip()
            rel = md_path.relative_to(REPO_ROOT)
            if kind == "code":
                slug, _, sym = arg.partition("#")
                try:
                    ex_path = find_example_by_slug(slug.strip())
                    if sym:
                        extract_symbol_source(ex_path, sym.strip())
                except (FileNotFoundError, KeyError, ValueError) as exc:
                    errors.append(f"{rel}: broken {{{{code: {arg}}}}} -> {exc}")
            elif kind == "schema":
                for sym in (s.strip() for s in arg.split(",") if s.strip()):
                    try:
                        extract_symbol_source(schema_path, sym)
                    except KeyError as exc:
                        errors.append(f"{rel}: broken {{{{schema: {arg}}}}} -> {exc}")
            elif kind == "erd":
                svg_path = ASSETS_DIR / f"schema_{arg}.svg"
                if not svg_path.exists():
                    errors.append(f"{rel}: missing ERD asset {svg_path.relative_to(REPO_ROOT)}")
    return errors


def check_all() -> list[str]:
    errors: list[str] = []
    examples = discover_examples()
    if not examples:
        errors.append("No <NNN>_<slug>.py example scripts found in examples/")
        return errors

    seen_slugs: set[str] = set()
    for ex in examples:
        if ex.slug in seen_slugs:
            errors.append(f"Duplicate example slug {ex.slug!r}")
        seen_slugs.add(ex.slug)
        if ex.prefix_loc != ex.actual_loc:
            errors.append(
                f"{ex.path.name}: line count is {ex.actual_loc:03d}, expected "
                f"{ex.actual_loc:03d}_{ex.slug}.py "
                "(run `uv run --no-sync python examples/_tools.py sync-names`)"
            )

    readme_path = EXAMPLES_DIR / "README.md"
    expected_readme = render_examples_readme(examples)
    if not readme_path.exists() or readme_path.read_text(encoding="utf-8") != expected_readme:
        errors.append(
            "examples/README.md is out of date "
            "(run `uv run --no-sync python examples/_tools.py sync-names`)"
        )

    errors.extend(_check_public_api_imports())
    errors.extend(_check_docs_directives())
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
        if errors:
            for err in errors:
                print(f"ERROR: {err}", file=sys.stderr)
            return 1
        print(f"OK: {len(discover_examples())} examples verified (LOC prefixes, imports, docs).")
        return 0
    print(f"Unknown command: {cmd!r} (expected: check | sync-names | gen-erds)", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
