# Cookbook — Problem-First PostgreSQL Recipes

Every recipe in this cookbook solves a concrete production PostgreSQL problem end-to-end using the Elephant Dormitory schema. Each script is self-contained, executes against a live PostgreSQL instance, verifies its printed `# =>` outputs, and records its exact wire SQL transcript.

| Recipe | Production Problem | Key Primitives |
| :--- | :--- | :--- |
| [Disputed Folio Archival](disputed_folio_archival.md) | Soft-archive & audit disputed guest folios without breaking FK integrity | `Select.select_except`, `Insert.from_select`, `Returning`, `Trigger`, `View`, `MaterializedView` |
| [Rolling Blue/Green Deploy](rolling_blue_green_deploy.md) | Zero-downtime expand/contract migrations across rolling pods & object mirror checks | `MigrationApp`, `upgrade_schema(..., allow_newer_migrations=True)`, `sync_object_mirror`, `check_object_mirror`, `pgdorm objects-sync`, `pgdorm objects-check` |
| [Occupancy Gaps & Percentiles](occupancy_gaps_and_windows.md) | Compute room-occupancy gaps, islands, running totals & revenue percentiles in 1 RTT | `lag`, `lead`, `dense_rank`, `range_between`, `percentile_disc`, `coalesce`, `nullif` |

## Running any recipe locally

Start PostgreSQL (see [Quickstart](../guide/first-shift.md)) and run any recipe directly:

```bash
export DATABASE_URL=postgresql://postgres:dorm@localhost:5432/postgres
uv run --no-sync python examples/cookbook_disputed_folio_archival.py
uv run --no-sync python examples/cookbook_rolling_blue_green_deploy.py
uv run --no-sync python examples/cookbook_occupancy_gaps_and_windows.py
```

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Dormitory Schema](../story/schema_reference.md) | [Disputed Folio Archival →](disputed_folio_archival.md) |
<!-- /dorm:nav -->
