# The Renovations — Online Migrations Story

<!-- dorm:comic scene=office -->
> *Year 2 at the Elephant Dormitory. The hostel is packed every night, Porto is booming, and Management has a stack of blueprints for new wings, RFID badges, and strict rules — all while guests are asleep in the bunks.*
>
> **📝 Management:** "RENOVATE EVERYTHING! ZERO DOWNTIME! NO BLOCKED CHECK-INS!"
>
> **🦒 Gerald (smug):** Easy! I'll just open `psql`, paste some `ALTER TABLE` scripts in production, and hope nobody notices!
>
> **🦛 Otis (worried):** Put the crowbar down, Gerald. `pgdorm.migrate` reads PostgreSQL's own `pg_catalog`, plans lock-safe online steps, guards against hazards, and records every single change in `_pgdorm`.

**The Renovations** is the companion narrative to [The Story](../story/index.md), guiding you through every corner of `pgdorm.migrate` and the `pgdorm` CLI in learning-graph order. Every chapter is backed by a standalone runnable script in [`examples/`](../../examples/README.md) executed against live PostgreSQL with verified `# =>` outputs and captured wire SQL.

<div class="dorm-progress" data-track="renovations" data-chapters="8"></div>

> [!TIP]
> **New to migrations? Start with the internship.**
>
> [Chapter 0 — The Internship](00_internship.md) builds the canonical Dormitory schema from its first table, one migration per step, with a diagram of where you are after each one. Chapters 1–7 evolve those real Dormitory tables in place.

## Two migration modes, one typed engine

`pgdorm.migrate` lets you pick the workflow that matches your project stage without switching tools:

- **Mode A — Zero-file declarative sync (`pgdm.sync_schema()` / `pgdorm sync`):** Diff your single `models.py` `pgd.Table` models directly against live `pg_catalog`, review hazards, execute lock-safe online DDL, and record the resulting snapshot in `_pgdorm`.
- **Mode B — Code-defined versioned releases (`pgdm.Migration` + `pgdm.MigrationApp` / `pgdorm migration upgrade`):** Keep **one** `models.py` and commit explicit, code-reviewed, MD5-UUID-checksummed Python `Migration` modules — generated from live diffs or offline migration replay (`pgdorm migration render --offline` / `pgdm.replay_migrations_to_snapshot()`), indexed automatically by UTC millisecond, with declarative `CreatePolicy`, `CreatePartitions`, `CreateAppendOnlyTrigger`, and frozen `SnapshotTables` / `historical_table()` handles for `RunPython` zero-raw-SQL data backfills.

<!-- dorm:chapters migrations -->
| Ch. | Renovation | What you'll get | Superpowers |
| :---: | :--- | :--- | :--- |
| 0 | [The Internship](00_internship.md) | Build the Dormitory schema from its first table, one reviewed migration per step, with a diagram of where you are after each one. | `plan_migration()` `sync_schema()` `migration_history()` |
| 1 | [Opening the Blueprints](01_blueprints_and_sync.md) | Query pg_catalog with typed models, baseline an existing schema, sync declaratively, and catch out-of-band drift. | `baseline_schema()` `plan_migration()` `sync_schema()` |
| 2 | [Knocking Down Walls Safely](02_online_ddl_and_hazards.md) | Expand DDL into CONCURRENTLY and NOT VALID steps, block table rewrites and drops, and guard dependent views. | `LockMode` `HazardLevel` `UnsafeMigrationError` |
| 3 | [Signed Work Orders](03_versioned_migrations.md) | Ship code-reviewed Python migrations with explicit renames, MD5 UUID checksums, and history-divergence guards. | `Migration` `MigrationApp` `upgrade_schema()` |
| 4 | [Moving Elephants Mid-Renovation](04_backfills_expand_contract.md) | Split columns zero-downtime via Expand -> RunPython Backfill -> Enforce -> Contract without locking live traffic. | `RunPython` `add_column() / set_not_null()` `Expand-Contract` |
| 5 | [Hard Hats, Locks & Power Cuts](05_locks_pgbouncer_recovery.md) | Survive lock queues, PgBouncer transaction pooling, and interrupted CONCURRENTLY indexes with self-healing recovery. | `lock_timeout / lock_retries` `MigrationLockError` `PgBouncer leases` |
| 6 | [Wings, Policies & Living Lookups](06_advanced_pg_evolution.md) | Evolve TypeTables lock-free, manage RLS policies and deferrable FK graphs, and introspect partitioned tables. | `SyncTypeTable` `DEFERRABLE FKs` `enable_rls() / create_policy()` |
| 7 | [The Foreman's Toolkit](07_cli_and_ci_gates.md) | Drive migrations from the pgdorm CLI in CI/CD with --json plans, exit-code-2 drift alarms, and static ReadPool checks. | `pgdorm doctor` `plan / render / sync` `pgdorm drift (exit 2)` |
<!-- /dorm:chapters -->

Ready for brownfield onboarding after the Renovations? Continue straight into **[Assimilation](../assimilation/index.md)** for side-by-side migrations from existing PostgreSQL stacks and legacy ORMs — or look up any export signature in the **[Migrations Reference](../reference/migrations-runner.md)** and **[CLI Reference](../reference/cli.md)**.

## The Renovated Dormitory Schema

After all eight renovation chapters, the canonical Dormitory schema carries the newly added columns, constraints, and online indexes verified against live PostgreSQL:

<!-- dorm:erd renovated -->
[![Entity-relationship diagram of the renovated Dormitory schema, generated by pgd.to_svg_erd()](../assets/erd/schema_renovated.svg)](../assets/erd/schema_renovated.svg)
<!-- /dorm:erd -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Migration Cookbook](cookbook.md) | [Chapter 0 · The Internship →](00_internship.md) |
<!-- /dorm:nav -->
