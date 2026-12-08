# Why pgdorm?

`pgdorm` pairs a typed Python ORM surface with a compiled Rust core targeting **modern PostgreSQL**. Every design decision below is an explicit architectural trade-off — not a lowest-common-denominator compromise.

## 1. One database, on purpose

`pgdorm` targets modern PostgreSQL only ([requirements](first-shift.md#requirements)). That buys modern features on day one with zero dialect translation overhead: `WITHOUT OVERLAPS` temporal keys, `MERGE … RETURNING OLD/NEW`, `uuidv7()`, virtual generated columns, `NULLS NOT DISTINCT`, `COPY BINARY`, and Arrow IPC. It also costs portability: if you need SQLite or MySQL, stop here.

- See it: [Ch. 6 · No Double Bookings](../story/06_temporal_bookings.md), [Ch. 13 · The Nightly Feed](../story/13_staging_and_merge_import.md).

## 2. 1-RTT pipelining and constant SQL shapes

Latency in a web request is mostly network round trips, not CPU. `pgdorm` pipelines `BEGIN`, statements, transaction-scoped `set_config(..., true)`, and `COMMIT` into a single `Sync` wherever data dependencies allow — creating an entire schema or running a staged `MERGE` import in **1 RTT**.

Membership filters always emit `= ANY($1)` and bulk inserts always emit `UNNEST(...) WITH ORDINALITY`, so PostgreSQL plans and caches **one** prepared statement per query shape forever.

## 3. Zero raw SQL, and SQL you can read

There is no `execute_raw` or `pg.raw(...)`. Queries, DDL, catalog introspection, and migrations are typed Python, compiled by Rust into deterministic, clause-per-line SQL.

- See it: [Field Note 6 · Search, JSONPath & DML](../story/field_notes_search_json_and_dml.md).

## 4. Structural SQL AST branch coverage — "tested iff proven in PostgreSQL"

100% Python branch coverage stops at the database driver boundary: every SQL `WHERE`, `HAVING`, `CASE WHEN`, `COALESCE`, `NULLIF`, outer `JOIN`, `ON CONFLICT`, and `MERGE` branch runs inside PostgreSQL, invisible to `coverage.py`. Because `pgdorm` forbids raw SQL and compiles every query from a typed Rust AST, `pytest --pgdorm-sql-cov` computes a deterministic, `NOT NULL`-pruned branch catalog and probes every branch directly in PostgreSQL — impossible in raw-SQL or string-templated ORMs. Machine-readable JSON and `term-missing` reports pinpoint missed SQL arms to the exact Python callsite, closing the feedback loop for both CI gates and agentic coding loops.

- See it: [SQL Branch Coverage Guide](sql-branch-coverage.md).

## 5. Mistakes fail at import time

Schema and query rules are enforced before anything hits the wire:

- explicit `schema="..."` on every `pg.Table` and `pg.TypeTable`;
- explicit `on_delete` on every foreign key and `NULLS [NOT] DISTINCT` on nullable uniques;
- `<table_name>_id` primary keys and `IMMUTABLE` volatility checks on generated/index expressions;
- unindexed joins (`JoinLintError`) and full-table `UPDATE`/`DELETE` (`UnsafeDmlError`) refused until you opt in.

- See it: [House Rules & Error Fixes](house-rules-and-errors.md).

## 6. Online migrations and brownfield assimilation

Versioned migrations are planned from your models, checked for lock hazards, and executed online (`CREATE INDEX CONCURRENTLY`, `NOT VALID` + `VALIDATE`). Existing databases written for Django, SQLAlchemy, SQLModel, Tortoise, Piccolo, Peewee, or Pure SQL can be audited and assimilated onto the same models.

- See it: [Migrations Quickstart](migrations-quickstart.md), [Migration Cookbook](../migrations/cookbook.md), [Assimilation](../assimilation/index.md).

## 7. Benchmarks, with the method shown

Seven ORMs run seven workloads through a wire proxy that counts every round trip, byte, and Python heap allocation — with full contender code shown side by side.

- See it: [Benchmarks](../benchmarks/index.md).

## Where to go next

- Already know SQLAlchemy, Django, or Tortoise? [Coming From Another ORM?](coming-from-other-orms.md) maps the vocabulary.
- Ready to run code? [Quickstart](first-shift.md) or [The Elephant Dormitory Prologue](../story/00_prologue.md).

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Quickstart](first-shift.md) | [SQL Branch Coverage →](sql-branch-coverage.md) |
<!-- /dorm:nav -->
