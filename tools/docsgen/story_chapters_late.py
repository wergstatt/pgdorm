from docsgen.story_chapters_early import act_page, chapter_page
from docsgen.story_types import ChapterSpec, Page

STORY_LATE_PAGES: tuple[Page, ...] = (
    act_page(3),
    chapter_page(
        ChapterSpec(
            number=9,
            path="09_keyset_pagination_plans.md",
            nav="The Endless Guest List",
            act=3,
            clock="Month 2 · 20:15",
            example="keyset_pagination_plans",
            difficulty=3,
            features=("seek_after()", "keyset pagination", "explain()", "Select.include()"),
            pitch=(
                "Page 10,000 is as fast as page 1, and the planner's index choice is "
                "asserted in tests."
            ),
            scene="desk",
            tech_nav="Keyset & EXPLAIN Plans",
            deep_dives=(
                "tests/integration/analytics/test_keyset_and_locks.py",
                "tests/integration/plans/test_plans.py",
            ),
        )
    ),
    chapter_page(
        ChapterSpec(
            number=10,
            path="10_pipelining_prepared_stream.md",
            nav="Harbour Wi-Fi",
            act=3,
            clock="Month 2 · 07:45",
            example="pipelining_prepared_stream",
            difficulty=4,
            features=("pipeline()", "currval()", "pg.prepare()", "read_only()", "stream()"),
            pitch="BEGIN, two inserts and COMMIT in a single round trip, even over terrible Wi-Fi.",
            scene="cafe",
            tech_nav="1-RTT Pipelining & Streams",
            deep_dives=(
                "tests/integration/runtime/pipelining/test_pipelining.py",
                "tests/integration/crud/test_readonly.py",
                "tests/integration/runtime/wire/test_wire.py",
            ),
        )
    ),
    chapter_page(
        ChapterSpec(
            number=11,
            path="11_analytics_revenue_report.md",
            nav="The Morning Revenue Digest",
            act=3,
            clock="Month 2 · 06:00",
            example="analytics_revenue_report",
            difficulty=3,
            features=("FILTER (WHERE …)", "ROLLUP", "grouping()", "window frames", "qualify()"),
            pitch=(
                "Subtotals, grand totals and top-N per group without pulling a single row "
                "into Python."
            ),
            scene="office",
            tech_nav="ROLLUP, Windows & QUALIFY",
            deep_dives=(
                "tests/integration/analytics/test_rollup_and_grouping.py",
                "tests/integration/analytics/test_windows_and_qualify.py",
            ),
        )
    ),
    chapter_page(
        ChapterSpec(
            number=12,
            path="12_hierarchy_regions_cte.md",
            nav="Mapping the Empire",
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
            tech_nav="Recursive CTEs & Set Ops",
            deep_dives=(
                "tests/integration/graph/test_recursive_cte.py",
                "tests/integration/graph/test_set_ops.py",
            ),
        )
    ),
    chapter_page(
        ChapterSpec(
            number=13,
            path="13_staging_and_merge_import.md",
            nav="The Nightly Feed",
            act=3,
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
                "Stage a whole partner feed and MERGE it with full OLD/NEW reporting "
                "in one round trip."
            ),
            scene="basement",
            tech_nav="Staging & MERGE RETURNING",
            deep_dives=("tests/integration/staging/test_staging.py",),
        )
    ),
    chapter_page(
        ChapterSpec(
            number=14,
            path="14_multitenancy_rls.md",
            nav="Lisbon Can't See Porto",
            act=3,
            clock="Month 6 · 09:00",
            example="multitenancy_rls",
            difficulty=4,
            features=("enable_rls()", "create_policy()", "local_settings=", "PgBouncer-safe"),
            pitch=(
                "Tenant isolation enforced by PostgreSQL itself, "
                "and still one round trip behind PgBouncer."
            ),
            scene="office",
            tech_nav="RLS Policies & PgBouncer",
            deep_dives=(
                "tests/integration/runtime/pipelining/test_pipelining.py",
                "tests/integration/runtime/pgbouncer/test_pgbouncer.py",
            ),
        )
    ),
    chapter_page(
        ChapterSpec(
            number=15,
            path="15_partitioning_door_events.md",
            nav="A Million Door Scans",
            act=3,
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
            tech_nav="Range Partitioning",
            deep_dives=(
                "tests/integration/models/partitioning/test_partitioning.py",
                "tests/integration/plans/test_plans.py",
            ),
        )
    ),
    act_page(4),
    chapter_page(
        ChapterSpec(
            number=16,
            path="16_arrow_polars_analytics.md",
            nav="The Polar Bears Arrive",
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
            tech_nav="Zero-Copy Arrow & Polars",
            deep_dives=("tests/integration/arrow/test_arrow.py",),
        )
    ),
    chapter_page(
        ChapterSpec(
            number=17,
            path="17_arrow_duckdb_lakehouse.md",
            nav="ETL, Lakehouse & Reverse ETL",
            act=4,
            clock="Month 6 · Tuesday 10:00",
            example="arrow_duckdb_lakehouse",
            difficulty=3,
            features=("__arrow_c_stream__", "ETL / EtLT", "Reverse ETL", "DuckDB & Parquet"),
            pitch=(
                "Zero-CSV ETL, Parquet archival, and Reverse ETL across PostgreSQL, "
                "Polars, and DuckDB."
            ),
            scene="arctic",
            tech_nav="Arrow C Stream & DuckDB",
            deep_dives=("tests/integration/arrow/test_arrow.py",),
        )
    ),
    chapter_page(
        ChapterSpec(
            number=18,
            path="18_web_api_and_telemetry.md",
            nav="The Booking Desk API",
            act=4,
            clock="Launch Day · 08:00",
            example="web_api_and_telemetry",
            difficulty=2,
            features=("pg.Create[T]", "pg.Patch[T]", "pool.json()", "pool.stats()", ".tag()"),
            pitch=(
                "FastAPI request models derived from your tables, "
                "and JSON encoded directly from wire bytes in Rust."
            ),
            scene="launch",
            tech_nav="FastAPI, Wire JSON & Stats",
            deep_dives=(
                "tests/integration/runtime/web/test_web.py",
                "tests/integration/runtime/telemetry/test_telemetry.py",
            ),
        )
    ),
    chapter_page(
        ChapterSpec(
            number=19,
            path="19_online_migrations.md",
            nav="Renovating While Open",
            act=4,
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
                "Schema changes planned into lock-friendly steps, applied while the lobby "
                "stays open."
            ),
            scene="launch",
            tech_nav="Lock-Safe Online Migrations",
            deep_dives=(
                "tests/integration/migrations/test_sync_lifecycle.py",
                "tests/integration/migrations/test_online_ddl_and_hazards.py",
            ),
        )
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
)
