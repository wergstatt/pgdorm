# Epilogue — Sunrise Over the Tagus

<!-- dorm:comic scene=lobby -->
> *The next morning, 06:12. Warm Atlantic sunlight spills across the Lisbon lobby. Every elephant is snoring peacefully, the dashboard is green, and a fresh sticky note sits beside a warm pastel de nata.*
>
> **🐘 Jumbo (happy):** Splendid night's rest! Not a single double booking, my loyalty points updated immediately, and my suitcase arrived intact.
>
> **🦀 Ferris (happy):** Nineteen shifts, zero raw SQL strings, and look at `pg_stat_statements` — spotless.
>
> **👩‍💻 Maya (happy):** Remember when the spreadsheet crashed under Bram? We've come a long way since 23:45.
>
> **🐼 Panda (happy):** Okay, okay — I deleted my `for`-loop script. Mostly.

Nineteen chapters ago, Maya was handed a crashed spreadsheet and ninety seconds before Jumbo checked in. Look at everything you and Maya built across four acts on **PostgreSQL** and **pgdorm**:

- **Act I (The First Night):** Typed tables across explicit `core` and `desk` schemas, `RETURNING`, `pg.UNSET` partial updates, PostgreSQL `RETURNING OLD/NEW`, `UNNEST` bulk inserts, `= ANY($1)`, `TypeTable` lookups, `TypeDecorator` codecs, `uuidv7()`, virtual generated columns, and partial indexes.
- **Act II (Relational Modeling, Concurrency & Queues):** Symmetric `JOIN … USING`, `JoinLintError`, 2-RTT `split_load()`, PostgreSQL `WITHOUT OVERLAPS` temporal keys, STI & CTI inheritance without string discriminators, savepoints, advisory locks, `FOR UPDATE SKIP LOCKED`, and transactional `LISTEN/NOTIFY`.
- **Act III (High-Throughput Wire, Queries & Analytics):** Row-value keyset pagination with `EXPLAIN` assertions, `Select.include()` JSONB nesting, 1-RTT pipelines with `pg.currval()`, compile-once `pg.prepare()`, `ReadPool`, server-side portal streaming, `ROLLUP` / `FILTER` / `QUALIFY` analytics, typed `WITH RECURSIVE` (`SEARCH` / `CYCLE`) trees, `pg_temp` staging fused with `MERGE … RETURNING`, PgBouncer-safe Row-Level Security via `local_settings=`, and monthly range partitioning with proven pruning.
- **Act IV (Zero-Copy Arrow, Lakehouse, APIs & Online Evolution):** Zero-copy Arrow relays linking PostgreSQL, Polars, and DuckDB, FastAPI routes derived straight from tables (`pg.Create[T]`, `pg.Patch[T]`, `pool.json()`, telemetry), and lock-safe online schema evolution (`CONCURRENTLY`, `NOT VALID` / `VALIDATE`).

## Where to go next

- **Dive deeper with Feature Guides:** test every SQL branch with [SQL Branch Coverage](../guide/sql-branch-coverage.md) and [Moby's Test Lab](20_testing_your_app.md), move invariants into PostgreSQL with [Programmable Postgres](21_programmable_postgres.md), or master [Zero-Downtime Migrations](../migrations/index.md).
- **Jump back to any shift** using the [Story Map](index.md) or inspect the full data model in the [Schema Reference](schema_reference.md).
- **Assimilating an existing database or comparing architectures?** Head to **Assimilation** for [Coming From Another ORM?](../guide/coming-from-other-orms.md) and [Unit of Work & Identity Map](field_notes_uow_and_identity_map.md).
- **Look up any API or term** in the [Reference](../reference/index.md), [Glossary](../guide/glossary.md), or [Backstage](../backstage/index.md) (where every code block, `# =>` output, and SQL transcript is wired to live PostgreSQL tests).

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 19 · Renovating While Open](19_online_migrations.md) | [Dormitory Schema →](schema_reference.md) |
<!-- /dorm:nav -->
