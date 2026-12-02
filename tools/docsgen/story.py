from docsgen.assimilation_pages import ASSIMILATION_PAGES
from docsgen.benchmark_pages import BENCHMARK_PAGES
from docsgen.field_note_pages import FIELD_NOTE_PAGES
from docsgen.proving_pages import PROVING_PAGES
from docsgen.story_types import ROMAN, Act, Kind, Page, Section

__all__ = ("ROMAN", "Act", "Kind", "Page", "Section")


ACTS: tuple[Act, ...] = (
    Act(
        number=1,
        title="The First Night",
        period="Night 1",
        tagline=(
            "A spreadsheet just crashed under a mammoth. Put the hostel into PostgreSQL by dawn."
        ),
        scene="lobby",
        erd="act1",
        tech_nav="Typed CRUD, UNNEST Bulk & DDL",
    ),
    Act(
        number=2,
        title="Full House",
        period="Week 2",
        tagline=(
            "Group bookings, double-booked penthouses, three ways to pay and a task board at 3 AM."
        ),
        scene="closet",
        erd="act2",
        tech_nav="Joins, Temporal Keys & Locks",
    ),
    Act(
        number=3,
        title="The Wi-Fi Era",
        period="Month 2",
        tagline=(
            "Thousands of guests, a harbour café with flaky Wi-Fi, and Management wants reports."
        ),
        scene="cafe",
        tech_nav="Keyset, Pipelining & Analytics",
    ),
    Act(
        number=4,
        title="Expansion",
        period="Month 6",
        tagline=(
            "Porto opens, partner feeds pour in, door scanners never sleep, "
            "and analytical pipelines connect to Polars and DuckDB."
        ),
        scene="arctic",
        erd="act4",
        tech_nav="MERGE, RLS, Partitions & Arrow",
    ),
    Act(
        number=5,
        title="Going Live",
        period="Launch Day",
        tagline=(
            "A public API, a schema change at peak hour, and a test suite that keeps it all honest."
        ),
        scene="launch",
        erd="full",
        tech_nav="Web API, Migrations & Testing",
    ),
)


def _ch(
    n: int,
    path: str,
    nav: str,
    *,
    act: int,
    clock: str,
    example: str,
    difficulty: int,
    features: tuple[str, ...],
    pitch: str,
    scene: str,
    tech_nav: str = "",
    deep_dives: tuple[str, ...] = (),
    wire: bool = True,
) -> Page:
    return Page(
        path=f"story/{path}",
        title=f"Chapter {n} — {nav}",
        nav=nav,
        kind="chapter",
        section="The Story",
        act=act,
        chapter=n,
        clock=clock,
        example=example,
        difficulty=difficulty,
        features=features,
        pitch=pitch,
        scene=scene,
        deep_dives=deep_dives,
        wire=wire,
        tech_nav=tech_nav,
    )


def _act(n: int) -> Page:
    a = ACTS[n - 1]
    return Page(
        path=f"story/act{n}/index.md",
        title=f"{a.label} — {a.title}",
        nav=f"{a.label} · {a.title}",
        kind="act",
        section="The Story",
        act=n,
        clock=a.period,
        scene=a.scene,
        tech_nav=a.tech_nav,
    )


PAGES: tuple[Page, ...] = (
    Page(
        path="index.md", title="The Elephant Dormitory", nav="Welcome", kind="home", section="Home"
    ),
    Page(
        path="guide/first-shift.md",
        title="Before Your First Shift",
        nav="Before Your First Shift",
        kind="guide",
        section="Get Started",
    ),
    Page(
        path="guide/coming-from-other-orms.md",
        title="Coming From Another ORM?",
        nav="Coming From Another ORM?",
        kind="guide",
        section="Get Started",
    ),
    Page(
        path="guide/cloud-postgres.md",
        title="Cloud & Managed Postgres",
        nav="Cloud & Managed Postgres",
        kind="guide",
        section="Get Started",
    ),
    Page(
        path="story/index.md",
        title="Story Map",
        nav="Story Map",
        kind="story-map",
        section="The Story",
    ),
    Page(
        path="story/cast.md",
        title="Cast of Characters",
        nav="Cast",
        kind="ref",
        section="The Story",
    ),
    Page(
        path="story/00_prologue.md",
        title="Prologue — Night Shift Begins",
        nav="Prologue",
        kind="prologue",
        section="The Story",
        clock="Friday · 23:45",
        scene="basement",
    ),
    _act(1),
    _ch(
        1,
        "01_hello_dorm.md",
        "First Check-In",
        act=1,
        clock="Night 1 · 00:05",
        example="hello_dorm",
        difficulty=1,
        features=(
            "create_all()",
            "insert().returning()",
            "one_or_none()",
            "update().set()",
            "delete()",
        ),
        pitch=(
            "Insert a row and get the ID, UUIDv7, defaults and computed columns "
            "back in the same round trip."
        ),
        scene="lobby",
        tech_nav="INSERT RETURNING & Typed CRUD",
        deep_dives=("tests/integration/crud/test_quickstart.py",),
    ),
    _ch(
        2,
        "02_patch_and_returning.md",
        "Partial Updates & Guardrails",
        act=1,
        clock="Night 1 · 00:40",
        example="patch_and_returning",
        difficulty=2,
        features=("pg.UNSET", "RETURNING OLD/NEW", "UnsafeDmlError", "UniqueViolationError"),
        pitch=(
            "PATCH semantics that never wipe a column by accident, "
            "and a DELETE that refuses to delete everything."
        ),
        scene="lobby",
        tech_nav="Partial PATCH, UNSET & Guardrails",
        deep_dives=("tests/integration/crud/test_quickstart.py",),
    ),
    _ch(
        3,
        "03_bulk_insert_and_upsert.md",
        "The 01:00 Herd",
        act=1,
        clock="Night 1 · 01:00",
        example="bulk_insert_and_upsert",
        difficulty=2,
        features=(
            "insert_many()",
            "UNNEST WITH ORDINALITY",
            "in_any() → = ANY($1)",
            "on_conflict_do_update()",
        ),
        pitch=(
            "Insert 3 or 3,000 rows with one SQL text, one prepared statement and one round trip."
        ),
        scene="lobby",
        tech_nav="UNNEST Bulk Insert & Upsert",
        deep_dives=("tests/integration/crud/test_quickstart.py",),
    ),
    _ch(
        4,
        "04_column_types_and_ddl.md",
        "A Mammoth at the Kiosk",
        act=1,
        clock="Night 1 · 02:30",
        example="column_types_and_ddl",
        difficulty=2,
        features=(
            "TypeTable",
            "TypeDecorator",
            "uuidv7()",
            "VIRTUAL columns",
            "Jsonb[T]",
            "partial indexes",
        ),
        pitch=(
            "Enums the database can enforce, typed JSONB, UUIDv7 and PostgreSQL virtual columns."
        ),
        scene="lobby",
        tech_nav="TypeTable, JSONB, UUIDv7 & DDL",
        deep_dives=(
            "tests/integration/codecs/test_codecs.py",
            "tests/integration/features/pg18/test_pg18.py",
        ),
    ),
    _act(2),
    _ch(
        5,
        "05_joins_and_folios.md",
        "Group Bookings & Folios",
        act=2,
        clock="Week 2 · Monday 21:00",
        example="joins_and_folios",
        difficulty=3,
        features=("JOIN … USING", "JoinLintError", "link tables", "split_load()"),
        pitch=(
            "Joins that write themselves, refuse to be ambiguous, "
            "and load parents plus children in 2 round trips."
        ),
        scene="desk",
        tech_nav="FK Joins, USING & split_load()",
        deep_dives=("tests/integration/relations/links/test_links.py",),
    ),
    _ch(
        6,
        "06_temporal_bookings.md",
        "No Double Bookings",
        act=2,
        clock="Week 2 · Friday 22:10",
        example="temporal_bookings",
        difficulty=3,
        features=(
            "TemporalPrimaryKey",
            "WITHOUT OVERLAPS",
            "Range[date]",
            "ExclusionViolationError",
        ),
        pitch="PostgreSQL makes double bookings impossible inside the primary key itself.",
        scene="desk",
        tech_nav="WITHOUT OVERLAPS Temporal Keys",
        deep_dives=("tests/integration/features/pg18/test_pg18.py",),
    ),
    _ch(
        7,
        "07_inheritance_payments_tasks.md",
        "Payments & Chores",
        act=2,
        clock="Week 2 · Saturday 09:30",
        example="inheritance_payments_tasks",
        difficulty=3,
        features=(
            "discriminator()",
            "single-table inheritance",
            "class-table inheritance",
            "polymorphic loads",
        ),
        pitch="Polymorphic models backed by real foreign keys instead of magic strings.",
        scene="closet",
        tech_nav="Single- & Class-Table Inheritance",
        deep_dives=(
            "tests/integration/models/inheritance/test_inheritance.py",
            "tests/integration/models/grid/test_grid.py",
        ),
    ),
    _ch(
        8,
        "08_transactions_locks_queue.md",
        "The 3 AM Task Board",
        act=2,
        clock="Week 2 · Sunday 03:00",
        example="transactions_locks_queue",
        difficulty=4,
        features=(
            "savepoint()",
            "advisory_xact_lock()",
            "retry_transaction()",
            "SKIP LOCKED",
            "LISTEN/NOTIFY",
        ),
        pitch=(
            "A transactional work queue with no broker: "
            "PostgreSQL does the locking and the messaging."
        ),
        scene="closet",
        tech_nav="Locks, SKIP LOCKED & LISTEN/NOTIFY",
        deep_dives=("tests/integration/runtime/listen/test_listen.py",),
    ),
    _act(3),
    _ch(
        9,
        "09_keyset_pagination_plans.md",
        "The Endless Guest List",
        act=3,
        clock="Month 2 · 20:15",
        example="keyset_pagination_plans",
        difficulty=3,
        features=("pg.tuple_()", "keyset pagination", "explain()", "lateral_jsonb()"),
        pitch=(
            "Page 10,000 is as fast as page 1, and the planner's index choice is asserted in tests."
        ),
        scene="desk",
        tech_nav="Keyset Pagination & EXPLAIN Plans",
        deep_dives=(
            "tests/integration/analytics/test_keyset_and_locks.py",
            "tests/integration/plans/test_plans.py",
        ),
    ),
    _ch(
        10,
        "10_pipelining_prepared_stream.md",
        "Harbour Wi-Fi",
        act=3,
        clock="Month 2 · 07:45",
        example="pipelining_prepared_stream",
        difficulty=4,
        features=("pipeline()", "currval()", "pg.prepare()", "read_only()", "stream()"),
        pitch="BEGIN, two inserts and COMMIT in a single round trip, even over terrible Wi-Fi.",
        scene="cafe",
        tech_nav="1-RTT Pipelining & Cursor Streaming",
        deep_dives=(
            "tests/integration/runtime/pipelining/test_pipelining.py",
            "tests/integration/crud/test_readonly.py",
            "tests/integration/runtime/wire/test_wire.py",
        ),
    ),
    _ch(
        11,
        "11_analytics_revenue_report.md",
        "The Morning Revenue Digest",
        act=3,
        clock="Month 2 · 06:00",
        example="analytics_revenue_report",
        difficulty=3,
        features=("FILTER (WHERE …)", "ROLLUP", "GROUPING()", "window frames", "qualify()"),
        pitch=(
            "Subtotals, grand totals and top-N per group without pulling a single row into Python."
        ),
        scene="office",
        tech_nav="ROLLUP, Window Frames & QUALIFY",
        deep_dives=(
            "tests/integration/analytics/test_rollup_and_grouping.py",
            "tests/integration/analytics/test_windows_and_qualify.py",
        ),
    ),
    _ch(
        12,
        "12_hierarchy_regions_cte.md",
        "Mapping the Empire",
        act=3,
        clock="Month 3 · 14:00",
        example="hierarchy_regions_cte",
        difficulty=4,
        features=(
            "Table.alias()",
            "recursive_cte()",
            "SEARCH DEPTH FIRST",
            "CYCLE",
            "except_() / union_all()",
        ),
        pitch="Walk a whole tree in one typed recursive query, with cycle protection built in.",
        scene="office",
        tech_nav="Recursive CTEs, CYCLE & Set Ops",
        deep_dives=(
            "tests/integration/graph/test_recursive_cte.py",
            "tests/integration/graph/test_set_ops.py",
        ),
    ),
    _act(4),
    _ch(
        13,
        "13_staging_and_merge_import.md",
        "The Nightly Feed",
        act=4,
        clock="Month 6 · 00:00",
        example="staging_and_merge_import",
        difficulty=4,
        features=(
            "temp=True tables",
            "pipe.stage()",
            "pg.merge()",
            "merge_action()",
            "MERGE … RETURNING",
        ),
        pitch=(
            "Stage a whole partner feed and MERGE it with full OLD/NEW reporting in one round trip."
        ),
        scene="basement",
        tech_nav="pg_temp Staging & MERGE RETURNING",
        deep_dives=("tests/integration/staging/test_staging.py",),
    ),
    _ch(
        14,
        "14_multitenancy_rls.md",
        "Lisbon Can't See Porto",
        act=4,
        clock="Month 6 · 09:00",
        example="multitenancy_rls",
        difficulty=4,
        features=("enable_rls()", "create_policy()", "local_settings=", "PgBouncer-safe"),
        pitch=(
            "Tenant isolation enforced by PostgreSQL itself, "
            "and still one round trip behind PgBouncer."
        ),
        scene="office",
        tech_nav="Row-Level Security & PgBouncer",
        deep_dives=(
            "tests/integration/runtime/pipelining/test_pipelining.py",
            "tests/integration/runtime/pgbouncer/test_pgbouncer.py",
        ),
    ),
    _ch(
        15,
        "15_partitioning_door_events.md",
        "A Million Door Scans",
        act=4,
        clock="Month 6 · 00:00 on the 1st",
        example="partitioning_door_events",
        difficulty=3,
        features=(
            "PartitionBy.range()",
            "create_partition()",
            "default partition",
            "partition pruning",
        ),
        pitch=(
            "Monthly partitions with a safety-net default, "
            "and EXPLAIN proof that old months are skipped."
        ),
        scene="basement",
        tech_nav="Declarative Range Partitioning",
        deep_dives=(
            "tests/integration/models/partitioning/test_partitioning.py",
            "tests/integration/plans/test_plans.py",
        ),
    ),
    _ch(
        16,
        "16_arrow_polars_analytics.md",
        "The Polar Bears Arrive",
        act=4,
        clock="Month 6 · 07:00",
        example="arrow_polars_analytics",
        difficulty=3,
        features=("copy_from_arrow()", 'on_error="ignore"', "pool.arrow()", "copy_to_arrow()"),
        pitch=(
            "PostgreSQL to Polars and back over Arrow and binary COPY, "
            "with zero Python row objects."
        ),
        scene="arctic",
        tech_nav="Zero-Copy Arrow COPY & Polars",
        deep_dives=("tests/integration/arrow/test_arrow.py",),
    ),
    _ch(
        17,
        "17_arrow_duckdb_lakehouse.md",
        "ETL, Lakehouse & Reverse ETL",
        act=4,
        clock="Month 6 · Tuesday 10:00",
        example="arrow_duckdb_lakehouse",
        difficulty=3,
        features=("__arrow_c_stream__", "ETL / EtLT", "Reverse ETL", "DuckDB & Parquet"),
        pitch=(
            "Zero-CSV ETL, Parquet archival, and Reverse ETL across PostgreSQL, Polars, and DuckDB."
        ),
        scene="arctic",
        tech_nav="Arrow C Stream, DuckDB & Parquet",
        deep_dives=("tests/integration/arrow/test_arrow.py",),
    ),
    _act(5),
    _ch(
        18,
        "18_web_api_and_telemetry.md",
        "The Booking Desk API",
        act=5,
        clock="Launch Day · 08:00",
        example="web_api_and_telemetry",
        difficulty=2,
        features=("pg.Create[T]", "pg.Patch[T]", "pool.json()", "pool.stats()", ".tag()"),
        pitch=(
            "FastAPI request models derived from your tables, "
            "and JSON encoded directly from wire bytes in Rust."
        ),
        scene="launch",
        tech_nav="FastAPI DTOs, Wire JSON & Telemetry",
        deep_dives=(
            "tests/integration/runtime/web/test_web.py",
            "tests/integration/runtime/telemetry/test_telemetry.py",
        ),
    ),
    _ch(
        19,
        "19_online_migrations.md",
        "Renovating While Open",
        act=5,
        clock="Launch Day · 12:00",
        example="online_migrations",
        difficulty=4,
        features=(
            "plan_migration()",
            "sync_schema()",
            "check_drift()",
            "CONCURRENTLY",
            "NOT VALID",
        ),
        pitch=(
            "Schema changes planned into lock-friendly steps, applied while the lobby stays open."
        ),
        scene="launch",
        tech_nav="Lock-Safe Online Migrations",
        deep_dives=(
            "tests/integration/migrations/test_sync_lifecycle.py",
            "tests/integration/migrations/test_online_ddl_and_hazards.py",
        ),
    ),
    _ch(
        20,
        "20_testing_your_app.md",
        "Moby's Test Lab",
        act=5,
        clock="Launch Day · 18:00",
        example="testing_your_app",
        difficulty=2,
        features=("pool.trace()", "tr.rtts", "assert_uses_index()", "compile()", "to_svg_erd()"),
        pitch="Round-trip budgets, index assertions and SQL shape checks that run in CI.",
        scene="lab",
        tech_nav="1-RTT Budgets & Schema Test Isolation",
        deep_dives=("tests/integration/plans/test_plans.py", "tests/README.md"),
    ),
    Page(
        path="story/epilogue.md",
        title="Epilogue — Sunrise Over the Tagus",
        nav="Epilogue",
        kind="epilogue",
        section="The Story",
        clock="The next morning · 06:12",
        scene="lobby",
    ),
    *FIELD_NOTE_PAGES,
    Page(
        path="story/schema_reference.md",
        title="Schema Reference",
        nav="Dormitory Schema",
        kind="ref",
        section="The Story",
    ),
    *BENCHMARK_PAGES,
    *PROVING_PAGES,
    *ASSIMILATION_PAGES,
    Page(
        path="guide/glossary.md", title="Glossary", nav="Glossary", kind="ref", section="Reference"
    ),
    Page(
        path="backstage/index.md",
        title="Backstage — How This Book Is Built",
        nav="How This Book Is Built",
        kind="ref",
        section="Backstage",
    ),
    Page(
        path="backstage/architecture.md",
        title="Backstage — Architecture Map & Code Health",
        nav="Architecture & Code Health",
        kind="ref",
        section="Backstage",
    ),
)

SECTIONS: tuple[Section, ...] = (
    "Home",
    "Get Started",
    "The Story",
    "Benchmarks",
    "Proving Grounds",
    "Assimilation",
    "Reference",
    "Backstage",
)


def page_by_path(path: str) -> Page | None:
    return next((p for p in PAGES if p.path == path), None)


def neighbours(page: Page) -> tuple[Page | None, Page | None]:
    idx = PAGES.index(page)
    prev = PAGES[idx - 1] if idx > 0 else None
    nxt = PAGES[idx + 1] if idx + 1 < len(PAGES) else None
    return prev, nxt


def chapters(act: int | None = None) -> list[Page]:
    return [p for p in PAGES if p.kind == "chapter" and (act is None or p.act == act)]


def chapter_for_example(slug: str) -> Page | None:
    return next((p for p in PAGES if p.example == slug), None)
