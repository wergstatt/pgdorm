# `pgdorm` Examples — The Elephant Dormitory

Every non-underscored file in this folder is a standalone, runnable PostgreSQL program with a stable slug filename (`<slug>.py`, matching `__wire__/<slug>.sql` 1-to-1, plus `__probes__/<slug>.sql` for chapters that run Structural SQL AST Branch Coverage). The index below sorts them by live line count from trivial CRUD up to partitioned Arrow/Polars pipelines and live SQL branch coverage labs.

Examples share the canonical Dormitory schema in [schema/](./schema/) — with explicitly registered companion tables (migration states, legacy schemas, counter-examples) tracked in [_companions.py](./_companions.py) — and back the chapters, migration paths, field notes, production guides, and standalone [Cookbook](../docs/cookbook/index.md) recipes of [The Elephant Dormitory](../docs/index.md).

## Quickstart

```bash
docker run -d --name dorm-pg -e POSTGRES_PASSWORD=dorm -p 5432:5432 postgres:18
export DATABASE_URL=postgresql://postgres:dorm@localhost:5432/postgres
uv run --no-sync python examples/hello_dorm.py
```

Stock PostgreSQL needs zero extensions for `pgdorm` or Chapter 1. To run the optional temporal-keys chapters (Act II) and Row-Level Security chapter (Ch. 14) too, enable `btree_gist` and create the demo role once: `docker exec -i dorm-pg psql -U postgres -c "CREATE EXTENSION IF NOT EXISTS btree_gist;" -c "CREATE ROLE pgdorm_rls_user NOLOGIN NOBYPASSRLS;"`.

Each script drops and recreates only its own `ex_<slug>` schema. Inline `# =>` comments are checked against live PostgreSQL output by [tests/docs/test_examples.py](../tests/docs/test_examples.py), every runtime SQL statement a script sends is snapshotted in [`__wire__/`](./__wire__/), and compiled shadow probe SQL from Structural SQL AST Branch Coverage examples is snapshotted in [`__probes__/`](./__probes__/).

## Complexity Index

| Lines | Script | Book Page | Summary |
| :---: | :--- | :--- | :--- |
| `084` | [`staging_and_merge_import.py`](./staging_and_merge_import.py) | [Ch. 13 — The Nightly Feed](../docs/story/13_staging_and_merge_import.md) | Ephemeral pg_temp staging (ON COMMIT DROP) fused with MERGE ... RETURNING in 1 RTT. |
| `085` | [`mig_internship.py`](./mig_internship.py) | [Renovations Ch. 0 — The Internship](../docs/migrations/00_internship.md) | The Internship: grow the Elephant Dormitory schema from its first table, one migration per step. |
| `111` | [`hello_dorm.py`](./hello_dorm.py) | [Ch. 1 — First Check-In](../docs/story/01_hello_dorm.md) | Open The Elephant Dormitory and run basic create, read, update, and delete queries. |
| `117` | [`schema_guardrails.py`](./schema_guardrails.py) | [Models, Types & Guardrails · Schema Guardrails & UniqueNulls](../docs/story/field_notes_schema_guardrails.md) | Field Note 7: Schema guardrails — topological DDL, on_delete, multi-role FKs, UniqueNulls. |
| `130` | [`pipelining_prepared_stream.py`](./pipelining_prepared_stream.py) | [Ch. 10 — Harbour Wi-Fi](../docs/story/10_pipelining_prepared_stream.md) | 1-RTT pipelines, currval, compile-once pg.prepare() (E7), ReadPool, and row streaming (E6). |
| `131` | [`cookbook_rolling_blue_green_deploy.py`](./cookbook_rolling_blue_green_deploy.py) | [Rolling Blue/Green Deploy](../docs/cookbook/rolling_blue_green_deploy.md) | Cookbook: Zero-downtime rolling blue/green deploy with canonical SQL object mirror checks. |
| `133` | [`mig_cli_and_ci_gates.py`](./mig_cli_and_ci_gates.py) | [Renovations Ch. 7 — The Foreman's Toolkit](../docs/migrations/07_cli_and_ci_gates.md) | Operational pgdorm CLI & CI gates: doctor, plan, render, sync, status, history, drift & --json. |
| `136` | [`keyset_pagination_plans.py`](./keyset_pagination_plans.py) | [Ch. 9 — The Endless Guest List](../docs/story/09_keyset_pagination_plans.md) | Keyset pagination (seek_after/seek_before), EXPLAIN proofs, and 1:N Select.include() nesting. |
| `137` | [`online_migrations.py`](./online_migrations.py) | [Ch. 19 — Renovating While Open](../docs/story/19_online_migrations.md) | Zero-downtime online schema evolution with plan_migration, hazards, sync_schema, and drift checks. |
| `154` | [`prepared_queries.py`](./prepared_queries.py) | [Production Guides · Prepared Queries](../docs/guide/prepared-queries.md) | Compile-once pg.prepare(), typed pg.param(), prepared DML pipelines, and ReadPool safety. |
| `155` | [`column_types_and_ddl.py`](./column_types_and_ddl.py) | [Ch. 4 — A Mammoth at the Kiosk](../docs/story/04_column_types_and_ddl.md) | TypeTables, TypeDecorator, UUIDv7, virtual columns, typed Jsonb[T], arrays & partial indexes. |
| `155` | [`semi_and_anti_joins.py`](./semi_and_anti_joins.py) | [Queries, Joins & Hydration · Semi-Joins & Anti-Joins](../docs/story/field_notes_semi_and_anti_joins.md) | Field Note 8: Semi-joins & anti-joins — zero row duplication and NULL-safe exclusion. |
| `156` | [`assimilating_legacy_hostel.py`](./assimilating_legacy_hostel.py) | [Field Notes · Assimilation & Design · Legacy Assimilation](../docs/story/field_notes_legacy_assimilation.md) | Legacy assimilation: audit_schema, scaffold_from_db, Online Plan, DISTINCT ON & PostgresError. |
| `159` | [`testing_your_app.py`](./testing_your_app.py) | [SQL Branch Coverage & Testing · Moby's Test Lab](../docs/story/20_testing_your_app.md) | Testing your pgdorm app: pgdorm.testing helpers, RTT budgets, EXPLAIN proofs, and template DBs. |
| `162` | [`arrow_duckdb_lakehouse.py`](./arrow_duckdb_lakehouse.py) | [Ch. 17 — ETL, Lakehouse & Reverse ETL](../docs/story/17_arrow_duckdb_lakehouse.md) | ETL, Lakehouse & Reverse ETL: PostgreSQL <-> Polars <-> DuckDB <-> Parquet over Arrow. |
| `162` | [`hierarchy_regions_cte.py`](./hierarchy_regions_cte.py) | [Ch. 12 — Mapping the Empire](../docs/story/12_hierarchy_regions_cte.md) | Self-referencing Region trees with recursive_cte (SEARCH/CYCLE), self-joins, and set operations. |
| `166` | [`cookbook_occupancy_gaps_and_windows.py`](./cookbook_occupancy_gaps_and_windows.py) | [Occupancy Gaps & Percentiles](../docs/cookbook/occupancy_gaps_and_windows.md) | Cookbook: Windowed room-occupancy gaps, islands & revenue percentiles in 1 RTT. |
| `168` | [`patch_and_returning.py`](./patch_and_returning.py) | [Ch. 2 — Partial Updates & Guardrails](../docs/story/02_patch_and_returning.md) | Tri-state UNSET patches, RETURNING OLD/NEW, unsafe-DML guard, and typed constraint errors. |
| `172` | [`wire_slots_and_json_modes.py`](./wire_slots_and_json_modes.py) | [Queries, Joins & Hydration · Wire Hydration & JSON Modes](../docs/story/field_notes_wire_and_json.md) | Direct Slot Hydration, Client vs. Server JSON Modes, Concierge FTS/JSONPath & INSERT ... SELECT. |
| `173` | [`cookbook_operational_doctor_and_types.py`](./cookbook_operational_doctor_and_types.py) | [Operational Doctor & Types](../docs/cookbook/operational_doctor_and_types.md) | Cookbook: Production readiness checks with pg.doctor, custom types, Registry, and typed errors. |
| `175` | [`arrow_polars_analytics.py`](./arrow_polars_analytics.py) | [Ch. 16 — The Polar Bears Arrive](../docs/story/16_arrow_polars_analytics.md) | Partitioned keycard door events streamed zero-copy between PostgreSQL and Polars via Arrow. |
| `181` | [`mig_advanced_pg_evolution.py`](./mig_advanced_pg_evolution.py) | [Renovations Ch. 6 — Wings, Policies & Living Lookups](../docs/migrations/06_advanced_pg_evolution.md) | Advanced PG evolution: SyncTypeTable, self-FK, RLS policies, partitions & extensions. |
| `182` | [`analytics_revenue_report.py`](./analytics_revenue_report.py) | [Ch. 11 — The Morning Revenue Digest](../docs/story/11_analytics_revenue_report.md) | Revenue analytics with FILTER, ROLLUP/GROUPING, CASE, window frames, and QUALIFY. |
| `185` | [`bulk_insert_and_upsert.py`](./bulk_insert_and_upsert.py) | [Ch. 3 — The 01:00 Herd](../docs/story/03_bulk_insert_and_upsert.md) | Bulk UNNEST inserts, O(1) = ANY($1) lookups, and ON CONFLICT DO UPDATE herd syncing. |
| `194` | [`cookbook_bulk_reconciliation_staging.py`](./cookbook_bulk_reconciliation_staging.py) | [Bulk Reconciliation & Staging](../docs/cookbook/bulk_reconciliation_staging.md) | Cookbook: 1-RTT set-oriented bulk reconciliation with pg_temp staging, MERGE, and NOT ENFORCED. |
| `196` | [`multitenancy_rls.py`](./multitenancy_rls.py) | [Ch. 14 — Lisbon Can't See Porto](../docs/story/14_multitenancy_rls.md) | Multi-dormitory Row-Level Security (RLS) with 1-RTT transaction-scoped local_settings. |
| `198` | [`temporal_bookings.py`](./temporal_bookings.py) | [Ch. 6 — No Double Bookings](../docs/story/06_temporal_bookings.md) | WITHOUT OVERLAPS temporal keys preventing double bookings and overlapping seasonal rates. |
| `199` | [`asof_and_knn_joins.py`](./asof_and_knn_joins.py) | [Queries, Joins & Hydration · ASOF & k-NN Joins](../docs/story/field_notes_asof_and_knn_joins.md) | Field Note 9: Point-in-time asof_join() & 2-way B-tree knn_join(k=...) with index lint. |
| `199` | [`uow_and_identity_map.py`](./uow_and_identity_map.py) | [Field Notes · Assimilation & Design · Unit of Work & Identity Map](../docs/story/field_notes_uow_and_identity_map.md) | Stateless pgdorm vs. Unit of Work & Identity Map across four Dormitory shifts. |
| `209` | [`cookbook_optimistic_concurrency_and_algebra.py`](./cookbook_optimistic_concurrency_and_algebra.py) | [Optimistic Concurrency & Algebra](../docs/cookbook/optimistic_concurrency_and_algebra.md) | Cookbook: Concurrent front-desk room allocation with xmin locking and relational set algebra. |
| `211` | [`web_api_and_telemetry.py`](./web_api_and_telemetry.py) | [Ch. 18 — The Booking Desk API](../docs/story/18_web_api_and_telemetry.md) | FastAPI booking desk with lifespan pool, Depends(get_pool), exception handlers, |
| `214` | [`joins_and_folios.py`](./joins_and_folios.py) | [Ch. 5 — Group Bookings & Folios](../docs/story/05_joins_and_folios.md) | Auto JOIN USING, role-named ON joins, JoinLintError, M2M links, and 2-RTT split_load folios. |
| `214` | [`type_table_evolution.py`](./type_table_evolution.py) | [Models, Types & Guardrails · TypeTable vs. ENUM Evolution](../docs/story/field_notes_type_tables_and_enums.md) | Lock-free TypeTable evolution: add and retire enum categories with zero DDL locks. |
| `216` | [`transactions_locks_queue.py`](./transactions_locks_queue.py) | [Ch. 8 — The 3 AM Task Board](../docs/story/08_transactions_locks_queue.md) | Savepoints, advisory locks, serializable retries, FOR UPDATE SKIP LOCKED, and LISTEN/NOTIFY. |
| `217` | [`cookbook_disputed_folio_archival.py`](./cookbook_disputed_folio_archival.py) | [Disputed Folio Archival](../docs/cookbook/disputed_folio_archival.md) | Cookbook: Soft-archiving & auditing disputed guest folios without breaking FK integrity. |
| `217` | [`inheritance_payments_tasks.py`](./inheritance_payments_tasks.py) | [Ch. 7 — Payments & Chores](../docs/story/07_inheritance_payments_tasks.md) | Single-table inheritance (Payment STI) and class-table inheritance (Task CTI) with TypeTables. |
| `217` | [`partitioning_door_events.py`](./partitioning_door_events.py) | [Ch. 15 — A Million Door Scans](../docs/story/15_partitioning_door_events.md) | Declarative monthly range partitioning on DoorEvent with default catch-all and EXPLAIN pruning. |
| `220` | [`mig_adopting_legacy_schemas.py`](./mig_adopting_legacy_schemas.py) | [Renovations Ch. 8 — Buying the Building Next Door](../docs/migrations/08_adopting_legacy_schemas.md) | Brownfield adoption: audit_schema, scaffold_from_db (assimilate), AdoptionMap & phases. |
| `221` | [`sql_branch_coverage.py`](./sql_branch_coverage.py) | [SQL Branch Coverage & Testing · SQL Branch Coverage](../docs/guide/sql-branch-coverage.md) | Structural SQL AST branch coverage: WHERE/CASE/JOIN/DML probes, trace safety, and report merge. |
| `238` | [`nested_hydration_and_graphs.py`](./nested_hydration_and_graphs.py) | [Queries, Joins & Hydration · Nested Hydration & Graphs](../docs/story/field_notes_nested_hydration.md) | Explicit Nested Select.into(), split_load() anti-Cartesian loading, and 1-RTT pool.json(). |
| `241` | [`mig_backfills_expand_contract.py`](./mig_backfills_expand_contract.py) | [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../docs/migrations/04_backfills_expand_contract.md) | Zero-downtime Expand -> RunPython Backfill -> Enforce -> Contract on canonical Guest. |
| `243` | [`programmable_postgres.py`](./programmable_postgres.py) | [Models, Types & Guardrails · Views, Functions & Triggers](../docs/story/21_programmable_postgres.md) | Programmable Postgres: views, materialized views, typed SQL functions, and PL/pgSQL triggers. |
| `245` | [`mig_blueprints_and_sync.py`](./mig_blueprints_and_sync.py) | [Renovations Ch. 1 — Opening the Blueprints](../docs/migrations/01_blueprints_and_sync.md) | Everyday column edits (add, update, delete), baseline adoption, _pgdorm ledger, and drift. |
| `248` | [`mig_online_ddl_and_hazards.py`](./mig_online_ddl_and_hazards.py) | [Renovations Ch. 2 — Knocking Down Walls Safely](../docs/migrations/02_online_ddl_and_hazards.md) | Online DDL choreography, lock modes, safe widenings, and hazard guards on canonical Room. |
| `252` | [`mig_locks_pgbouncer_recovery.py`](./mig_locks_pgbouncer_recovery.py) | [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../docs/migrations/05_locks_pgbouncer_recovery.md) | Self-healing invalid index / unvalidated constraint recovery and PgBouncer-safe lease locks. |
| `303` | [`fts_jsonpath_and_dml.py`](./fts_jsonpath_and_dml.py) | [Queries, Joins & Hydration · Search, JSONPath & DML](../docs/story/field_notes_search_json_and_dml.md) | Field Note 6 — Search, JSONPath, Lateral, Multi-Table DML & Deferrable FKs. |
| `303` | [`mig_versioned_migrations.py`](./mig_versioned_migrations.py) | [Renovations Ch. 3 — Signed Work Orders](../docs/migrations/03_versioned_migrations.md) | Versioned migrations: Migration, JSON manifests, automatic rollbacks, renames & checksums. |
| `316` | [`cookbook_fastapi_nested_endpoints.py`](./cookbook_fastapi_nested_endpoints.py) | [FastAPI Nested Endpoints](../docs/cookbook/fastapi_nested_endpoints.md) | Cookbook: Statically-typed FastAPI nested Table projections, Returning.into(), & redaction. |
| `337` | [`cookbook_probing_complex_and_migration_sql.py`](./cookbook_probing_complex_and_migration_sql.py) | [Probing Complex & Migration SQL](../docs/cookbook/probing_complex_and_migration_sql.md) | Cookbook: Deep-dive SQL AST branch coverage on CTEs, MERGE, and pgdorm.migrate internals. |

> Keep this index, ERDs, and the book in sync after edits with `uv run --no-sync python tools/sync.py`.
