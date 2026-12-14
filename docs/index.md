<!-- site:skip -->
# pgdorm — The 100%-PostgreSQL Typed ORM for Python

![The Elephant Dormitory, a hostel for elephants in Lisbon, at night](assets/art/brand/cover.svg)

**pgdorm is the 100%-PostgreSQL typed ORM for Python.** One database, zero compromises: typed `__slots__` models, 1-RTT Rust binary wire pipelines, lock-safe online migrations, `O(batch)` streaming Arrow, and structural SQL AST branch coverage proven directly inside live PostgreSQL.

**[60-Second Quickstart →](guide/first-shift.md)** · [SQL Branch Coverage](guide/sql-branch-coverage.md) · [Why pgdorm?](guide/why-pgdorm.md) · [Read The Story](story/00_prologue.md) · [Renovations (Migrations)](migrations/index.md) · [Coming From Another ORM?](guide/coming-from-other-orms.md) · [API Reference](reference/index.md) · [Benchmarks](benchmarks/index.md)

!!! tip "Evaluating `pgdorm` for production?"
    Jump straight to **[House Rules & Error Fixes](guide/house-rules-and-errors.md)**, **[Field Notes](story/field_notes_uow_and_identity_map.md)**, and the **[API Reference](reference/index.md)** — or append `.md` to any page URL for clean Markdown.
<!-- /site:skip -->

## Live-verified PostgreSQL showcase

Every snippet below runs verbatim against live PostgreSQL — switch tabs to inspect nested joins, SQL branch coverage, 1-RTT pipelining, online migrations, and zero-copy Arrow.

<details class="contender" data-label="1:N .include() &amp; FastAPI" markdown="1">
<summary>1:N .include() &amp; FastAPI</summary>

1:1 joins plus 1:N &amp; M:N lateral `Select.include(...)` hydrated straight into typed Pydantic / FastAPI responses in **1 RTT** — [FastAPI Nested Endpoints](cookbook/fastapi_nested_endpoints.md).

<!-- dorm:code cookbook_fastapi_nested_endpoints#BOOKING_QUERY -->
```python title="examples/cookbook_fastapi_nested_endpoints.py · BOOKING_QUERY"
# One constant 1-RTT graph combining 1:1 joins with 1:N (`Payment`) and M:N (`Guest` via
# `BookingGuest`) `.include(...)` lateral collections without parent row multiplication.
BOOKING_QUERY = (
    pg.select(Booking)
    .join(Dormitory)
    .join(LeadGuest, via=Booking.primary_guest_id)
    .left_join(RoomAssignment)
    .left_join(Room, via=RoomAssignment.room_id)
    .include(Guest, through=BookingGuest, alias="companions", order_by=Guest.first_name.asc())
    .include(Payment, alias="payments", order_by=Payment.payment_id.asc())
    .order_by(Booking.reference_code.asc())
)
```
<!-- /dorm:code -->

<!-- dorm:code cookbook_fastapi_nested_endpoints#BookingDetail -->
```python title="examples/cookbook_fastapi_nested_endpoints.py · BookingDetail"
class BookingDetail(BaseModel):
    booking: Booking
    dormitory: Dormitory
    lead: Guest
    room: Room | None
    companions: list[Guest]
    payments: list[Payment]

    @computed_field
    @property
    def nights(self) -> int:
        assert self.booking.stay.lower is not None and self.booking.stay.upper is not None
        return (self.booking.stay.upper - self.booking.stay.lower).days
```
<!-- /dorm:code -->

</details>

<details class="contender" data-label="100% SQL Branch Coverage" markdown="1">
<summary>100% SQL Branch Coverage</summary>

Prove every `WHERE`, `CASE`, `COALESCE`, `NULLIF`, `LEFT JOIN`, and DML branch ran inside live PostgreSQL with `pytest --pgdorm-sql-cov` or built-in `--pgdorm-wirecov` — [SQL Branch Coverage](guide/sql-branch-coverage.md).

<!-- dorm:code sql_branch_coverage#merge_and_enforce_reports -->
```python title="examples/sql_branch_coverage.py · merge_and_enforce_reports" hl_lines="17 18 19 20 21 22 23 24 25 26"
async def merge_and_enforce_reports(
    read_report: SqlCoverageReport,
    write_report: SqlCoverageReport,
) -> None:
    # Merge reports across suites, round-trip JSON, and enforce a minimum SQL branch floor.
    combined = read_report.merge(write_report)
    roundtripped = SqlCoverageReport.from_json(combined.to_json())
    assert roundtripped.covered_branches == combined.covered_branches
    assert roundtripped.total_branches == combined.total_branches
    summary = combined.format_term(show_missing=True)
    assert "TOTAL:" in summary
    combined.assert_min_coverage(50.0)
    lines = summary.splitlines()
    misses = [ln.strip().split(" (", 1)[0] for ln in lines if "MISS " in ln]
    for line in (lines[0], *misses, lines[-1].rsplit(" (", 1)[0]):
        print(line)
    # => pgdorm SQL Branch Coverage
    # => MISS where_clause:filtered_out — country = $1 OR peanut_points >= $2
    # => MISS where_predicate:true — country = $1
    # => MISS where_predicate:unknown — country = $1
    # => MISS where_predicate:false — peanut_points >= $1
    # => MISS case_arm:when[0] — peanut_points >= $1
    # => MISS coalesce_arg:arg[0] — phone
    # => MISS nullif_outcome:equal — nullif(country, $1)
    # => MISS join_match:unmatched — LEFT JOIN room
    # => TOTAL: 15/23 branches (65.2%) across 5 queries
```
<!-- /dorm:code -->

</details>

<details class="contender" data-label="1-RTT Pipelined MERGE" markdown="1">
<summary>1-RTT Pipelined MERGE</summary>

Stage a partner feed in `pg_temp`, reconcile inserts and updates with `MERGE … RETURNING OLD/NEW`, and commit — **7 statements fused into 1 RTT** ([Ch. 13](story/13_staging_and_merge_import.md) · [Benchmark #7](benchmarks/staging-merge.md)).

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

</details>

<details class="contender" data-label="Zero-Downtime Migrations" markdown="1">
<summary>Zero-Downtime Migrations</summary>

Fail closed on table rewrites and destructive drops, expand safe changes via `CONCURRENTLY` + `NOT VALID`, and verify live drift — [Renovations Ch. 2](migrations/02_online_ddl_and_hazards.md).

<!-- dorm:code mig_online_ddl_and_hazards#hazard_guardrails_and_opt_ins -->
```python title="examples/mig_online_ddl_and_hazards.py · hazard_guardrails_and_opt_ins" hl_lines="8 16 29"
async def hazard_guardrails_and_opt_ins(pool: pg.Pool) -> None:
    # Volatile defaults (uuidv7) and STORED generated columns force a full table rewrite.
    try:
        await pgm.sync_schema(pool, REWRITE_TABLES, title="rewrite_blocked")
    except pgm.UnsafeMigrationError as exc:
        codes = ", ".join(sorted(h.code for h in exc.hazards))
        print(f"rewrite hazards: {codes}")
        # => rewrite hazards: stored_generated_column_rewrite, volatile_column_default_rewrite

    # Dropping out_of_service + INT4->INT8 rewrite on max_weight_kg both fail closed.
    try:
        await pgm.sync_schema(pool, DROP_TABLES, title="cleanup_blocked")
    except pgm.UnsafeMigrationError as exc:
        pairs = ", ".join(sorted({f"{h.level.name}:{h.code}" for h in exc.hazards}))
        print(f"drop+rewrite: {pairs}")
        # => drop+rewrite: DESTRUCTIVE:drop_column

    # Once reviewed for a maintenance window, explicit opt-in flags allow execution.
    rec = await pgm.sync_schema(
        pool,
        DROP_TABLES,
        title="drop_legacy_and_widen_int8",
        allow_breaking=True,
        allow_destructive=True,
    )
    assert rec is not None
    drift = await pgm.check_drift(pool, tables=DROP_TABLES)
    print(f"opted-in migration={rec.slug} in_sync={drift.in_sync}")
    # => opted-in migration=<UTC_VER>_drop_legacy_and_widen_int8 in_sync=True
```
<!-- /dorm:code -->

</details>

<details class="contender" data-label="O(batch) Streaming Arrow" markdown="1">
<summary>O(batch) Streaming Arrow</summary>

Stream parameterized queries and `COPY BINARY` directly into Polars or DuckDB via `__arrow_c_stream__` with zero Python row objects ([Ch. 16](story/16_arrow_polars_analytics.md) · [Benchmark #6](benchmarks/arrow-polars.md)).

<!-- dorm:code arrow_polars_analytics#analyze_with_polars -->
```python title="examples/arrow_polars_analytics.py · analyze_with_polars" hl_lines="22 26 27 28 39 43"
async def analyze_with_polars(pool: pg.Pool, dormitory_id: int) -> None:
    # Parameterized Extended Query -> zero-copy Arrow C Stream (__arrow_c_stream__) -> Polars.
    june_granted = (
        pg.select(DoorEvent)
        .where(
            (DoorEvent.dormitory_id == dormitory_id)
            & (DoorEvent.scanned_at >= datetime(2026, 6, 1, tzinfo=UTC))
            & DoorEvent.granted.is_true()
        )
        .order_by(DoorEvent.scanned_at.asc())
        .tag("examples.arrow_june_scans")
    )
    async with pool.trace() as tr:
        stream = await pool.arrow(june_granted)
    june_df = pl.DataFrame(stream)
    by_species = (
        june_df.group_by("species_type_id")
        .agg(pl.len().alias("scans"), pl.col("weight_kg").mean().alias("avg_kg"))
        .sort("species_type_id")
    )
    print(f"June granted scans: {june_df.height} rows in {tr.rtts} RTT")
    # => June granted scans: 3 rows in 1 RTT
    for row in by_species.iter_rows(named=True):
        name = Species(row["species_type_id"]).name.lower()
        print(f"  {name}: {row['scans']} scan(s), avg {row['avg_kg']:.1f} kg")
        # =>   savanna: 1 scan(s), avg 5410.0 kg
        # =>   forest: 1 scan(s), avg 3200.0 kg
        # =>   pygmy: 1 scan(s), avg 1860.5 kg

    # Bulk export over COPY TO STDOUT (FORMAT binary) in fixed-size RecordBatches.
    export_stream = await pool.copy_to_arrow(
        pg.select(DoorEvent).order_by(DoorEvent.scanned_at.asc()),
        batch_size=3,
    )
    print(
        f"COPY BINARY export: {export_stream.num_rows} rows across "
        f"{export_stream.num_batches} Arrow batches"
    )
    # => COPY BINARY export: 6 rows across 2 Arrow batches
    full_df = pl.DataFrame(export_stream)
    denied = full_df.filter(~pl.col("granted"))["badge_code"].to_list()
    print(f"denied badges: {denied}")
    # => denied badges: ['TRUNK-03']
```
<!-- /dorm:code -->

</details>

<!-- site:skip -->
## Why teams pick a 100%-PostgreSQL ORM

- **Tested Inside PostgreSQL (`pytest --pgdorm-sql-cov` &amp; `--pgdorm-wirecov`)**: prove every `WHERE`, `CASE WHEN`, `COALESCE`, `LEFT JOIN`, `ON CONFLICT`, and `MERGE` branch actually ran inside PostgreSQL — with `NOT NULL` 3VL pruning, `pytest-xdist` merging, and zero production overhead. **[Read the SQL Branch Coverage Guide →](guide/sql-branch-coverage.md)**
- **1-RTT Rust Binary Wire (`tx.pipeline(commit=True)` &amp; `pool.trace()`)**: fuse multi-statement transactions into single-`Sync` pipelines with constant `= ANY($1)` / `UNNEST` shapes and assert `tr.rtts == 1` in CI. **[See Ch. 10 · Harbour Wi-Fi →](story/10_pipelining_prepared_stream.md)**
- **Guardrails Before the Wire (`JoinLintError` &amp; `pool.explain()`)**: reject ambiguous or unindexed joins at compile time and verify PostgreSQL picks your index under `disable_seqscan=True`. **[Read House Rules →](guide/house-rules-and-errors.md)**
- **Online Migrations &amp; Zero-Copy Arrow (`pgdorm plan` &amp; `pool.copy_to_arrow()`)**: run lock-safe `CONCURRENTLY` + `NOT VALID` schema plans with `pgm.backfill_batches(...)`, and stream `COPY BINARY` straight into Polars or DuckDB. **[Explore Migrations →](migrations/index.md)**

## A tutorial that can't lie to you

<!-- dorm:stats -->
**49** runnable programs · **342** outputs verified on every test run · **5,309** SQL statements captured live from PostgreSQL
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
