# `pgdorm` Examples — The Elephant Dormitory

Every numbered file in this folder is a standalone, runnable PostgreSQL 18 program prefixed with its **exact zero-padded line count (`<NNN>_<slug>.py`)** so the directory reads naturally from trivial CRUD up to partitioned Arrow/Polars pipelines.

All examples share one canonical schema in [schema.py](./schema.py) and are woven into an illustrated narrative tutorial in [docs/story/](../docs/story/00_prologue.md).

## Quickstart

```bash
docker run -d --name dorm-pg -e POSTGRES_PASSWORD=dorm -p 5432:5432 postgres:18
export DATABASE_URL=postgresql://postgres:dorm@localhost:5432/postgres
uv run --no-sync python examples/075_testing_your_app.py
```

Each script drops and recreates only its own `ex_<slug>` schema and includes inline `# =>` output expectations checked live against PostgreSQL 18 by [tests/test_examples.py](../tests/test_examples.py).

## Complexity Index

| Lines | Script | Story Chapter | Summary |
| :---: | :--- | :--- | :--- |
| `075` | [`075_testing_your_app.py`](./075_testing_your_app.py) | [Act V · Ch. 20 — Testing Your App (With Moby the Whale)](../docs/story/20_testing_your_app.md) | Testing your pgdorm app: RTT budgets, EXPLAIN index assertions, SQL checks, and live ERDs. |
| `083` | [`083_hello_dorm.py`](./083_hello_dorm.py) | [Act I · Ch. 1 — First Night Shift (CRUD)](../docs/story/01_hello_dorm.md) | Open The Elephant Dormitory and run basic create, read, update, and delete queries. |
| `109` | [`109_online_migrations.py`](./109_online_migrations.py) | [Act V · Ch. 19 — Zero-Downtime Online Migrations](../docs/story/19_online_migrations.md) | Zero-downtime online schema evolution with plan_migration, hazards, sync_schema, and drift checks. |
| `113` | [`113_staging_and_merge_import.py`](./113_staging_and_merge_import.py) | [Act IV · Ch. 13 — Nightly Feeds (pg_temp Staging & MERGE)](../docs/story/13_staging_and_merge_import.md) | Ephemeral pg_temp staging (ON COMMIT DROP) fused with PG 18 MERGE ... RETURNING in 1 RTT. |
| `114` | [`114_multitenancy_rls.py`](./114_multitenancy_rls.py) | [Act IV · Ch. 14 — Multi-Dormitory Isolation (RLS & PgBouncer)](../docs/story/14_multitenancy_rls.md) | Multi-dormitory Row-Level Security (RLS) with 1-RTT transaction-scoped local_settings. |
| `114` | [`114_partitioning_door_events.py`](./114_partitioning_door_events.py) | [Act IV · Ch. 15 — Monthly Range Partitioning & Pruning](../docs/story/15_partitioning_door_events.md) | Declarative monthly range partitioning on DoorEvent with default catch-all and EXPLAIN pruning. |
| `117` | [`117_web_api_and_telemetry.py`](./117_web_api_and_telemetry.py) | [Act V · Ch. 18 — FastAPI Booking Desk & Pool Telemetry](../docs/story/18_web_api_and_telemetry.md) | FastAPI booking desk with pg.Create[T], pg.Patch[T], zero-hydration pool.json(), and pool.stats(). |
| `118` | [`118_keyset_pagination_plans.py`](./118_keyset_pagination_plans.py) | [Act III · Ch. 9 — Keyset Pagination & LATERAL JSONB](../docs/story/09_keyset_pagination_plans.md) | Row-value keyset pagination, index-verified EXPLAIN plans, and LATERAL JSONB nesting. |
| `124` | [`124_pipelining_prepared_stream.py`](./124_pipelining_prepared_stream.py) | [Act III · Ch. 10 — 1-RTT Pipelines, pg.prepare() & Streaming](../docs/story/10_pipelining_prepared_stream.md) | 1-RTT pipelines, currval, compile-once pg.prepare() (E7), ReadPool, and row streaming (E6). |
| `140` | [`140_arrow_duckdb_lakehouse.py`](./140_arrow_duckdb_lakehouse.py) | [Act IV · Ch. 17 — When Ducks & Polar Bears Audit the Dorm](../docs/story/17_arrow_duckdb_lakehouse.md) | Animal-kingdom Arrow relay: PostgreSQL (Elephant) <-> DuckDB (Duck) <-> Polars (Polar Bear). |
| `144` | [`144_transactions_locks_queue.py`](./144_transactions_locks_queue.py) | [Act II · Ch. 8 — Savepoints, SKIP LOCKED & LISTEN/NOTIFY](../docs/story/08_transactions_locks_queue.md) | Savepoints, advisory locks, serializable retries, FOR UPDATE SKIP LOCKED, and LISTEN/NOTIFY. |
| `148` | [`148_bulk_insert_and_upsert.py`](./148_bulk_insert_and_upsert.py) | [Act I · Ch. 3 — Outfitting 20 Rooms & Herd Upserts](../docs/story/03_bulk_insert_and_upsert.md) | Bulk UNNEST inserts, O(1) = ANY($1) lookups, and ON CONFLICT DO UPDATE herd syncing. |
| `156` | [`156_arrow_polars_analytics.py`](./156_arrow_polars_analytics.py) | [Act IV · Ch. 16 — Polar Bears Meet the Elephants (Polars)](../docs/story/16_arrow_polars_analytics.md) | Partitioned keycard door events streamed zero-copy between PG 18 and Polars via Arrow. |
| `157` | [`157_hierarchy_regions_cte.py`](./157_hierarchy_regions_cte.py) | [Act III · Ch. 12 — Regional Trees (recursive_cte & Set Ops)](../docs/story/12_hierarchy_regions_cte.md) | Self-referencing Region trees with recursive_cte (SEARCH/CYCLE), self-joins, and set operations. |
| `158` | [`158_column_types_and_ddl.py`](./158_column_types_and_ddl.py) | [Act I · Ch. 4 — Species, UUIDv7, Virtual Columns & JSONB](../docs/story/04_column_types_and_ddl.md) | TypeTables, TypeDecorator, UUIDv7, virtual columns, typed Jsonb[T], arrays & partial indexes. |
| `160` | [`160_patch_and_returning.py`](./160_patch_and_returning.py) | [Act I · Ch. 2 — PATCH, RETURNING OLD/NEW & Guardrails](../docs/story/02_patch_and_returning.md) | Tri-state UNSET patches, PG 18 RETURNING OLD/NEW, unsafe-DML guard, and typed constraint errors. |
| `162` | [`162_inheritance_payments_tasks.py`](./162_inheritance_payments_tasks.py) | [Act II · Ch. 7 — Payments (STI) & Staff Tasks (CTI)](../docs/story/07_inheritance_payments_tasks.md) | Single-table inheritance (Payment STI) and class-table inheritance (Task CTI) with TypeTables. |
| `169` | [`169_analytics_revenue_report.py`](./169_analytics_revenue_report.py) | [Act III · Ch. 11 — Revenue Analytics (FILTER, ROLLUP & QUALIFY)](../docs/story/11_analytics_revenue_report.md) | Revenue analytics with FILTER, ROLLUP/GROUPING, CASE, window frames, and QUALIFY. |
| `171` | [`171_temporal_bookings.py`](./171_temporal_bookings.py) | [Act II · Ch. 6 — No Double Bookings (WITHOUT OVERLAPS)](../docs/story/06_temporal_bookings.md) | PG 18 WITHOUT OVERLAPS temporal keys preventing double bookings and overlapping seasonal rates. |
| `207` | [`207_joins_and_folios.py`](./207_joins_and_folios.py) | [Act II · Ch. 5 — Herd Bookings, Links & 2-RTT Folios](../docs/story/05_joins_and_folios.md) | Auto JOIN USING, role-named ON joins, JoinLintError, M2M links, and 2-RTT split_load folios. |

> Keep line-count prefixes and this index synced after edits with `uv run --no-sync python examples/_tools.py sync-names`.
