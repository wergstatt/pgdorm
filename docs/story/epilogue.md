# Epilogue — Sunrise Over the Tagus

<!-- dorm:comic scene=lobby -->
> *The next morning, 06:12. Warm Atlantic sunlight spills across the Lisbon lobby. Every elephant is snoring peacefully, the dashboard is green, and a fresh sticky note sits beside a warm pastel de nata.*
>
> **🐘 Jumbo (happy):** Splendid night's rest! Not a single double booking, my loyalty points updated immediately, and my suitcase arrived intact.
>
> **🦀 Ferris (happy):** Twenty shifts, zero raw SQL strings, and look at `pg_stat_statements` — spotless.
>
> **👩‍💻 Maya (happy):** Remember when the spreadsheet crashed under Bram? We've come a long way since 23:45.
>
> **🐼 Panda (happy):** Okay, okay — I deleted my `for`-loop script. Mostly.

Twenty chapters ago, Maya was handed a crashed spreadsheet and ninety seconds before Jumbo checked in. Look at everything you and Maya built on **PostgreSQL** and **pgdorm**:

- **Act I (The First Night):** Typed tables, `RETURNING`, `pg.UNSET` partial updates, PostgreSQL `RETURNING OLD/NEW`, `UNNEST` bulk inserts, `= ANY($1)`, `TypeTable` lookups, `TypeDecorator` codecs, `uuidv7()`, virtual generated columns, and partial indexes.
- **Act II (Full House):** Symmetric `JOIN … USING`, `JoinLintError`, 2-RTT `split_load()`, PostgreSQL `WITHOUT OVERLAPS` temporal keys, STI & CTI inheritance without string discriminators, savepoints, advisory locks, `FOR UPDATE SKIP LOCKED`, and transactional `LISTEN/NOTIFY`.
- **Act III (The Wi-Fi Era):** Row-value keyset pagination with `EXPLAIN` assertions, `LATERAL` JSONB nesting, 1-RTT pipelines with `pg.currval()`, compile-once `pg.prepare()`, `ReadPool`, server-side portal streaming, `ROLLUP` / `FILTER` / `QUALIFY` analytics, and typed `WITH RECURSIVE` (`SEARCH` / `CYCLE`) trees.
- **Act IV (Expansion):** Ephemeral `pg_temp` staging fused with `MERGE … RETURNING` in 1 RTT, PgBouncer-safe Row-Level Security via `local_settings=`, monthly range partitioning with proven pruning, and zero-copy Arrow relays linking PostgreSQL, Polars, and DuckDB.
- **Act V (Going Live):** FastAPI routes derived straight from tables (`pg.Create[T]`, `pg.Patch[T]`, `pool.json()`), online-safe schema evolution (`CONCURRENTLY`, `NOT VALID` / `VALIDATE`), and CI-enforced RTT and index tests.

## Where to go next

- **Compare ORM architectures head-to-head** in [Field Note 1 · Unit of Work & Identity Map](field_notes_uow_and_identity_map.md), contrasting stateful `AsyncSession` object graphs with `pgdorm`'s explicit 1-RTT model.
- **Dare Ferris after hours** in [The Zero-SQL Hall of Shame](hall_of_shame.md) — six gnarly production PostgreSQL 18+ queries expressed in 100% typed Python and 1 RTT each.
- **Jump back to any shift** using the [Story Map](index.md) or check your reading progress badge.
- **Inspect the full data model** in the [Schema Reference](schema_reference.md) or look up any database term in the [Glossary](../guide/glossary.md).
- **See how this book stays 100% honest** in [Backstage](../backstage/index.md), where every code block, `# =>` output, and SQL transcript is wired to live PostgreSQL tests.
- **Start your own project** using [Before Your First Shift](../guide/first-shift.md) or [Coming From Another ORM?](../guide/coming-from-other-orms.md).

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 20 · Moby's Test Lab](20_testing_your_app.md) | [1 · Unit of Work & Identity Map →](field_notes_uow_and_identity_map.md) |
<!-- /dorm:nav -->
