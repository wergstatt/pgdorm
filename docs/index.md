<!-- site:skip -->
# The Elephant Dormitory

![The Elephant Dormitory, a hostel for elephants in Lisbon, at night](assets/art/brand/cover.svg)

**pgdorm is the PostgreSQL ORM that never takes a night off.** It's a typed Python ORM built for exactly one database: one-round-trip pipelines, modern PostgreSQL features on day one, a Rust wire client, and not a single string of raw SQL.

This book teaches it over one very long night shift at a hostel for elephants.

**[Start your first shift →](story/00_prologue.md)** · [Why pgdorm? (10-minute evaluation)](guide/why-pgdorm.md) · [SQL Branch Coverage](guide/sql-branch-coverage.md) · [60-Second Quickstart](guide/first-shift.md) · [Renovations (Migrations)](migrations/index.md) · [Coming from another ORM?](guide/coming-from-other-orms.md) · [API Reference](reference/index.md) · [Benchmarks](benchmarks/index.md) · [Story map](story/index.md)

!!! tip "Evaluating `pgdorm` for production?"
    Jump straight to **[House Rules & Error Fixes](guide/house-rules-and-errors.md)**, **[Field Notes](story/field_notes_uow_and_identity_map.md)**, and the **[API Reference](reference/index.md)** — or append `.md` to any page URL for clean Markdown.
<!-- /site:skip -->

## A 30-second taste

[Chapter 13](story/13_staging_and_merge_import.md), verbatim: stage a nightly partner feed in `pg_temp`, reconcile inserts and updates with `MERGE … RETURNING OLD/NEW`, and commit — **7 statements in 1 single round trip** ([Benchmark #7](benchmarks/staging-merge.md): `1 RTT` vs. `5–7 RTTs`). Highlighted lines are outputs verified live against PostgreSQL.

<!-- dorm:code staging_and_merge_import#sync_ota_feed -->
```python title="examples/staging_and_merge_import.py · sync_ota_feed" hl_lines="19 22 23"
async def sync_ota_feed(pool: pg.Pool, feed_rows: list[StageGuestFeed]) -> None:
    merge_stmt = (
        pg.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(last_name=StageGuestFeed.last_name, country=StageGuestFeed.country)
        .when_not_matched_insert(by_name=True)
        .returning(pg.merge_action(), Guest.email, pg.old(Guest.last_name), pg.new(Guest.last_name))
        .tag("examples.merge_ota_guests")
    )

    # BEGIN + CREATE TEMP (ON COMMIT DROP) + UNNEST + INDEX + ANALYZE + MERGE + COMMIT = 1 RTT!
    async with pool.trace() as tr, pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        pipe.stage(StageGuestFeed, feed_rows, index_on=(StageGuestFeed.email,), analyze=True)
        h_deltas = pipe.add(merge_stmt)

    deltas = sorted(h_deltas.all(), key=lambda r: r[1])
    print(f"merged {len(deltas)} feed rows in {tr.rtts} RTT ({tr.statement_count} stmts):")
    # => merged 2 feed rows in 1 RTT (7 stmts):
    for action, email, old_last, new_last in deltas:
        print(f"  {action} {email}: {old_last} -> {new_last}")
        # =>   UPDATE jumbo@savanna.org: Kalahari -> Kalahari-Okavango
        # =>   INSERT zuri@serengeti.org: None -> Serengeti
```
<!-- /dorm:code -->

<!-- site:skip -->
## Structural SQL AST branch coverage — a first for ORMs

**Tested inside PostgreSQL — our core differentiator.** 100% Python branch coverage still leaves your SQL blind. Because `pgdorm` forbids raw SQL and compiles every statement from a typed Rust AST, your test suite proves branches, wire round trips, and query plans directly inside live PostgreSQL:

- **Structural SQL AST Branch Coverage (`pytest --pgdorm-sql-cov`)**: prove every `WHERE`, `CASE WHEN`, `COALESCE`, `LEFT JOIN`, `ON CONFLICT`, and `MERGE` branch actually ran inside PostgreSQL — with `NOT NULL` 3VL pruning, `pytest-xdist` merging, zero production overhead, and zero impact on `pool.trace()` RTT budgets. **[Read the SQL Branch Coverage Guide →](guide/sql-branch-coverage.md)**
- **1-RTT Wire Budgets (`pool.trace()`)**: assert exact network round trips (`tr.rtts == 1`) and constant `= ANY($1)` / `UNNEST` SQL shapes in CI so N+1 regressions fail immediately. **[See Ch. 20 · Moby's Test Lab →](story/20_testing_your_app.md)**
- **Compile-Time & Live Index Proofs (`JoinLintError` + `pool.explain()`)**: reject unindexed joins before they reach the wire and verify PostgreSQL picks your index under `disable_seqscan=True`. **[Read House Rules →](guide/house-rules-and-errors.md)**
- **Zero-Mock Live Wire & Probe Transcripts (`__wire__/` & `__probes__/`)**: every chapter, output, wire statement, and SQL coverage probe executes against live PostgreSQL and diffs against snapshotted transcripts. **[Go Backstage →](backstage/index.md)**

## A tutorial that can't lie to you

<!-- dorm:stats -->
**48** runnable programs · **334** outputs verified on every test run · **4,499** SQL statements captured live from PostgreSQL
<!-- /dorm:stats -->

Every code block is pulled verbatim from a runnable script in [`examples/`](../examples/README.md). The test suite runs every script against a live PostgreSQL instance, diffs each `# =>` comment against the real output, and snapshots every SQL statement that crossed the wire. If the book and the code ever disagree, the build fails. [Backstage](backstage/index.md) shows how.

## Twenty chapters, twenty superpowers

<!-- dorm:features -->
- **[First Check-In](story/01_hello_dorm.md)**: Insert a row and get the ID, UUIDv7, defaults and computed columns back in the same round trip.
- **[Partial Updates & Guardrails](story/02_patch_and_returning.md)**: PATCH semantics that never wipe a column by accident, and a DELETE that refuses to delete everything.
- **[The 01:00 Herd](story/03_bulk_insert_and_upsert.md)**: Insert 3 or 3,000 rows with one SQL text, one prepared statement and one round trip.
- **[A Mammoth at the Kiosk](story/04_column_types_and_ddl.md)**: Enums the database can enforce, typed JSONB, UUIDv7 and PostgreSQL virtual columns.
- **[The Internship](migrations/00_internship.md)**: Build the Dormitory schema from its first table, one reviewed migration per step, with a diagram of where you are after each one.
- **[Opening the Blueprints](migrations/01_blueprints_and_sync.md)**: Query pg_catalog with typed models, baseline an existing schema, sync declaratively, and catch out-of-band drift.
- **[Knocking Down Walls Safely](migrations/02_online_ddl_and_hazards.md)**: Expand DDL into CONCURRENTLY and NOT VALID steps, block table rewrites and drops, and guard dependent views.
- **[Signed Work Orders](migrations/03_versioned_migrations.md)**: Ship code-reviewed Python migrations with explicit renames, MD5 UUID checksums, and history-divergence guards.
- **[Moving Elephants Mid-Renovation](migrations/04_backfills_expand_contract.md)**: Split columns zero-downtime via Expand -> RunPython Backfill -> Enforce -> Contract and replay ops in memory.
- **[Hard Hats, Locks & Power Cuts](migrations/05_locks_pgbouncer_recovery.md)**: Survive lock queues, PgBouncer transaction pooling, and interrupted CONCURRENTLY indexes with self-healing recovery.
- **[Wings, Policies & Living Lookups](migrations/06_advanced_pg_evolution.md)**: Evolve TypeTables lock-free, manage RLS policies and deferrable FK graphs, and introspect partitioned tables.
- **[The Foreman's Toolkit](migrations/07_cli_and_ci_gates.md)**: Drive migrations from the pgdorm CLI in CI/CD with --json plans, exit-code-2 drift alarms, and static ReadPool checks.
- **[Buying the Building Next Door](migrations/08_adopting_legacy_schemas.md)**: Audit legacy schemas, plan a full assimilation with an AdoptionMap, and migrate in place with zero data loss.
- **[Renovating While Open](story/19_online_migrations.md)**: Schema changes planned into lock-friendly steps, applied while the lobby stays open.
- **[Views, Functions & Triggers](story/21_programmable_postgres.md)**: Views, CONCURRENTLY-refreshed materialized views, typed SQL functions with GIN trigram expression indexes, and PL/pgSQL triggers.
- **[Group Bookings & Folios](story/05_joins_and_folios.md)**: Joins that write themselves, refuse to be ambiguous, and load parents plus children in 2 round trips.
- **[No Double Bookings](story/06_temporal_bookings.md)**: PostgreSQL makes double bookings impossible inside the primary key itself.
- **[Payments & Chores](story/07_inheritance_payments_tasks.md)**: Polymorphic models backed by real foreign keys instead of magic strings.
- **[The 3 AM Task Board](story/08_transactions_locks_queue.md)**: A transactional work queue with no broker: PostgreSQL does the locking and the messaging.
- **[The Endless Guest List](story/09_keyset_pagination_plans.md)**: Page 10,000 is as fast as page 1, and the planner's index choice is asserted in tests.
- **[Harbour Wi-Fi](story/10_pipelining_prepared_stream.md)**: BEGIN, two inserts and COMMIT in a single round trip, even over terrible Wi-Fi.
- **[The Morning Revenue Digest](story/11_analytics_revenue_report.md)**: Subtotals, grand totals and top-N per group without pulling a single row into Python.
- **[Mapping the Empire](story/12_hierarchy_regions_cte.md)**: Walk a whole tree in one typed recursive query, with cycle protection built in.
- **[The Nightly Feed](story/13_staging_and_merge_import.md)**: Stage a whole partner feed and MERGE it with full OLD/NEW reporting in one round trip.
- **[Lisbon Can't See Porto](story/14_multitenancy_rls.md)**: Tenant isolation enforced by PostgreSQL itself, and still one round trip behind PgBouncer.
- **[A Million Door Scans](story/15_partitioning_door_events.md)**: Monthly partitions with a safety-net default, and EXPLAIN proof that old months are skipped.
- **[The Polar Bears Arrive](story/16_arrow_polars_analytics.md)**: PostgreSQL to Polars and back over Arrow and binary COPY, with zero Python row objects.
- **[ETL, Lakehouse & Reverse ETL](story/17_arrow_duckdb_lakehouse.md)**: Zero-CSV ETL, Parquet archival, and Reverse ETL across PostgreSQL, Polars, and DuckDB.
- **[The Booking Desk API](story/18_web_api_and_telemetry.md)**: FastAPI request models derived from your tables, and JSON encoded directly from wire bytes in Rust.
- **[Moby's Test Lab](story/20_testing_your_app.md)**: Round-trip budgets, index assertions and SQL shape checks that run in CI.
<!-- /dorm:features -->

## Meet the night shift

Maya the developer, Jumbo the polite elephant, Ferris the Rust crab in the basement, and a Panda from Legacy Finance whose plans always involve a `for`-loop. [Meet the full cast →](story/cast.md)

**Ready?** It's Friday, 23:45, in Lisbon. A woolly mammoth just crashed the spreadsheet. **[Clock in →](story/00_prologue.md)**
<!-- /site:skip -->

<!-- site:skip -->
<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
|  | [Quickstart →](guide/first-shift.md) |
<!-- /dorm:nav -->
<!-- /site:skip -->
