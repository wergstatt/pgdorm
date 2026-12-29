# Why pgdorm?

`pgdorm` is the **pure-Python antidote to "rewrite everything in Rust" ORMs** — a typed ORM built exclusively for modern PostgreSQL on proven Python foundations (`psycopg`/`libpq`, `pydantic`, and lightweight `__slots__` models). Every design choice below is an explicit trade-off rather than a lowest-common-denominator compromise.

## 1. One database, on purpose

People who push back on ORMs in Python are often partially right: once you commit to PostgreSQL, general-purpose ORMs rarely give you good enough ergonomics for its best features, so you end up falling back to raw SQL strings.

`pgdorm` targets modern PostgreSQL only ([requirements](first-shift.md#requirements)). That buys real PostgreSQL capabilities on day one without dialect compromises: `WITHOUT OVERLAPS` temporal constraints, `MERGE … RETURNING OLD/NEW`, `uuidv7()`, virtual generated columns, null-safe unique constraints, covering indexes, and relational join sugar (*semi*, *anti*, *k-NN*, and *as-of* joins). It also costs portability: if you need SQLite or MySQL, stop here.

- See it: [Ch. 6 · No Double Bookings](../story/06_temporal_bookings.md), [Ch. 13 · The Nightly Feed](../story/13_staging_and_merge_import.md).

## 2. 1-RTT pipelining and constant SQL shapes

**Database latency was never bottlenecked on Python formatting SQL strings.** Once your database sits more than a millisecond away, what dominates is network round trips, chatty query shapes, and doing work in Python that PostgreSQL can handle right on the server. Rewriting an ORM core behind a native FFI wall trades readable Python stack traces, standard debuggers, and straightforward packaging for an opaque native layer — while still paying every extra network turnaround.

`pgdorm` fixes the wire and relational model instead, staying 100% pure Python on top of `psycopg` (`libpq`). Wherever data dependencies allow, it fuses `BEGIN`, statements, row-level security context, and `COMMIT` into a single pipelined round trip — creating an entire schema or running a staged `MERGE` import in **1 RTT**, and aggregating flat or nested HTTP JSON straight inside PostgreSQL (`pool.json()`).

Membership filters always emit `= ANY($1)` and bulk inserts always emit `UNNEST(...) WITH ORDINALITY`, so PostgreSQL plans and caches **one** prepared statement per query shape instead of churning its plan cache as batch sizes change.

## 3. Zero raw SQL, and SQL you can read

There is no `execute_raw` or `pgd.raw(...)`. Queries, DDL, catalog introspection, and migrations are written in typed Python and compiled deterministically into readable, clause-per-line PostgreSQL SQL.

- See it: [Field Note 6 · Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md).

## 4. Structural SQL AST branch coverage — "tested iff proven in PostgreSQL"

**Test coverage is an illusion once an application talks to a database.** Even 100% Python branch coverage stops at the driver boundary: every SQL `WHERE`, `HAVING`, `CASE WHEN`, `COALESCE`, `NULLIF`, outer `JOIN`, `ON CONFLICT`, and `MERGE` branch runs inside PostgreSQL completely invisible to `coverage.py`. Because `pgdorm` forbids raw SQL and keeps every query in typed Python, your test suite can prove four guarantees directly against live PostgreSQL with zero mocks:

- **Live SQL branch coverage (`pytest --pgdorm-sql-cov`)**: probes every SQL branch directly inside PostgreSQL and maps missed branches straight back to the Python line that built the query — something raw-SQL or string-templated ORMs cannot do.
- **1-RTT wire budgets (`pool.trace()`)**: asserts exact network round trips (`tr.rtts == 1`) and constant query shapes in CI without test-probe interference.
- **Compile-time & live index proofs (`JoinLintError` + `pool.explain()`)**: refuses unindexed joins before anything hits the network and verifies PostgreSQL actually uses your index.
- **Live-verified documentation**: every tutorial script runs against live PostgreSQL so outputs, captured wire SQL, and coverage probes cannot drift from reality.

- See it: [SQL Branch Coverage Guide](sql-branch-coverage.md), [Ch. 20 · Testing Your App](../story/20_testing_your_app.md).

## 5. Mistakes fail at import time

Schema and query guardrails catch common database bugs before a single byte hits the wire:

- explicit `schema="..."` on every table and lookup table;
- explicit `on_delete` on every foreign key and explicit `NULL` semantics on nullable uniques;
- `<table_name>_id` identity primary keys and immutability checks on generated and index expressions;
- unindexed joins (`JoinLintError`) and full-table `UPDATE`/`DELETE` (`UnsafeDmlError`) refused until you explicitly opt in.

- See it: [House Rules & Error Fixes](house-rules-and-errors.md).

## 6. Online migrations and gradual schema coexistence

Versioned migrations live inside the same typed system: planned directly from your models, checked for blocking lock hazards up front, and executed online (`CONCURRENTLY`, `NOT VALID` + `VALIDATE`, batched backfills, and live drift detection). `pgdorm` is greenfield-first, while teams working beside an existing database can coexist cleanly in dedicated PostgreSQL schemas (`schema="..."`) and audit legacy tables before bringing them under typed models.

- See it: [Migrations Quickstart](migrations-quickstart.md), [Migration Cookbook](../migrations/cookbook.md), [When NOT to Use pgdorm](when-not-to-use.md), [Adopting Existing Databases](../assimilation/index.md).

## 7. Benchmarks, with the method shown

Every ORM claims to be fast, so we publish the full harness, all 7 contender implementations, and the honest trade-offs side by side. Workloads run against live PostgreSQL through a wire proxy that counts round trips, bytes, CPU instructions (client and server), and Python heap allocations:

- **Fewer round trips beat native string-formatting speed:** Across multi-statement, bulk, and nested workloads, 1-RTT pipelining, constant query shapes, lightweight `__slots__` models, and server-side JSON aggregation let pure-Python `pgdorm` outperform both chatty Python ORMs and Rust-backed contenders across real network traffic.
- **Honest trade-offs published alongside the wins:** We measure and document the exact places `pgdorm` does *not* win — tiny `0 ms` localhost single-row lookups (narrowed by `pgd.prepare()`) and repeated-PK lookups where a session Identity Map serves rows from RAM.

- See it: [Benchmarks](../benchmarks/index.md), [Where pgdorm Does Not Win](../benchmarks/trade-offs.md).

## Where to go next

- Switching from another ORM? [Coming From Another ORM?](coming-from-other-orms.md) maps the vocabulary.
- Ready to run code? [Quickstart](first-shift.md) or [The Elephant Dormitory Prologue](../story/00_prologue.md).

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Quickstart](first-shift.md) | [When NOT to Use pgdorm →](when-not-to-use.md) |
<!-- /dorm:nav -->
