# Cookbook — Problem-First PostgreSQL Recipes

Every recipe in this cookbook solves a concrete production PostgreSQL problem end-to-end using the Elephant Dormitory schema. Scripted recipes (`examples/cookbook_*.py`) execute against a live PostgreSQL instance, verify their printed `# =>` outputs, and record exact wire SQL transcripts; the production runbook is backed by live integration tests in `tests/integration/migrations/`.

| Recipe | Production Problem | Key Primitives |
| :--- | :--- | :--- |
| [Disputed Folio Archival](disputed_folio_archival.md) | Soft-archive & audit disputed guest folios without breaking FK integrity | `Select.select_except`, `Insert.from_select`, `Returning` |
| [Rolling Blue/Green Deploy](rolling_blue_green_deploy.md) | Zero-downtime expand/contract migrations across rolling pods & live drift checks | `MigrationApp`, `upgrade_schema(..., allow_newer_migrations=True)`, `check_drift`, `pgdorm drift` |
| [Occupancy Gaps & Percentiles](occupancy_gaps_and_windows.md) | Compute room-occupancy gaps, islands, running totals & revenue percentiles in 1 RTT | `lag`, `lead`, `dense_rank`, `range_between`, `percentile_disc`, `coalesce`, `nullif` |
| [Bulk Reconciliation & Staging](bulk_reconciliation_staging.md) | 1-RTT set-oriented OTA batch reconciliation, Pydantic delta hydration & `NOT ENFORCED` constraint promotion | `temp=OnCommit.DROP`, `pipe.stage`, `StageOptions`, `merge`, `Assign`, `excluded`, `least`, `greatest`, `pgd.FkOptions(enforced=False)`, `AlterConstraintEnforced` |
| [Optimistic Concurrency & Algebra](optimistic_concurrency_and_algebra.md) | Concurrent front-desk room allocation with `xmin` locking, set algebra & fleet ranking | `xmin`, `exists`, `not_exists`, `in_subquery`, `not_in_subquery`, `union`, `intersect`, `bool_and`, `bool_or`, `avg`, `min`, `max`, `rank`, `first_value`, `last_value` |
| [Operational Doctor & Types](operational_doctor_and_types.md) | Production readiness probes, custom PG types, frozen schema registries & typed error handling | `doctor`, `DoctorReport`, `DoctorCheck`, `TypeDecorator`, `CustomType`, `Registry`, `IntegrityError`, `NotNullViolationError`, `QueryBuildError`, `SchemaLintError`, `MultipleResultsError` |
| [Probing Complex & Migration SQL](probing_complex_and_migration_sql.md) | Inspect compiled shadow probes on multi-clause CTE/HAVING/FILTER queries, 1-RTT `MERGE`, and `pgdorm.migrate` internals | `sql_coverage`, `SqlCoverageRecorder`, `cte`, `with_`, `merge`, `baseline_schema`, `upgrade_schema` |
| [FastAPI Nested Endpoints](fastapi_nested_endpoints.md) | Build 100% statically-typed FastAPI CRUD endpoints with nested `pgd.Table` projections and secret redaction | `Select.into`, `Create`, `Patch`, `Returning.into` |
| [Composite-FK Subtypes](composite-fk-subtypes.md) | DB-enforced 1:1 subtype composition vs. STI with 1-RTT single-row pipelines and bulk `MERGE ... ON FALSE` CTEs | `GeneratedMode.STORED`, `ForeignKey`, `currval`, `Merge.on_never`, `Select.into` |
| [Graph Topology & Shortest Paths](graph-topology-and-paths.md) | Userland Voronoi shortest paths and Shiloach-Vishkin barrier-cut connected components on `tx.iterate_keyed()` | `tx.iterate_keyed`, `temp=OnCommit.DROP`, `distinct`, `on_conflict_do_update` |
| [Migration Recovery & DualPool](migration-recovery-and-pgbouncer.md) | Production operator runbook for stale `RUNNING` leases, `INVALID` concurrent indexes, and PgBouncer `DualPool` | `MigrationApp`, `DualPool`, `check_drift`, `migration_history`, `migration_steps` |
| [Zero-Mock Testing & Factories](testing_factories_and_matchers.md) | Test multi-table services against real PostgreSQL with zero mocks, graph-aware factories, composable matchers & plan/coverage gates | `make_factory`, `create`, `build`, `assert_matches`, `instance_of`, `unordered`, `vet_plans`, `sql_coverage`, `assert_sql_cov` |

## Running any recipe locally

Start PostgreSQL (see [Quickstart](../guide/first-shift.md)) and run any recipe directly:

```bash
export DATABASE_URL=postgresql://postgres:dorm@localhost:5432/postgres
uv run --no-sync python examples/cookbook_disputed_folio_archival.py
uv run --no-sync python examples/cookbook_rolling_blue_green_deploy.py
uv run --no-sync python examples/cookbook_occupancy_gaps_and_windows.py
uv run --no-sync python examples/cookbook_bulk_reconciliation_staging.py
uv run --no-sync python examples/cookbook_optimistic_concurrency_and_algebra.py
uv run --no-sync python examples/cookbook_operational_doctor_and_types.py
uv run --no-sync python examples/cookbook_probing_complex_and_migration_sql.py
uv run --no-sync python examples/cookbook_fastapi_nested_endpoints.py
uv run --no-sync python examples/cookbook_composite_fk_subtypes.py
uv run --no-sync python examples/cookbook_graph_topology_and_paths.py
uv run --no-sync python examples/cookbook_testing_factories_and_matchers.py
```

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
|  | [Disputed Folio Archival →](disputed_folio_archival.md) |
<!-- /dorm:nav -->
