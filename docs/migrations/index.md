# The Renovations — Online Migrations Story

<!-- dorm:comic scene=office -->
> *Year 2 at the Elephant Dormitory. The hostel is packed every night, Porto is booming, and Management has a stack of blueprints for new wings, RFID badges, and strict rules — all while guests are asleep in the bunks.*
>
> **📝 Management:** "RENOVATE EVERYTHING! ZERO DOWNTIME! NO BLOCKED CHECK-INS! ALSO, WE BOUGHT THE HOSTEL NEXT DOOR!"
>
> **🐼 Panda (smug):** Easy! I'll just open `psql`, paste some `ALTER TABLE` scripts in production, and hope nobody notices!
>
> **🦀 Ferris (worried):** Put the crowbar down, Panda. `pgdorm.migrate` reads PostgreSQL's own `pg_catalog`, plans lock-safe online steps, guards against hazards, and records every single change in `_pgdorm`.

**The Renovations** is the companion narrative to [The Story](../story/index.md), guiding you through every corner of `pgdorm.migrate` and the `pgdorm` CLI in learning-graph order. Every chapter is backed by a standalone runnable script in [`examples/`](../../examples/README.md) executed against live PostgreSQL with verified `# =>` outputs and captured wire SQL.

<div class="dorm-progress" data-track="renovations" data-chapters="9"></div>

> [!TIP]
> **New to migrations? Start with the internship.**
>
> [Chapter 0 — The Internship](00_internship.md) builds the canonical Dormitory schema from its first table, one migration per step, with a diagram of where you are after each one. Chapters 1–7 evolve those real Dormitory tables in place, and Chapter 8 assimilates the legacy hostel next door.

## Two migration modes, one typed engine

`pgdorm.migrate` lets you pick the workflow that matches your project stage without switching tools:

- **Mode A — Zero-file declarative sync (`pgm.sync_schema()` / `pgdorm sync`):** Diff your Python `pg.Table` models directly against live `pg_catalog`, review hazards, execute lock-safe online DDL, and record the resulting snapshot in `_pgdorm`.
- **Mode B — Code-defined versioned releases (`pgm.Migration` + `pgm.MigrationApp` / `pgdorm migration upgrade`):** Commit explicit, code-reviewed, MD5-UUID-checksummed Python `Migration` values (generated with `pgm.render_python_migration()` / `pgdorm migration render --title ...`, indexed automatically by UTC millisecond) for deterministic staging → production rollouts, explicit renames, and `RunPython` zero-raw-SQL data backfills.

<!-- dorm:chapters migrations -->
| Ch. | Renovation | What you'll get | Superpowers |
| :---: | :--- | :--- | :--- |
| 0 | [The Internship](00_internship.md) | Build the Dormitory schema from its first table, one reviewed migration per step, with a diagram of where you are after each one. | `plan_migration()` `sync_schema()` `migration_history()` |
| 1 | [Opening the Blueprints](01_blueprints_and_sync.md) | Query pg_catalog with typed models, baseline an existing schema, sync declaratively, and catch out-of-band drift. | `baseline_schema()` `plan_migration()` `sync_schema()` |
| 2 | [Knocking Down Walls Safely](02_online_ddl_and_hazards.md) | Expand DDL into CONCURRENTLY and NOT VALID steps, block table rewrites and drops, and guard dependent views. | `LockMode` `HazardLevel` `UnsafeMigrationError` |
| 3 | [Signed Work Orders](03_versioned_migrations.md) | Ship code-reviewed Python migrations with explicit renames, MD5 UUID checksums, and history-divergence guards. | `Migration` `MigrationApp` `upgrade_schema()` |
| 4 | [Moving Elephants Mid-Renovation](04_backfills_expand_contract.md) | Split columns zero-downtime via Expand -> RunPython Backfill -> Enforce -> Contract and replay ops in memory. | `RunPython` `add_column() / set_not_null()` `Expand-Contract` |
| 5 | [Hard Hats, Locks & Power Cuts](05_locks_pgbouncer_recovery.md) | Survive lock queues, PgBouncer transaction pooling, and interrupted CONCURRENTLY indexes with self-healing recovery. | `lock_timeout / lock_retries` `MigrationLockError` `PgBouncer leases` |
| 6 | [Wings, Policies & Living Lookups](06_advanced_pg_evolution.md) | Evolve TypeTables lock-free, manage RLS policies and deferrable FK graphs, and introspect partitioned tables. | `SyncTypeTable` `DEFERRABLE FKs` `enable_rls() / create_policy()` |
| 7 | [The Foreman's Toolkit](07_cli_and_ci_gates.md) | Drive migrations from the pgdorm CLI in CI/CD with --json plans, exit-code-2 drift alarms, and static ReadPool checks. | `pgdorm doctor` `plan / render / sync` `pgdorm drift (exit 2)` |
| 8 | [Buying the Building Next Door](08_adopting_legacy_schemas.md) | Audit legacy schemas, plan a full assimilation with an AdoptionMap, and migrate in place with zero data loss. | `audit_schema()` `scaffold_from_db()` `AdoptionMap` |
| 19 | [Renovating While Open](../story/19_online_migrations.md) | Schema changes planned into lock-friendly steps, applied while the lobby stays open. | `plan_migration()` `sync_schema()` `check_drift()` |
<!-- /dorm:chapters -->

Ready for brownfield onboarding after the Renovations? Continue straight into **[Assimilation](../assimilation/index.md)** for side-by-side migrations from Pure SQL, SQLAlchemy, SQLModel, Django, Tortoise, Piccolo, and Peewee — or look up any export signature in the **[Migrations Reference](../reference/migrations-runner.md)** and **[CLI Reference](../reference/cli.md)**.

## The Renovated Dormitory Schema

After all nine renovation chapters, the canonical Dormitory schema carries the newly added columns, constraints, and online indexes verified against live PostgreSQL:

<!-- dorm:erd renovated -->
[![Entity-relationship diagram of the renovated Dormitory schema, generated by pg.to_svg_erd()](../assets/erd/schema_renovated.svg)](../assets/erd/schema_renovated.svg)
<!-- /dorm:erd -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 4 · A Mammoth at the Kiosk](../story/04_column_types_and_ddl.md) | [Chapter 0 · The Internship →](00_internship.md) |
<!-- /dorm:nav -->
