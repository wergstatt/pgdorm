# Glossary

Every PostgreSQL and `pgdorm` term used across **The Elephant Dormitory**, grouped by layer for quick lookup.

## Schema & Modeling

Covering Index (`INCLUDE`)
: A B-tree (or unique) index that stores extra non-key payload columns (`pgd.Index(..., include=(...))`) so PostgreSQL satisfies lookups with index-only scans without bloating the sort key. Fully introspected by `pgdorm.migrate`. See [Advanced PG Evolution](../migrations/06_advanced_pg_evolution.md).

<span id="cti"></span>CTI (Class-Table Inheritance)
: Explicit subtype modeling where shared attributes live on a base table and subtype-specific columns live on separate tables linked by composite foreign keys (preserving `NOT NULL` invariants without sparse wide rows). `pgdorm` composes CTI hierarchies through typed joins and 1-RTT nested DTO hydration. See [Composite-FK Subtypes](../cookbook/composite-fk-subtypes.md).

<span id="gist"></span>Exclusion constraint / `WITHOUT OVERLAPS` (GiST)
: A native PostgreSQL temporal constraint (`UNIQUE (... WITHOUT OVERLAPS)`) backed by a GiST index (scalar key columns use the `btree_gist` extension, which pgdorm installs for you) that forbids overlapping ranges for the same key. Violations raise `ExclusionViolationError` (`23P01`). See [Chapter 6](../story/06_temporal_bookings.md).

ICU Collation (`pgd.types.Collate` / `CreateCollation`)
: Locale-aware sorting and comparison rules managed natively in PostgreSQL (`provider=pgdm.enums.CollationProvider.ICU`, such as natural numeric ordering `und-u-kn-true` so `"Room 2"` sorts before `"Room 10"`). Declared on columns via `Annotated[str, pgd.types.Collate("schema.name")]` and introspected in zero extra RTTs. See [Advanced PG Evolution](../migrations/06_advanced_pg_evolution.md).

Logical Foreign Key (`pgd.logical_fk`)
: A declarative join relationship linking a managed table to a `read_only=True` external stub without emitting cross-schema `FOREIGN KEY` DDL. Preserves join typing, auto-resolution, and join linting while keeping external tables unmanaged. See [Schema Guardrails](../story/field_notes_schema_guardrails.md).

Partial index
: An index with a `WHERE` predicate (for example `WHERE out_of_service IS FALSE`) that indexes only the active subset of rows, staying smaller and faster. See [Chapter 4](../story/04_column_types_and_ddl.md).

`pgd.Registry`
: The single-source schema manifest (`pgd.Registry(*tables)`) that validates table/constraint uniqueness (`validate_schema_set`) and feeds `Pool.create_all(SCHEMA)`, `MigrationApp(SCHEMA)` (auto-inferring `schemas=`), `snapshot_from_tables(SCHEMA)`, `to_svg_erd()`, and `make_db_fixtures(SCHEMA)`. See [Migrations Quickstart](migrations-quickstart.md).

<span id="rls"></span>RLS (Row-Level Security)
: Database-enforced per-row access policies (`USING` for reads, `WITH CHECK` for writes) evaluated inside PostgreSQL on every query. Paired with `local_settings=` in `pgdorm` for 1-RTT, PgBouncer-safe multi-tenancy. See [Chapter 14](../story/14_multitenancy_rls.md).

<span id="sti"></span>STI (Single-Table Inheritance)
: Polymorphic modeling where all variants (`CardPayment`, `BankTransfer`, `VoucherPayment`) live in one table guarded by a `TypeTable` discriminator and auto-generated disjoint `CHECK` constraints. See [Chapter 7](../story/07_inheritance_payments_tasks.md).

`TypeDecorator`
: A reusable column codec subclassing `pgd.types.TypeDecorator[PyT, DbT]` that transforms values automatically on bind (`process_bind_param`) and hydration (`process_result_value`), such as `LowerEmail`. See [Chapter 4](../story/04_column_types_and_ddl.md).

`TypeTable`
: A small lookup table auto-generated and seeded from a Python `IntEnum`, using an `INTEGER` PK and a unique `code` column. Enforced by real foreign keys instead of raw strings. See [Chapter 4](../story/04_column_types_and_ddl.md).

`UNSET` (`pgd.UNSET`)
: Sentinel distinguishing "field omitted in PATCH" from `None` (deliberate SQL `NULL`). Prevents partial updates from wiping existing columns. See [Chapter 2](../story/02_patch_and_returning.md).

<span id="uuidv7"></span>`UUIDv7` (`pgd.uuidv7()`)
: Time-ordered UUID built natively into PostgreSQL, combining unguessable public identifiers with B-tree index locality. See [Chapter 4](../story/04_column_types_and_ddl.md).

Virtual generated column
: Default mode for `GENERATED ALWAYS AS (...) VIRTUAL` in PostgreSQL, computed on read with zero disk storage (`Guest.full_name`). Contrast with `mode=pgd.enums.GeneratedMode.STORED` (`Charge.amount`). See [Chapter 4](../story/04_column_types_and_ddl.md).

## Queries, Joins & Analytics

As-Of & Nearest-Neighbor Joins (`asof_join` / `knn_join`)
: Temporal point-in-time (`asof_join`) and ordering-distance (`knn_join`) lateral lookups compiled to PostgreSQL index-friendly `JOIN LATERAL (...) ORDER BY ... LIMIT 1` queries in 1 RTT without window scans or self-joins. See [As-Of & KNN Joins](../story/field_notes_asof_and_knn_joins.md).

<span id="cte"></span>CTE (Common Table Expression)
: A named temporary result set inside a single SQL statement (`WITH ... AS (...)`). `pgdorm` supports both standard CTEs, writable CTEs, and typed `WITH RECURSIVE` CTEs with `SEARCH` and `CYCLE`. See [Chapter 12](../story/12_hierarchy_regions_cte.md).

Data-Modifying CTE (`WriteCte`)
: A PostgreSQL writable `WITH` clause (`WITH claimed AS (UPDATE ... RETURNING ...)`) built via `pgd.cte("claimed", dml_stmt)` that executes a mutation and feeds its `RETURNING` rows directly into a downstream `SELECT`, `INSERT`, `UPDATE`, or `DELETE` in a single statement. See [Field Note 6](../story/field_notes_search_json_and_dml.md).

Keyed Fixpoint Recursion (`tx.iterate_keyed`)
: Iterative pure-SQL fixpoint loop (`USING KEY`) executed inside a transaction with `pg_temp` working tables (`OnCommit.DROP` behind PgBouncer) for graph convergence, shortest paths, and deduplicated reachability without pulling intermediate frontiers into Python. See [Graph Topology & Paths](../cookbook/graph-topology-and-paths.md).

Keyset pagination
: Cursor-based pagination using row-value comparisons such as `(last_name, guest_id) > ($1, $2)` so page 10,000 hits a B-tree index in O(log N) time instead of scanning and discarding rows like `OFFSET`. See [Chapter 9](../story/09_keyset_pagination_plans.md).

Lateral Subquery (`Select.join_lateral`)
: A correlated `JOIN LATERAL (...) ON TRUE` subquery that can reference columns from preceding `FROM` items, enabling O(W·K) index-backed Top-K per group without scanning the full detail table. See [Field Note 6](../story/field_notes_search_json_and_dml.md).

`MERGE … RETURNING`
: PostgreSQL statement that atomically updates matching target rows and inserts non-matching rows from a source table (such as a `pg_temp` staging table), returning `merge_action()` (`INSERT`/`UPDATE`) plus `OLD` and `NEW` values in one statement. See [Chapter 13](../story/13_staging_and_merge_import.md).

Prepared-statement shape stability (`= ANY($1)` / `UNNEST`)
: Keeping one canonical SQL text regardless of list or batch length so PostgreSQL parses, plans, and caches **one** prepared statement and produces stable log and `pg_stat_statements` entries (including for bulk inserts, which `IN`-list squashing does not cover). See [Chapter 3](../story/03_bulk_insert_and_upsert.md).

`RETURNING OLD/NEW`
: Native PostgreSQL clause allowing `UPDATE`, `DELETE`, and `MERGE` to return both the previous (`pgd.old(...)`) and updated (`pgd.new(...)`) values of a row in a single round trip. See [Chapter 2](../story/02_patch_and_returning.md).

`SKIP LOCKED`
: Row-locking modifier (`FOR UPDATE SKIP LOCKED`) that skips rows currently locked by another transaction instead of blocking, turning an ordinary PostgreSQL table into a concurrent work queue. See [Chapter 8](../story/08_transactions_locks_queue.md).

`Select.include()`
: `pgdorm`'s 1-RTT eager-loading primitive that decorrelates 1:N and M:N `through=` child collections via a materialized CTE, single-probe `= ANY (ARRAY (...))`, and native binary columnar `array_agg(...)` directly into typed `.into(Dto)` targets (falling back to positional `jsonb_agg(...)` for array/custom columns and `LATERAL` for bounded `limit=` includes) — zero N+1 and zero Cartesian bloat. See [Chapter 5](../story/05_joins_and_folios.md).

## Wire Protocol, Hydration & Pooling

Coalesced Local Settings (`ScopedPool` / `local_settings=`)
: Packing multiple transaction-scoped session parameters (`set_config(..., true)`) into the same single-`Sync` preamble as lazy `BEGIN` and the first query, keeping tenant/role context PgBouncer-safe in **1 RTT** with zero extra round trips. See [RBAC & RLS](rbac-and-rls.md) and [Chapter 14](../story/14_multitenancy_rls.md).

Direct Slot Hydration
: Decoding PostgreSQL v3 binary wire cells straight into pre-bound `__slots__` descriptors in a single pass without intermediate per-row Python dictionaries or reflection overhead. See [Field Note 5](../story/field_notes_wire_and_json.md).

ELT / `pg_temp` Staging
: Loading raw feeds into a transaction-scoped `pg_temp` staging table (`pipe.stage()`) and running set-oriented SQL transforms (`pgd.merge()`, `UPDATE ... FROM`) inside PostgreSQL in 1 RTT. See [Chapter 13](../story/13_staging_and_merge_import.md).

PgBouncer (`pool_mode=pgd.enums.PoolMode.TRANSACTION`)
: A lightweight PostgreSQL connection pooler that assigns a server connection only for the duration of one transaction. Requires transaction-scoped settings (`set_config(..., true)`) and `ON COMMIT DROP` temp tables. See [Chapter 13](../story/13_staging_and_merge_import.md) and [Chapter 14](../story/14_multitenancy_rls.md).

Pipeline (`pool.pipeline()` / `tx.pipeline()`)
: Sending multiple PostgreSQL extended-query messages (`Parse`/`Bind`/`Execute`) in one TCP write before a single `Sync`, completing all statements — including lazy `BEGIN` and `COMMIT` — in **1 RTT**. See [Chapter 10](../story/10_pipelining_prepared_stream.md).

<span id="rtt"></span>RTT (Round Trip Time)
: One full network exchange between your application and PostgreSQL. Counted explicitly in tests with `pool.trace()` (`assert tr.rtts == 1`). See [Prologue](../story/00_prologue.md) and [Chapter 10](../story/10_pipelining_prepared_stream.md).

Server JSON Aggregation (`pool.json(...)` — `JsonMode.SERVER` default)
: Wrapping a compiled query in PostgreSQL `row_to_json` / `json_agg` (OID `114` binary `json`) so the database emits a ready-to-forward UTF-8 JSON payload in 1 RTT, minimizing client CPU instructions. See [Field Note 5](../story/field_notes_wire_and_json.md) and [Chapter 18](../story/18_web_api_and_telemetry.md).

## Migrations & Assimilation

Schema Baseline (`pgdorm baseline`)
: Non-destructive onboarding workflow that introspects an existing live database, baselines its current schema into the `_pgdm` migration ledger (optionally `--as-of <version>`) without rewriting existing tables, and verifies drift against typed models. See [Adopting Existing Databases](../assimilation/index.md).

Online Maintenance (`ReindexIndex` & `RepackTable`)
: Lock-safe index rebuilds (`REINDEX INDEX CONCURRENTLY`) and online heap repacking (`REPACK (CONCURRENTLY)`) modeled as typed non-transactional migration ops. `RepackTable` is capability-gated before hitting the wire on older servers. See [Online DDL & Hazards](../migrations/02_online_ddl_and_hazards.md).

Online migration
: Schema evolution broken into lock-friendly steps (`CREATE INDEX CONCURRENTLY`, `ADD CONSTRAINT ... NOT VALID`, `VALIDATE CONSTRAINT`) guarded by `lock_timeout` / `statement_timeout` so production reads and writes stay unblocked. Provided by `pgdorm.migrate`. See [Chapter 19](../story/19_online_migrations.md).

SQL AST Branch Coverage (`sql_coverage` / `--pgdorm-sql-cov`)
: Proof-grade branch coverage measured directly on compiled PostgreSQL AST predicates (`WHERE`, `CASE`, `ON CONFLICT`, `CHECK`, `RLS`, and `Exclude` constraints) via companion probe queries and combined across unit, docs, integration, and PgBouncer runs. See [SQL Branch Coverage](sql-branch-coverage.md).

Temp-Only `pgd.truncate()`
: Typed `TRUNCATE` helper strictly restricted to temporary (`temp=pgd.enums.OnCommit.*`, `pg_temp`) tables, refusing permanent tables at compile time with `QueryBuildError` so ephemeral staging and iterative graph buffers can be reset cleanly with minimal overhead. See [Graph Topology & Paths](../cookbook/graph-topology-and-paths.md).

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Typing & Testing](../reference/typing-and-testing.md) | [How This Book Is Built →](../backstage/index.md) |
<!-- /dorm:nav -->
