<!-- site:skip -->
# pgdorm — Close the SQL Coverage Gap in Python

![The Elephant Dormitory, a hostel for elephants in Lisbon, at night](assets/art/brand/cover.svg)

**Database latency was never bottlenecked on Python formatting SQL strings — and 100% Python coverage stops at the database driver.** `pgdorm` is the 100%-PostgreSQL pure-Python (`py3-none-any`) antidote to "rewrite everything in Rust" ORMs, built on `psycopg` (`libpq`), `pydantic` (`pydantic-core`), and lazy-loaded `typer` CLIs: lightweight `__slots__` models, 1-RTT binary wire pipelining, server-side `JsonMode.SERVER` JSON aggregation, compile-time join guardrails, lock-safe online migrations, and live **Structural SQL AST Branch Coverage** proved directly inside PostgreSQL — with zero FFI walls, zero opaque native panics, and full free-threaded CPython readiness.

**[60-Second Quickstart →](guide/first-shift.md)** · [SQL Branch Coverage](guide/sql-branch-coverage.md) · [Benchmarks](benchmarks/index.md) · [Read The Story](story/00_prologue.md) · [Renovations (Migrations)](migrations/index.md) · [Postgres CodeGraph](guide/codegraph.md) · [Coming From Another ORM?](guide/coming-from-other-orms.md) · [API Reference](reference/index.md)

!!! tip "Evaluating `pgdorm` for production?"
    Jump straight to **[SQL Branch Coverage](guide/sql-branch-coverage.md)**, **[House Rules & Error Fixes](guide/house-rules-and-errors.md)**, and the **[API Reference](reference/index.md)** — or fetch any page's clean `.md` twin via its `<link rel="alternate" type="text/markdown">` URL (`guide/first-shift.md`, `reference/index.md`).
<!-- /site:skip -->

## Live-verified PostgreSQL showcase

<details class="contender" data-label="SQL Branch Coverage" markdown="1">
<summary>SQL Branch Coverage</summary>

100% Python coverage stops at the driver. Seed 1 VIP guest with a review and every Python line runs — yet PostgreSQL AST probes catch all 4 untested SQL branches (`pytest --pgdorm-sql-cov`) — [SQL Branch Coverage](guide/sql-branch-coverage.md).

<!-- dorm:test-code tests/integration/docs/test_doc_quickstart_and_library.py#home_sql_cov_showcase title="test_loyalty.py · pytest --pgdorm-sql-cov" -->
```python title="test_loyalty.py · pytest --pgdorm-sql-cov" hl_lines="15 18 19 20 21"
# 1 VIP with a review → 100% Python coverage, yet half the SQL never ran:
tier = pgd.case((Guest.peanut_points >= 50, pgd.lit("vip")), else_=pgd.lit("std"))
query = (
    pgd.select(Guest)
    .left_join(GuestReview)
    .columns(Guest.email, tier, pgd.coalesce(GuestReview.title, pgd.lit("none")))
    .where(Guest.peanut_points >= 10)
)

with sql_coverage() as cov:
    rows = await pool.all(query)  # [('ada@lisbon.pt', 'vip', 'Great stay')]

q = cov.report().queries[0]
print(f"SQL: {q.covered_count}/{q.total_count} ({q.coverage_pct:.0f}%)")
# => SQL: 4/8 (50%)
for b in q.missed_branches:
    print(f"  MISS {b.kind}:{b.outcome} — {b.sql_fragment}")
    # =>   MISS join_match:unmatched — LEFT JOIN guest_review
    # =>   MISS where_predicate:false — guest.peanut_points >= $1
    # =>   MISS case_arm:else — ELSE $1
    # =>   MISS coalesce_arg:arg[1] — $1
```
<!-- /dorm:test-code -->

</details>

<details class="contender" data-label="1:N .include() &amp; FastAPI" markdown="1">
<summary>1:N .include() &amp; FastAPI</summary>

1:1 joins plus 1:N &amp; M:N lateral `Select.include(...)` hydrated straight into typed Pydantic / FastAPI responses in **1 RTT** — [FastAPI Nested Endpoints](cookbook/fastapi_nested_endpoints.md).

<!-- dorm:code cookbook_fastapi_nested_endpoints#BOOKING_QUERY -->
```python title="examples/cookbook_fastapi_nested_endpoints.py · BOOKING_QUERY"
# One constant 1-RTT graph combining 1:1 joins with 1:N (`Payment`) and M:N (`Guest` via
# `BookingGuest`) `.include(...)` decorrelated collections without parent row multiplication.
BOOKING_QUERY = (
    pgd.select(Booking)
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

<details class="contender" data-label="1-RTT Pipelined MERGE" markdown="1">
<summary>1-RTT Pipelined MERGE</summary>

Stage a partner feed in `pg_temp`, reconcile inserts and updates with `MERGE … RETURNING OLD/NEW`, and commit — **7 statements fused into 1 RTT** ([Ch. 13](story/13_staging_and_merge_import.md) · [Workload 12](benchmarks/staging-merge.md)).

<!-- dorm:code staging_and_merge_import#sync_ota_feed -->
```python title="examples/staging_and_merge_import.py · sync_ota_feed" hl_lines="25 28 29"
async def sync_ota_feed(pool: pgd.Pool, feed_rows: list[StageGuestFeed]) -> None:
    merge_stmt = (
        pgd.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(last_name=StageGuestFeed.last_name, country=StageGuestFeed.country)
        .when_not_matched_insert(by_name=True)
        .returning(
            pgd.merge_action(), Guest.email, pgd.old(Guest.last_name), pgd.new(Guest.last_name)
        )
        .tag("examples.merge_ota_guests")
    )

    # BEGIN + CREATE TEMP (ON COMMIT DROP) + UNNEST + INDEX + ANALYZE + MERGE + COMMIT = 1 RTT!
    async with pool.trace() as tr, pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        pipe.stage(
            StageGuestFeed,
            feed_rows,
            pgd.StageOptions(index_on=(StageGuestFeed.email,), analyze=True),
        )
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

<details class="contender" data-label="Lock-Safe Migrations" markdown="1">
<summary>Lock-Safe Migrations</summary>

Fail closed on table rewrites and destructive drops, expand safe changes via `CONCURRENTLY` + `NOT VALID`, and verify live drift — [Renovations Ch. 2](migrations/02_online_ddl_and_hazards.md).

<!-- dorm:code mig_online_ddl_and_hazards#hazard_guardrails_and_opt_ins -->
```python title="examples/mig_online_ddl_and_hazards.py · hazard_guardrails_and_opt_ins" hl_lines="8 16 28"
async def hazard_guardrails_and_opt_ins(pool: pgd.Pool) -> None:
    # Volatile defaults (uuidv7) and STORED generated columns force a full table rewrite.
    try:
        await pgdm.sync_schema(pool, REWRITE_TABLES, title="rewrite_blocked")
    except pgdm.UnsafeMigrationError as exc:
        codes = ", ".join(sorted(h.code for h in exc.hazards))
        print(f"rewrite hazards: {codes}")
        # => rewrite hazards: stored_generated_column_rewrite, volatile_column_default_rewrite

    # Dropping out_of_service + INT4->INT8 rewrite on max_weight_kg both fail closed.
    try:
        await pgdm.sync_schema(pool, DROP_TABLES, title="cleanup_blocked")
    except pgdm.UnsafeMigrationError as exc:
        pairs = ", ".join(sorted({f"{h.level.name}:{h.code}" for h in exc.hazards}))
        print(f"drop+rewrite: {pairs}")
        # => drop+rewrite: DESTRUCTIVE:drop_column

    # Once reviewed for a maintenance window, explicit opt-in flags allow execution.
    rec = await pgdm.sync_schema(
        pool,
        DROP_TABLES,
        title="drop_legacy_and_widen_int8",
        policy=pgdm.MigrationPolicy(allow_breaking=True, allow_destructive=True),
    )
    assert rec is not None
    drift = await pgdm.check_drift(pool, tables=DROP_TABLES)
    print(f"opted-in migration={rec.slug} in_sync={drift.in_sync}")
    # => opted-in migration=<UTC_VER>_drop_legacy_and_widen_int8 in_sync=True
```
<!-- /dorm:code -->

</details>

<!-- site:skip -->
## Four pillars built around PostgreSQL

- **Close the SQL Coverage Gap (`pytest --pgdorm-sql-cov`)**: prove every `WHERE`, `CASE WHEN`, `COALESCE`, `LEFT JOIN`, `ON CONFLICT`, and `MERGE` branch actually ran inside PostgreSQL — with `NOT NULL` 3VL pruning, `pytest-xdist` merging, and zero production overhead. **[Read the SQL Branch Coverage Guide →](guide/sql-branch-coverage.md)**
- **1-RTT Binary Wire (`tx.pipeline(commit=True)`, `pool.json()` &amp; `pool.trace()`)**: fix the wire and relational model instead of hiding chatty queries behind an FFI wall — fuse multi-statement transactions into single-`Sync` `psycopg` pipelines with O(1) `= ANY($1)` / `UNNEST` shapes, aggregate JSON directly in PostgreSQL (`JsonMode.SERVER` default), and assert `tr.rtts == 1` in CI. **[See Benchmarks →](benchmarks/index.md)** · **[Ch. 10 · Harbour Wi-Fi →](story/10_pipelining_prepared_stream.md)**
- **Guardrails Before the Wire (`JoinLintError` &amp; `pool.explain()`)**: reject ambiguous or unindexed joins at compile time with zero raw SQL strings, and verify PostgreSQL picks your index under `disable_seqscan=True`. **[Read House Rules →](guide/house-rules-and-errors.md)**
- **Lock-Safe Online Migrations (`pgdorm plan` &amp; `pgdm.check_drift()`)**: plan `CONCURRENTLY` + `NOT VALID` DDL, fail closed on table rewrites and destructive drops, run 1-RTT CTE backfills, and detect live `pg_catalog` drift. **[Explore Migrations →](migrations/index.md)**

## A tutorial that can't lie to you

<!-- dorm:stats -->
**50** runnable programs · **374** outputs verified on every test run · **2,936** SQL statements captured live from PostgreSQL
<!-- /dorm:stats -->

Every code block is pulled verbatim from a runnable script in [`examples/`](../examples/README.md) or the live integration suite. Every `# =>` output is diffed against live PostgreSQL, and every SQL statement crossing the wire is snapshotted. If the book and the code ever disagree, the build fails. [Backstage](backstage/index.md) shows how.

## Seventeen chapters, seventeen superpowers

<!-- dorm:features -->
- **[First Check-In](story/01_hello_dorm.md)**: Insert a row and get the ID, UUIDv7, defaults and computed columns back in the same round trip.
- **[Partial Updates & Guardrails](story/02_patch_and_returning.md)**: PATCH semantics that never wipe a column by accident, and a DELETE that refuses to delete everything.
- **[The 01:00 Herd](story/03_bulk_insert_and_upsert.md)**: Insert 3 or 3,000 rows with one SQL text, one prepared statement and one round trip.
- **[A Mammoth at the Kiosk](story/04_column_types_and_ddl.md)**: Enums the database can enforce, typed codecs, UUIDv7 public IDs and PostgreSQL virtual columns.
- **[Group Bookings & Folios](story/05_joins_and_folios.md)**: Joins that write themselves, refuse to be ambiguous, and load parents plus children in 1 round trip.
- **[No Double Bookings](story/06_temporal_bookings.md)**: PostgreSQL forbids double bookings inside a temporal unique constraint.
- **[Payments & Chores](story/07_inheritance_payments_tasks.md)**: Polymorphic models backed by real foreign keys instead of magic strings.
- **[The 3 AM Task Board](story/08_transactions_locks_queue.md)**: A transactional work queue with no broker: PostgreSQL does the locking and the messaging.
- **[The Endless Guest List](story/09_keyset_pagination_plans.md)**: Page 10,000 is as fast as page 1, and the planner's index choice is asserted in tests.
- **[Harbour Wi-Fi](story/10_pipelining_prepared_stream.md)**: BEGIN, two inserts and COMMIT in a single round trip, even over terrible Wi-Fi.
- **[The Morning Revenue Digest](story/11_analytics_revenue_report.md)**: Subtotals, grand totals and top-N per group without pulling a single row into Python.
- **[Mapping the Empire](story/12_hierarchy_regions_cte.md)**: Walk a whole tree in one typed recursive query, with cycle protection built in.
- **[The Nightly Feed](story/13_staging_and_merge_import.md)**: Stage a whole partner feed and MERGE it with full OLD/NEW reporting in one round trip.
- **[Lisbon Can't See Porto](story/14_multitenancy_rls.md)**: Tenant isolation enforced by PostgreSQL itself, and still one round trip behind PgBouncer.
- **[A Million Door Scans](story/15_partitioning_door_events.md)**: Monthly partitions with a safety-net default, and EXPLAIN proof that old months are skipped.
- **[The Booking Desk API](story/18_web_api_and_telemetry.md)**: FastAPI request models derived from your tables, and JSON aggregated directly by PostgreSQL in 1 RTT.
- **[Renovating While Open](story/19_online_migrations.md)**: Schema changes planned into lock-friendly steps, applied while the lobby stays open.
<!-- /dorm:features -->

## Learn by building: The Elephant Dormitory

Prefer a hands-on narrative tour? **[The Elephant Dormitory](story/00_prologue.md)** walks through every PostgreSQL superpower as runnable Python scripts verified live against PostgreSQL — complete with [cast and story comics](story/cast.md). Or jump straight to the **[60-Second Quickstart →](guide/first-shift.md)**.
<!-- /site:skip -->

<!-- site:skip -->
<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
|  |  |
<!-- /dorm:nav -->
<!-- /site:skip -->
