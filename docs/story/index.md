# The Elephant Dormitory — Hub-and-Spoke Tutorial

Every chapter of **The Elephant Dormitory** is a standalone, runnable PostgreSQL program in [`examples/`](../../examples/README.md) built on one shared 4-schema Dormitory (`core`, `front_desk`, `housekeeping`, `security`). Start with the **Foundation** (Prologue + 4 core shifts), then pick whichever **Path** matches what you are shipping today.

<!-- dorm:stats -->
**40** runnable programs · **261** outputs verified on every test run · **7,026** SQL statements captured live from PostgreSQL
<!-- /dorm:stats -->

<div class="dorm-progress" data-track="story" data-chapters="30"></div>

> [!TIP]
> **💡 How progress tracking works**
>
> Reaching the bottom of any chapter ticks it off in your sidebar and upgrades your loyalty tier (`CALF` → `SILVER` → `GOLD` → `MATRIARCH`). Progress stays strictly in your browser's `localStorage` and never leaves your machine.

## Path Picker Matrix

| Track | Best for | Entry point |
| :--- | :--- | :--- |
| **Foundation** | Everyone new to `pgdorm` — explicit `core`/`front_desk` schemas, 1-RTT CRUD, `UNNEST` bulk/upsert, `TypeTable`, JSONB | [Prologue](00_prologue.md) → [Foundation](act1/index.md) |
| **Path 1 — Schema Evolution & Zero-Downtime Migrations** | Experienced PostgreSQL engineers — catalog diffing, `CONCURRENTLY` / `NOT VALID`, signed versioned migrations, expand/contract, PgBouncer lock recovery, CI drift gates, legacy adoption | [Path 1 Map](../migrations/index.md) |
| **Path 2 — Programmable Postgres** | Moving invariants into PostgreSQL — `pg.View`, `pg.MaterializedView` + `CONCURRENTLY` refresh, `@pg.function` (`BEGIN ATOMIC`, `immutable_unaccent` + GIN trigram), `pg.plpgsql` & `pg.triggers.*` | [Views, Functions & Triggers](21_programmable_postgres.md) |
| **Path 3 — Relational Modeling, Concurrency & Queues** | Rich domain models — `JOIN … USING`, `WITHOUT OVERLAPS` temporal PKs, STI/CTI inheritance, `SKIP LOCKED` & `LISTEN/NOTIFY` | [Path 3 Overview](act2/index.md) |
| **Path 4 — High-Throughput Wire, Queries & Analytics** | Scale & reporting — keyset pagination, 1-RTT pipelining, `ROLLUP`/`QUALIFY`, recursive CTEs, `pg_temp` `MERGE`, RLS behind PgBouncer, partitioning | [Path 4 Overview](act3/index.md) |
| **Path 5 — Zero-Copy Arrow, Lakehouse & Web APIs** | Analytics & APIs — Arrow/Polars, DuckDB/Parquet Reverse ETL, FastAPI `Create`/`Patch` & wire JSON, 1-RTT plan testing lab | [Path 5 Overview](act4/index.md) |
| **Epilogue** | Stitched 4-schema (`core`, `front_desk`, `housekeeping`, `security`) ERD & wrap-up | [Epilogue](epilogue.md) |

<!-- dorm:chapters all -->
## [Foundation — The First Night](act1/index.md)

*Night 1.* A spreadsheet just crashed under a mammoth. Put the hostel into PostgreSQL by dawn across explicit core and front_desk schemas.

| Ch. | Shift | What you'll get | Superpowers |
| :---: | :--- | :--- | :--- |
| 1 | [First Check-In](01_hello_dorm.md) | Insert a row and get the ID, UUIDv7, defaults and computed columns back in the same round trip. | `create_all()` `insert().returning()` `one_or_none()` |
| 2 | [Partial Updates & Guardrails](02_patch_and_returning.md) | PATCH semantics that never wipe a column by accident, and a DELETE that refuses to delete everything. | `pg.UNSET` `RETURNING OLD/NEW` `UnsafeDmlError` |
| 3 | [The 01:00 Herd](03_bulk_insert_and_upsert.md) | Insert 3 or 3,000 rows with one SQL text, one prepared statement and one round trip. | `insert_many()` `UNNEST WITH ORDINALITY` `in_any() → = ANY($1)` |
| 4 | [A Mammoth at the Kiosk](04_column_types_and_ddl.md) | Enums the database can enforce, typed JSONB, UUIDv7 and PostgreSQL virtual columns. | `TypeTable` `TypeDecorator` `uuidv7()` |

## [Path 1 — Schema Evolution & Zero-Downtime Migrations](../migrations/index.md)

*Year 2.* Diff live pg_catalog, expand online DDL with CONCURRENTLY & NOT VALID, ship signed versioned migrations, survive PgBouncer locks, and adopt legacy schemas.

| Ch. | Renovation | What you'll get | Superpowers |
| :---: | :--- | :--- | :--- |
| 0 | [The Internship](../migrations/00_internship.md) | Build the Dormitory schema from its first table, one reviewed migration per step, with a diagram of where you are after each one. | `plan_migration()` `sync_schema()` `migration_history()` |
| 1 | [Opening the Blueprints](../migrations/01_blueprints_and_sync.md) | Query pg_catalog with typed models, baseline an existing schema, sync declaratively, and catch out-of-band drift. | `baseline_schema()` `plan_migration()` `sync_schema()` |
| 2 | [Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) | Expand DDL into CONCURRENTLY and NOT VALID steps, block table rewrites and drops, and guard dependent views. | `LockMode` `HazardLevel` `UnsafeMigrationError` |
| 3 | [Signed Work Orders](../migrations/03_versioned_migrations.md) | Ship code-reviewed Python migrations with explicit renames, MD5 UUID checksums, and history-divergence guards. | `Migration` `MigrationApp` `upgrade_schema()` |
| 4 | [Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) | Split columns zero-downtime via Expand -> RunPython Backfill -> Enforce -> Contract and replay ops in memory. | `RunPython` `add_column() / set_not_null()` `Expand-Contract` |
| 5 | [Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md) | Survive lock queues, PgBouncer transaction pooling, and interrupted CONCURRENTLY indexes with self-healing recovery. | `lock_timeout / lock_retries` `MigrationLockError` `PgBouncer leases` |
| 6 | [Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md) | Evolve TypeTables lock-free, manage RLS policies and deferrable FK graphs, and introspect partitioned tables. | `SyncTypeTable` `DEFERRABLE FKs` `enable_rls() / create_policy()` |
| 7 | [The Foreman's Toolkit](../migrations/07_cli_and_ci_gates.md) | Drive migrations from the pgdorm CLI in CI/CD with --json plans, exit-code-2 drift alarms, and static ReadPool checks. | `pgdorm doctor` `plan / render / sync` `pgdorm drift (exit 2)` |
| 8 | [Buying the Building Next Door](../migrations/08_adopting_legacy_schemas.md) | Audit legacy schemas, plan a full assimilation with an AdoptionMap, and migrate in place with zero data loss. | `audit_schema()` `scaffold_from_db()` `AdoptionMap` |
| 19 | [Renovating While Open](19_online_migrations.md) | Schema changes planned into lock-friendly steps, applied while the lobby stays open. | `plan_migration()` `sync_schema()` `check_drift()` |

## Path 2 — Programmable Postgres

*Year 2 · Ops.* Views, CONCURRENTLY-refreshed materialized views, BEGIN ATOMIC SQL functions, GIN trigram expression indexes, and typed PL/pgSQL triggers.

| Ch. | Shift | What you'll get | Superpowers |
| :---: | :--- | :--- | :--- |
| 21 | [Views, Functions & Triggers](21_programmable_postgres.md) | Views, CONCURRENTLY-refreshed materialized views, typed SQL functions with GIN trigram expression indexes, and PL/pgSQL triggers. | `pg.View / MaterializedView` `@pg.function BEGIN ATOMIC` `pg.plpgsql & pg.triggers.*` |

## [Path 3 — Relational Modeling, Concurrency & Queues](act2/index.md)

*Week 2.* Group bookings, double-booked penthouses, three ways to pay and a task board at 3 AM.

| Ch. | Shift | What you'll get | Superpowers |
| :---: | :--- | :--- | :--- |
| 5 | [Group Bookings & Folios](05_joins_and_folios.md) | Joins that write themselves, refuse to be ambiguous, and load parents plus children in 2 round trips. | `JOIN … USING` `JoinLintError` `link tables` |
| 6 | [No Double Bookings](06_temporal_bookings.md) | PostgreSQL makes double bookings impossible inside the primary key itself. | `TemporalPrimaryKey` `WITHOUT OVERLAPS` `Range[date]` |
| 7 | [Payments & Chores](07_inheritance_payments_tasks.md) | Polymorphic models backed by real foreign keys instead of magic strings. | `discriminator()` `single-table inheritance` `class-table inheritance` |
| 8 | [The 3 AM Task Board](08_transactions_locks_queue.md) | A transactional work queue with no broker: PostgreSQL does the locking and the messaging. | `savepoint()` `advisory_xact_lock()` `retry_transaction()` |

## [Path 4 — High-Throughput Wire, Queries & Analytics](act3/index.md)

*Month 2-6.* Keyset pagination, 1-RTT pipelining, ROLLUP & recursive CTEs, pg_temp MERGE, RLS behind PgBouncer, and monthly partitioning.

| Ch. | Shift | What you'll get | Superpowers |
| :---: | :--- | :--- | :--- |
| 9 | [The Endless Guest List](09_keyset_pagination_plans.md) | Page 10,000 is as fast as page 1, and the planner's index choice is asserted in tests. | `pg.tuple_()` `keyset pagination` `explain()` |
| 10 | [Harbour Wi-Fi](10_pipelining_prepared_stream.md) | BEGIN, two inserts and COMMIT in a single round trip, even over terrible Wi-Fi. | `pipeline()` `currval()` `pg.prepare()` |
| 11 | [The Morning Revenue Digest](11_analytics_revenue_report.md) | Subtotals, grand totals and top-N per group without pulling a single row into Python. | `FILTER (WHERE …)` `ROLLUP` `grouping()` |
| 12 | [Mapping the Empire](12_hierarchy_regions_cte.md) | Walk a whole tree in one typed recursive query, with cycle protection built in. | `Table.alias()` `recursive_cte()` `SEARCH DEPTH FIRST` |
| 13 | [The Nightly Feed](13_staging_and_merge_import.md) | Stage a whole partner feed and MERGE it with full OLD/NEW reporting in one round trip. | `temp=True tables` `pipe.stage()` `pg.merge()` |
| 14 | [Lisbon Can't See Porto](14_multitenancy_rls.md) | Tenant isolation enforced by PostgreSQL itself, and still one round trip behind PgBouncer. | `enable_rls()` `create_policy()` `local_settings=` |
| 15 | [A Million Door Scans](15_partitioning_door_events.md) | Monthly partitions with a safety-net default, and EXPLAIN proof that old months are skipped. | `PartitionBy.range()` `create_partition()` `default partition` |

## [Path 5 — Zero-Copy Arrow, Lakehouse & Web APIs](act4/index.md)

*Launch Day.* Zero-copy Arrow/Polars, DuckDB/Parquet Reverse ETL, FastAPI Create/Patch & wire JSON, and 1-RTT plan testing.

| Ch. | Shift | What you'll get | Superpowers |
| :---: | :--- | :--- | :--- |
| 16 | [The Polar Bears Arrive](16_arrow_polars_analytics.md) | PostgreSQL to Polars and back over Arrow and binary COPY, with zero Python row objects. | `copy_from_arrow()` `on_error="ignore"` `pool.arrow()` |
| 17 | [ETL, Lakehouse & Reverse ETL](17_arrow_duckdb_lakehouse.md) | Zero-CSV ETL, Parquet archival, and Reverse ETL across PostgreSQL, Polars, and DuckDB. | `__arrow_c_stream__` `ETL / EtLT` `Reverse ETL` |
| 18 | [The Booking Desk API](18_web_api_and_telemetry.md) | FastAPI request models derived from your tables, and JSON encoded directly from wire bytes in Rust. | `pg.Create[T]` `pg.Patch[T]` `pool.json()` |
| 20 | [Moby's Test Lab](20_testing_your_app.md) | Round-trip budgets, index assertions and SQL shape checks that run in CI. | `pool.trace()` `tr.rtts` `assert_uses_index()` |
<!-- /dorm:chapters -->

And when the last shift ends, read the **[Epilogue — Sunrise Over the Tagus](epilogue.md)** — or explore **Field Notes · Design & Internals** in **Backstage**, starting with **[Field Note 1 — Unit of Work & Identity Map](field_notes_uow_and_identity_map.md)**.

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Migration Cookbook](../migrations/cookbook.md) | [Cast →](cast.md) |
<!-- /dorm:nav -->
