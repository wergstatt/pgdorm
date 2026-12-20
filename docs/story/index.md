# The Elephant Dormitory — The Story

Every chapter of **The Elephant Dormitory** is a standalone, runnable PostgreSQL program in [`examples/`](../../examples/README.md) built on one shared 4-schema Dormitory (`core`, `desk`, `ops`, `security`). Read the four acts straight through from Friday 23:45 to Launch Day — or jump into any topic directly from **Feature Guides** or the **Cookbook**.

<!-- dorm:stats -->
**49** runnable programs · **363** outputs verified on every test run · **3,024** SQL statements captured live from PostgreSQL
<!-- /dorm:stats -->

<div class="dorm-progress" data-track="story" data-chapters="17"></div>

> [!TIP]
> **💡 How progress tracking works**
>
> Reaching the bottom of any chapter ticks it off in your sidebar and upgrades your loyalty tier (`CALF` → `SILVER` → `GOLD` → `MATRIARCH`). Progress stays strictly in your browser's `localStorage` and never leaves your machine.

## Four-Act Map

| Act | Timeline | What you build | Entry point |
| :--- | :--- | :--- | :--- |
| **Prologue** | Friday · 23:45 | The spreadsheet crashes under a mammoth; meet the cast | [Prologue](00_prologue.md) |
| **Act I · The First Night** | Night 1 | Explicit `core`/`desk` schemas, 1-RTT CRUD, `pg.UNSET` PATCH, `UNNEST` bulk/upsert, `TypeTable`, `TypeDecorator`, UUIDv7 | [Act I Overview](act1/index.md) |
| **Act II · Relational Modeling, Concurrency & Queues** | Week 2 | `JOIN … USING`, `JoinLintError`, `Select.include()`, `WITHOUT OVERLAPS` temporal constraints, STI inheritance, `SKIP LOCKED` & `LISTEN/NOTIFY` | [Act II Overview](act2/index.md) |
| **Act III · High-Throughput Wire, Queries & Analytics** | Month 2–6 | Keyset pagination, 1-RTT pipelining, `ROLLUP` & window CTEs, recursive CTEs, `pg_temp` `MERGE`, RLS behind PgBouncer, monthly partitioning | [Act III Overview](act3/index.md) |
| **Act IV · Web APIs, Telemetry & Online Evolution** | Launch Day | FastAPI `Create`/`Patch` & wire JSON, pool telemetry, lock-safe online migrations | [Act IV Overview](act4/index.md) |
| **Epilogue** | Morning · 06:12 | Wrap-up, full schema reference, and where to go next | [Epilogue](epilogue.md) |

<!-- dorm:chapters all -->
## [Act I — The First Night](act1/index.md)

*Night 1.* A spreadsheet just crashed under a mammoth. Put the hostel into PostgreSQL by dawn across explicit core and desk schemas.

| Ch. | Shift | What you'll get | Superpowers |
| :---: | :--- | :--- | :--- |
| 1 | [First Check-In](01_hello_dorm.md) | Insert a row and get the ID, UUIDv7, defaults and computed columns back in the same round trip. | `create_all()` `insert().returning()` `one_or_none()` |
| 2 | [Partial Updates & Guardrails](02_patch_and_returning.md) | PATCH semantics that never wipe a column by accident, and a DELETE that refuses to delete everything. | `pg.UNSET` `RETURNING OLD/NEW` `UnsafeDmlError` |
| 3 | [The 01:00 Herd](03_bulk_insert_and_upsert.md) | Insert 3 or 3,000 rows with one SQL text, one prepared statement and one round trip. | `insert_many()` `UNNEST WITH ORDINALITY` `in_any() → = ANY($1)` |
| 4 | [A Mammoth at the Kiosk](04_column_types_and_ddl.md) | Enums the database can enforce, typed codecs, UUIDv7 public IDs and PostgreSQL virtual columns. | `TypeTable` `TypeDecorator` `public_id()` |

## [Act II — Relational Modeling, Concurrency & Queues](act2/index.md)

*Week 2.* Group bookings, double-booked penthouses, three ways to pay and a task board at 3 AM.

| Ch. | Shift | What you'll get | Superpowers |
| :---: | :--- | :--- | :--- |
| 5 | [Group Bookings & Folios](05_joins_and_folios.md) | Joins that write themselves, refuse to be ambiguous, and load parents plus children in 1 round trip. | `JOIN … USING` `JoinLintError` `link tables` |
| 6 | [No Double Bookings](06_temporal_bookings.md) | PostgreSQL forbids double bookings inside a temporal unique constraint. | `TemporalUnique` `WITHOUT OVERLAPS` `Range[date]` |
| 7 | [Payments & Chores](07_inheritance_payments_tasks.md) | Polymorphic models backed by real foreign keys instead of magic strings. | `discriminator()` `single-table inheritance` `1:1 FK composition` |
| 8 | [The 3 AM Task Board](08_transactions_locks_queue.md) | A transactional work queue with no broker: PostgreSQL does the locking and the messaging. | `savepoint()` `advisory_xact_lock()` `retry_transaction()` |

## [Act III — High-Throughput Wire, Queries & Analytics](act3/index.md)

*Month 2-6.* Keyset pagination, 1-RTT pipelining, ROLLUP & recursive CTEs, pg_temp MERGE, RLS behind PgBouncer, and monthly partitioning.

| Ch. | Shift | What you'll get | Superpowers |
| :---: | :--- | :--- | :--- |
| 9 | [The Endless Guest List](09_keyset_pagination_plans.md) | Page 10,000 is as fast as page 1, and the planner's index choice is asserted in tests. | `seek_after()` `keyset pagination` `explain()` |
| 10 | [Harbour Wi-Fi](10_pipelining_prepared_stream.md) | BEGIN, two inserts and COMMIT in a single round trip, even over terrible Wi-Fi. | `pipeline()` `currval()` `pg.prepare()` |
| 11 | [The Morning Revenue Digest](11_analytics_revenue_report.md) | Subtotals, grand totals and top-N per group without pulling a single row into Python. | `FILTER (WHERE …)` `ROLLUP` `grouping()` |
| 12 | [Mapping the Empire](12_hierarchy_regions_cte.md) | Walk a whole tree in one typed recursive query, with cycle protection built in. | `Table.alias()` `recursive_cte()` `SEARCH DEPTH FIRST` |
| 13 | [The Nightly Feed](13_staging_and_merge_import.md) | Stage a whole partner feed and MERGE it with full OLD/NEW reporting in one round trip. | `temp=OnCommit.DROP tables` `pipe.stage()` `pg.merge()` |
| 14 | [Lisbon Can't See Porto](14_multitenancy_rls.md) | Tenant isolation enforced by PostgreSQL itself, and still one round trip behind PgBouncer. | `enable_rls()` `create_policy()` `TxOptions(local_settings=...)` |
| 15 | [A Million Door Scans](15_partitioning_door_events.md) | Monthly partitions with a safety-net default, and EXPLAIN proof that old months are skipped. | `PartitionBy.range()` `create_partition()` `default partition` |

## [Act IV — Web APIs, Telemetry & Online Evolution](act4/index.md)

*Launch Day.* FastAPI Create/Patch & zero-hydration wire JSON, pool telemetry, and lock-safe online migrations.

| Ch. | Shift | What you'll get | Superpowers |
| :---: | :--- | :--- | :--- |
| 18 | [The Booking Desk API](18_web_api_and_telemetry.md) | FastAPI request models derived from your tables, and JSON encoded directly from wire bytes in Rust. | `pg.Create[T]` `pg.Patch[T]` `pool.json()` |
| 19 | [Renovating While Open](19_online_migrations.md) | Schema changes planned into lock-friendly steps, applied while the lobby stays open. | `plan_migration()` `sync_schema()` `check_drift()` |
<!-- /dorm:chapters -->

And when the last shift ends, read the **[Epilogue — Sunrise Over the Tagus](epilogue.md)** — or dive straight into **Feature Guides** for [Zero-Downtime Migrations](../migrations/index.md), [SQL Branch Coverage](../guide/sql-branch-coverage.md), and [Testing Your App](20_testing_your_app.md).

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Testing Your App](20_testing_your_app.md) | [Cast →](cast.md) |
<!-- /dorm:nav -->
