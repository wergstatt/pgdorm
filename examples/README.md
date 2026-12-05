# `pgdorm` Examples — The Elephant Dormitory

Every numbered file in this folder is a standalone, runnable PostgreSQL program, prefixed with its **exact zero-padded line count (`<NNN>_<slug>.py`)** so the folder reads naturally from trivial CRUD up to partitioned Arrow/Polars pipelines.

Examples share the canonical Dormitory schema in [schema.py](./schema.py) — with explicitly registered companion tables (migration states, legacy schemas, counter-examples) tracked in [_companions.py](./_companions.py) — and each one is a chapter of the illustrated tutorial, [The Elephant Dormitory](../docs/index.md).

## Quickstart

```bash
docker run -d --name dorm-pg -e POSTGRES_PASSWORD=dorm -p 5432:5432 postgres:18
export DATABASE_URL=postgresql://postgres:dorm@localhost:5432/postgres
uv run --no-sync python examples/101_hello_dorm.py
```

Stock PostgreSQL needs zero extensions for `pgdorm` or Chapter 1. To run the optional temporal-keys chapters (Act II) and Row-Level Security chapter (Ch. 14) too, enable `btree_gist` and create the demo role once: `docker exec -i dorm-pg psql -U postgres -c "CREATE EXTENSION IF NOT EXISTS btree_gist;" -c "CREATE ROLE pgdorm_rls_user NOLOGIN NOBYPASSRLS;"`.

Each script drops and recreates only its own `ex_<slug>` schema. Inline `# =>` comments are checked against live PostgreSQL output by [tests/docs/test_examples.py](../tests/docs/test_examples.py), and every SQL statement a script sends is snapshotted in [`__wire__/`](./__wire__/).

## Complexity Index

| Lines | Script | Story Chapter | Summary |
| :---: | :--- | :--- | :--- |
| `078` | [`078_testing_your_app.py`](./078_testing_your_app.py) | [Ch. 20 — Moby's Test Lab](../docs/story/20_testing_your_app.md) | Testing your pgdorm app: RTT budgets, EXPLAIN index assertions, SQL checks, and live ERDs. |
| `080` | [`080_staging_and_merge_import.py`](./080_staging_and_merge_import.py) | [Ch. 13 — The Nightly Feed](../docs/story/13_staging_and_merge_import.md) | Ephemeral pg_temp staging (ON COMMIT DROP) fused with MERGE ... RETURNING in 1 RTT. |
| `085` | [`085_mig_internship.py`](./085_mig_internship.py) | [Path 1 Ch. 0 — The Internship](../docs/migrations/00_internship.md) | The Internship: grow the Elephant Dormitory schema from its first table, one migration per step. |
| `097` | [`097_mig_cli_and_ci_gates.py`](./097_mig_cli_and_ci_gates.py) | [Path 1 Ch. 7 — The Foreman's Toolkit](../docs/migrations/07_cli_and_ci_gates.md) | Operational pgdorm CLI & CI gates: doctor, plan, render, sync, status, history, drift & --json. |
| `101` | [`101_hello_dorm.py`](./101_hello_dorm.py) | [Ch. 1 — First Check-In](../docs/story/01_hello_dorm.md) | Open The Elephant Dormitory and run basic create, read, update, and delete queries. |
| `117` | [`117_schema_guardrails.py`](./117_schema_guardrails.py) | [Field Notes · Design & Internals · 7 · Schema Guardrails & UniqueNulls](../docs/story/field_notes_schema_guardrails.md) | Field Note 7: Schema guardrails — topological DDL, on_delete, multi-role FKs, UniqueNulls. |
| `121` | [`121_keyset_pagination_plans.py`](./121_keyset_pagination_plans.py) | [Ch. 9 — The Endless Guest List](../docs/story/09_keyset_pagination_plans.md) | Row-value keyset pagination, index-verified EXPLAIN plans, and LATERAL JSONB nesting. |
| `124` | [`124_pipelining_prepared_stream.py`](./124_pipelining_prepared_stream.py) | [Ch. 10 — Harbour Wi-Fi](../docs/story/10_pipelining_prepared_stream.md) | 1-RTT pipelines, currval, compile-once pg.prepare() (E7), ReadPool, and row streaming (E6). |
| `132` | [`132_online_migrations.py`](./132_online_migrations.py) | [Path 1 Ch. 19 — Renovating While Open](../docs/story/19_online_migrations.md) | Zero-downtime online schema evolution with plan_migration, hazards, sync_schema, and drift checks. |
| `135` | [`135_web_api_and_telemetry.py`](./135_web_api_and_telemetry.py) | [Ch. 18 — The Booking Desk API](../docs/story/18_web_api_and_telemetry.md) | FastAPI booking desk with pg.Create[T], pg.Patch[T], zero-hydration pool.json(), and pool.stats(). |
| `144` | [`144_prepared_queries.py`](./144_prepared_queries.py) | [Production Guides · Prepared Queries](../docs/guide/prepared-queries.md) | Compile-once pg.prepare(), typed pg.param(), prepared DML pipelines, and ReadPool safety. |
| `149` | [`149_mig_advanced_pg_evolution.py`](./149_mig_advanced_pg_evolution.py) | [Path 1 Ch. 6 — Wings, Policies & Living Lookups](../docs/migrations/06_advanced_pg_evolution.md) | Advanced PG evolution: SyncTypeTable, self-FK, RLS policies, partitions & extensions. |
| `155` | [`155_column_types_and_ddl.py`](./155_column_types_and_ddl.py) | [Ch. 4 — A Mammoth at the Kiosk](../docs/story/04_column_types_and_ddl.md) | TypeTables, TypeDecorator, UUIDv7, virtual columns, typed Jsonb[T], arrays & partial indexes. |
| `155` | [`155_semi_and_anti_joins.py`](./155_semi_and_anti_joins.py) | [Field Notes · Design & Internals · 8 · Semi-Joins & Anti-Joins](../docs/story/field_notes_semi_and_anti_joins.md) | Field Note 8: Semi-joins & anti-joins — zero row duplication and NULL-safe exclusion. |
| `156` | [`156_assimilating_legacy_hostel.py`](./156_assimilating_legacy_hostel.py) | [Field Notes · Design & Internals · 4 · Legacy Assimilation](../docs/story/field_notes_legacy_assimilation.md) | Legacy assimilation: audit_schema, scaffold_from_db, Online Plan, DISTINCT ON & PostgresError. |
| `157` | [`157_arrow_duckdb_lakehouse.py`](./157_arrow_duckdb_lakehouse.py) | [Ch. 17 — ETL, Lakehouse & Reverse ETL](../docs/story/17_arrow_duckdb_lakehouse.md) | ETL, Lakehouse & Reverse ETL: PostgreSQL <-> Polars <-> DuckDB <-> Parquet over Arrow. |
| `157` | [`157_hierarchy_regions_cte.py`](./157_hierarchy_regions_cte.py) | [Ch. 12 — Mapping the Empire](../docs/story/12_hierarchy_regions_cte.md) | Self-referencing Region trees with recursive_cte (SEARCH/CYCLE), self-joins, and set operations. |
| `158` | [`158_patch_and_returning.py`](./158_patch_and_returning.py) | [Ch. 2 — Partial Updates & Guardrails](../docs/story/02_patch_and_returning.md) | Tri-state UNSET patches, RETURNING OLD/NEW, unsafe-DML guard, and typed constraint errors. |
| `160` | [`160_bulk_insert_and_upsert.py`](./160_bulk_insert_and_upsert.py) | [Ch. 3 — The 01:00 Herd](../docs/story/03_bulk_insert_and_upsert.md) | Bulk UNNEST inserts, O(1) = ANY($1) lookups, and ON CONFLICT DO UPDATE herd syncing. |
| `166` | [`166_mig_versioned_migrations.py`](./166_mig_versioned_migrations.py) | [Path 1 Ch. 3 — Signed Work Orders](../docs/migrations/03_versioned_migrations.md) | Versioned migrations: Migration, MigrationApp, render_python_migration, renames & checksums. |
| `168` | [`168_arrow_polars_analytics.py`](./168_arrow_polars_analytics.py) | [Ch. 16 — The Polar Bears Arrive](../docs/story/16_arrow_polars_analytics.md) | Partitioned keycard door events streamed zero-copy between PostgreSQL and Polars via Arrow. |
| `168` | [`168_wire_slots_and_json_modes.py`](./168_wire_slots_and_json_modes.py) | [Field Notes · Design & Internals · 5 · Wire Hydration & JSON Modes](../docs/story/field_notes_wire_and_json.md) | Direct Slot Hydration, Client vs. Server JSON Modes, Concierge FTS/JSONPath & INSERT ... SELECT. |
| `173` | [`173_analytics_revenue_report.py`](./173_analytics_revenue_report.py) | [Ch. 11 — The Morning Revenue Digest](../docs/story/11_analytics_revenue_report.md) | Revenue analytics with FILTER, ROLLUP/GROUPING, CASE, window frames, and QUALIFY. |
| `185` | [`185_temporal_bookings.py`](./185_temporal_bookings.py) | [Ch. 6 — No Double Bookings](../docs/story/06_temporal_bookings.md) | WITHOUT OVERLAPS temporal keys preventing double bookings and overlapping seasonal rates. |
| `188` | [`188_multitenancy_rls.py`](./188_multitenancy_rls.py) | [Ch. 14 — Lisbon Can't See Porto](../docs/story/14_multitenancy_rls.md) | Multi-dormitory Row-Level Security (RLS) with 1-RTT transaction-scoped local_settings. |
| `193` | [`193_asof_and_knn_joins.py`](./193_asof_and_knn_joins.py) | [Field Notes · Design & Internals · 9 · ASOF & k-NN Joins](../docs/story/field_notes_asof_and_knn_joins.md) | Field Note 9: Point-in-time asof_join() & 2-way B-tree knn_join(k=...) with index lint. |
| `193` | [`193_uow_and_identity_map.py`](./193_uow_and_identity_map.py) | [Field Notes · Design & Internals · 1 · Unit of Work & Identity Map](../docs/story/field_notes_uow_and_identity_map.md) | Stateless pgdorm vs. Unit of Work & Identity Map across four Dormitory shifts. |
| `196` | [`196_transactions_locks_queue.py`](./196_transactions_locks_queue.py) | [Ch. 8 — The 3 AM Task Board](../docs/story/08_transactions_locks_queue.md) | Savepoints, advisory locks, serializable retries, FOR UPDATE SKIP LOCKED, and LISTEN/NOTIFY. |
| `198` | [`198_partitioning_door_events.py`](./198_partitioning_door_events.py) | [Ch. 15 — A Million Door Scans](../docs/story/15_partitioning_door_events.md) | Declarative monthly range partitioning on DoorEvent with default catch-all and EXPLAIN pruning. |
| `207` | [`207_joins_and_folios.py`](./207_joins_and_folios.py) | [Ch. 5 — Group Bookings & Folios](../docs/story/05_joins_and_folios.md) | Auto JOIN USING, role-named ON joins, JoinLintError, M2M links, and 2-RTT split_load folios. |
| `210` | [`210_type_table_evolution.py`](./210_type_table_evolution.py) | [Field Notes · Design & Internals · 2 · TypeTable vs. ENUM Evolution](../docs/story/field_notes_type_tables_and_enums.md) | Lock-free TypeTable evolution: add and retire enum categories with zero DDL locks. |
| `212` | [`212_inheritance_payments_tasks.py`](./212_inheritance_payments_tasks.py) | [Ch. 7 — Payments & Chores](../docs/story/07_inheritance_payments_tasks.md) | Single-table inheritance (Payment STI) and class-table inheritance (Task CTI) with TypeTables. |
| `213` | [`213_mig_adopting_legacy_schemas.py`](./213_mig_adopting_legacy_schemas.py) | [Path 1 Ch. 8 — Buying the Building Next Door](../docs/migrations/08_adopting_legacy_schemas.md) | Brownfield adoption: audit_schema, scaffold_from_db (assimilate), AdoptionMap & phases. |
| `218` | [`218_mig_backfills_expand_contract.py`](./218_mig_backfills_expand_contract.py) | [Path 1 Ch. 4 — Moving Elephants Mid-Renovation](../docs/migrations/04_backfills_expand_contract.md) | Zero-downtime Expand -> RunPython Backfill -> Enforce -> Contract on canonical Guest. |
| `234` | [`234_nested_hydration_and_graphs.py`](./234_nested_hydration_and_graphs.py) | [Field Notes · Design & Internals · 3 · Nested Hydration & Graphs](../docs/story/field_notes_nested_hydration.md) | Explicit Nested Select.into(), split_load() anti-Cartesian loading, and 1-RTT pool.json(). |
| `235` | [`235_mig_online_ddl_and_hazards.py`](./235_mig_online_ddl_and_hazards.py) | [Path 1 Ch. 2 — Knocking Down Walls Safely](../docs/migrations/02_online_ddl_and_hazards.md) | Online DDL choreography, lock modes, safe widenings, and hazard guards on canonical Room. |
| `242` | [`242_mig_locks_pgbouncer_recovery.py`](./242_mig_locks_pgbouncer_recovery.py) | [Path 1 Ch. 5 — Hard Hats, Locks & Power Cuts](../docs/migrations/05_locks_pgbouncer_recovery.md) | Self-healing invalid index / unvalidated constraint recovery and PgBouncer-safe lease locks. |
| `244` | [`244_programmable_postgres.py`](./244_programmable_postgres.py) | [Ch. 21 — Views, Functions & Triggers](../docs/story/21_programmable_postgres.md) | Programmable Postgres: views, materialized views, typed SQL functions, and PL/pgSQL triggers. |
| `245` | [`245_mig_blueprints_and_sync.py`](./245_mig_blueprints_and_sync.py) | [Path 1 Ch. 1 — Opening the Blueprints](../docs/migrations/01_blueprints_and_sync.md) | Everyday column edits (add, update, delete), baseline adoption, _pgdorm ledger, and drift. |
| `293` | [`293_fts_jsonpath_and_dml.py`](./293_fts_jsonpath_and_dml.py) | [Field Notes · Design & Internals · 6 · Search, JSONPath & DML](../docs/story/field_notes_search_json_and_dml.md) | Field Note 6 — Search, JSONPath, Lateral, Multi-Table DML & Deferrable FKs. |

> Keep line-count prefixes, this index and the book in sync after edits with `uv run --no-sync python examples/_tools.py sync-names`.
