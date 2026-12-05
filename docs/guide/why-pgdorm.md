# Why pgdorm? A 10-Minute Evaluation

You are choosing an ORM, not reading a novel. This page is the short path through the Elephant Dormitory: every claim below links to a runnable example, a live wire transcript, or a test that fails the build when the claim stops being true.

## 1. One database, on purpose

pgdorm targets modern PostgreSQL only ([requirements](first-shift.md#requirements)). That buys modern features on day one, with no lowest-common-denominator layer in between: `WITHOUT OVERLAPS` temporal keys, `MERGE … RETURNING OLD/NEW`, `uuidv7()`, virtual generated columns and `NULLS NOT DISTINCT`. It also costs portability. If you need SQLite or MySQL, stop here.

- See it: [Ch. 6 · No Double Bookings](../story/06_temporal_bookings.md), [Ch. 13 · The Nightly Feed](../story/13_staging_and_merge_import.md).

## 2. Round trips you can count

Latency in a web request is mostly network round trips, not CPU. pgdorm pipelines `BEGIN`, many statements, and `COMMIT` into a single Sync wherever the data dependencies allow it. A whole schema is created in one round trip (`pool.create_all(*ALL_TABLES)`), and a staged `MERGE` import with its temp table, index, `ANALYZE` and commit is one round trip too.

Every number below comes from the SQL transcripts the test suite captures live from PostgreSQL for each chapter. Each transcript pins its round-trip count, and regenerating it may only lower that number, never silently raise it.

<!-- dorm:rtt-ledger -->
| Book | Chapter | Statements | Round trips | Schema setup RTTs | Statements/RTT |
| :--- | :--- | ---: | ---: | ---: | ---: |
| The Story | [First Check-In](../story/01_hello_dorm.md) | 25 | 7 | 1 | 3.6 |
| The Story | [Partial Updates & Guardrails](../story/02_patch_and_returning.md) | 28 | 10 | 1 | 2.8 |
| The Story | [The 01:00 Herd](../story/03_bulk_insert_and_upsert.md) | 26 | 7 | 1 | 3.7 |
| The Story | [A Mammoth at the Kiosk](../story/04_column_types_and_ddl.md) | 25 | 7 | 1 | 3.6 |
| The Story | [Group Bookings & Folios](../story/05_joins_and_folios.md) | 84 | 14 | 1 | 6.0 |
| The Story | [No Double Bookings](../story/06_temporal_bookings.md) | 80 | 13 | 1 | 6.2 |
| The Story | [Payments & Chores](../story/07_inheritance_payments_tasks.md) | 89 | 22 | 1 | 4.0 |
| The Story | [The 3 AM Task Board](../story/08_transactions_locks_queue.md) | 108 | 34 | 1 | 3.2 |
| The Story | [The Endless Guest List](../story/09_keyset_pagination_plans.md) | 29 | 10 | 1 | 2.9 |
| The Story | [Harbour Wi-Fi](../story/10_pipelining_prepared_stream.md) | 86 | 12 | 1 | 7.2 |
| The Story | [The Morning Revenue Digest](../story/11_analytics_revenue_report.md) | 77 | 10 | 1 | 7.7 |
| The Story | [Mapping the Empire](../story/12_hierarchy_regions_cte.md) | 30 | 12 | 1 | 2.5 |
| The Story | [The Nightly Feed](../story/13_staging_and_merge_import.md) | 32 | 7 | 1 | 4.6 |
| The Story | [Lisbon Can't See Porto](../story/14_multitenancy_rls.md) | 66 | 24 | 1 | 2.8 |
| The Story | [A Million Door Scans](../story/15_partitioning_door_events.md) | 53 | 19 | 1 | 2.8 |
| The Story | [The Polar Bears Arrive](../story/16_arrow_polars_analytics.md) | 42 | 8 | 1 | 5.2 |
| The Story | [ETL, Lakehouse & Reverse ETL](../story/17_arrow_duckdb_lakehouse.md) | 41 | 7 | 1 | 5.9 |
| The Story | [The Booking Desk API](../story/18_web_api_and_telemetry.md) | 45 | 20 | 1 | 2.2 |
| The Story | [Renovating While Open](../story/19_online_migrations.md) | 186 | 48 | 0 | 3.9 |
| The Story | [Moby's Test Lab](../story/20_testing_your_app.md) | 27 | 6 | 1 | 4.5 |
| Renovations | [The Internship](../migrations/00_internship.md) | 735 | 124 | 0 | 5.9 |
| Renovations | [Opening the Blueprints](../migrations/01_blueprints_and_sync.md) | 402 | 120 | 1 | 3.4 |
| Renovations | [Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) | 278 | 77 | 0 | 3.6 |
| Renovations | [Signed Work Orders](../migrations/03_versioned_migrations.md) | 91 | 27 | 0 | 3.4 |
| Renovations | [Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) | 186 | 51 | 0 | 3.6 |
| Renovations | [Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md) | 297 | 69 | 0 | 4.3 |
| Renovations | [Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md) | 271 | 65 | 0 | 4.2 |
| Renovations | [The Foreman's Toolkit](../migrations/07_cli_and_ci_gates.md) | 4 | 2 | 0 | 2.0 |
| Renovations | [Buying the Building Next Door](../migrations/08_adopting_legacy_schemas.md) | 189 | 55 | 0 | 3.4 |
<!-- /dorm:rtt-ledger -->

The renovation (migration) chapters still spend most of their round trips reading the catalog: introspecting the live schema and canonicalizing the desired one. The migration ledger costs little: a pool reads it once, each step group commits its ledger rows together with its DDL, and starting or completing a migration takes one round trip each. Catalog reads are the current optimization frontier, and the table above will show their progress release by release.

## 3. No raw SQL, and SQL you can read

There is no `execute_raw`. Queries, DDL, catalog introspection and migrations are typed Python, compiled by a Rust core into deterministic SQL: one clause per line, upper-case keywords, lower-case function calls, and one prepared statement per query shape (`= ANY($1)`, never a variable-length `IN` list).

- See it: [Field Note 6 · Search, JSONPath & DML](../story/field_notes_search_json_and_dml.md) shows full-text search, JSONPath, `LATERAL`, `QUALIFY`, percentiles, and data-modifying CTEs side by side with the SQL PostgreSQL received.

## 4. Mistakes fail at import time

Schema rules are enforced when your model class is defined, not in production:
- explicit `on_delete` on every foreign key;
- `NULLS [NOT] DISTINCT` on every nullable unique;
- foreign keys named after what they reference;
- no PostgreSQL keywords as identifiers;
- unindexed joins and full-table updates refused until you say why.

- See it: [House Rules & Error Fixes](house-rules-and-errors.md).

## 5. Migrations and existing databases

Versioned migrations are planned from your models, checked for lock hazards, and executed online (`CREATE INDEX CONCURRENTLY`, `NOT VALID` + `VALIDATE`). Existing databases written for Django, SQLAlchemy, Rails or plain SQL can be audited and assimilated onto the same models.

- See it: [Migrations Quickstart](migrations-quickstart.md), [Migration Cookbook](../migrations/cookbook.md), [Assimilation](../assimilation/index.md).

## 6. Benchmarks, with the method shown

Seven ORMs run seven workloads through a wire proxy that counts every round trip and byte. The benchmark pages show the code each contender ran.

- See it: [Benchmarks](../benchmarks/index.md).

## Where to go next

- Already know SQLAlchemy, Django or Tortoise? [Coming From Another ORM?](coming-from-other-orms.md) maps the vocabulary.
- Want the full tour? [Start your first shift](../story/00_prologue.md).
