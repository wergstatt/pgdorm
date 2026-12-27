# Why pgdorm?

`pgdorm` is the **pure-Python antidote to "rewrite everything in Rust" / "oxidize everything" ORMs** — a typed ORM targeting **modern PostgreSQL**, built on Python's gold-standard ecosystem pillars (`psycopg` / `libpq`, `pydantic` / `pydantic-core`, and lazy-loaded `typer` CLIs) while keeping `pgd.Table` models as lightweight `__slots__` objects. Every design decision below is an explicit architectural trade-off — not a lowest-common-denominator compromise.

## 1. One database, on purpose

`pgdorm` targets modern PostgreSQL only ([requirements](first-shift.md#requirements)). That buys modern features on day one with zero dialect translation overhead: `WITHOUT OVERLAPS` temporal constraints, `MERGE … RETURNING OLD/NEW`, `uuidv7()`, virtual generated columns, `NULLS NOT DISTINCT`, covering `INCLUDE` indexes, ICU collations (`pgd.Collate`), capability-gated `REPACK (CONCURRENTLY)`, and `UNNEST WITH ORDINALITY`. It also costs portability: if you need SQLite or MySQL, stop here.

- See it: [Ch. 6 · No Double Bookings](../story/06_temporal_bookings.md), [Ch. 13 · The Nightly Feed](../story/13_staging_and_merge_import.md).

## 2. 1-RTT pipelining and constant SQL shapes

Database latency in a real service was never bottlenecked on Python formatting SQL strings — it is dominated by network round trips, chatty query shapes, and redundant object hydration. Rewriting an ORM core behind a custom Rust FFI wall trades stack traces, debuggers, static analysis, free-threaded CPython readiness, and coding-agent navigability for opaque native panics and a platform-wheel build matrix, while still paying every extra network turnaround.

`pgdorm` fixes the wire and relational model instead, shipping as a 100% transparent, universal `py3-none-any` pure-Python wheel. It pipelines `BEGIN`, statements, coalesced transaction-scoped `set_config(..., true)` RLS context, 1-RTT batch partition creation (`create_partitions()`), 1-RTT CTE backfills (`backfill_batches()`), and `COMMIT` into a single `libpq` `Sync` over `psycopg` wherever data dependencies allow — creating an entire schema or running a staged `MERGE` import in **1 RTT**, and aggregating flat or nested HTTP JSON directly inside PostgreSQL via decorrelated CTEs (`pool.json()`, `JsonMode.SERVER` default).

Membership filters always emit `= ANY($1)` and bulk inserts (`pool.insert(rows)` / `pgd.insert_many()`) always emit `UNNEST(...) WITH ORDINALITY`, so PostgreSQL plans and caches **one** prepared statement per query shape forever.

## 3. Zero raw SQL, and SQL you can read

There is no `execute_raw` or `pgd.raw(...)`. Queries, DDL, catalog introspection, and migrations are typed Python, compiled deterministically into clause-per-line PostgreSQL SQL.

- See it: [Field Note 6 · Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md).

## 4. Structural SQL AST branch coverage — "tested iff proven in PostgreSQL"

**Tested inside PostgreSQL is `pgdorm`'s core differentiator.** 100% Python branch coverage stops at the database driver boundary: every SQL `WHERE`, `HAVING`, `CASE WHEN`, `COALESCE`, `NULLIF`, outer `JOIN`, `ON CONFLICT`, and `MERGE` branch runs inside PostgreSQL, invisible to `coverage.py`. Because `pgdorm` forbids raw SQL and compiles every query from a closed typed AST, your test suite proves four guarantees directly against live PostgreSQL with zero mocks:

- **Structural SQL AST branch coverage (`pytest --pgdorm-sql-cov`)**: computes a deterministic, `NOT NULL`-pruned branch catalog and probes every SQL branch directly in PostgreSQL — impossible in raw-SQL or string-templated ORMs — pinpointing missed SQL arms to exact Python callsites for both CI gates and agentic coding loops.
- **1-RTT wire budgets (`pool.trace()`)**: asserts exact network round trips (`tr.rtts == 1`) and constant prepared-statement shapes in CI, without probe interference.
- **Compile-time & live index proofs (`JoinLintError` + `pool.explain()`)**: rejects unindexed joins before anything hits the wire and asserts PostgreSQL uses your index under `pgd.ExplainOptions(disable_seqscan=True)`.
- **Zero-mock live wire & probe transcripts (`__wire__/` & `__probes__/`)**: executes every tutorial chapter against live PostgreSQL and diffs outputs, wire SQL, and coverage probes on every build.
- **Zero-lock `pg_temp` resets (`pgd.truncate()`)**: resets ephemeral staging and graph-algorithm working tables cleanly while refusing permanent tables at compile time.

- See it: [SQL Branch Coverage Guide](sql-branch-coverage.md), [Ch. 20 · Testing Your App](../story/20_testing_your_app.md).

## 5. Mistakes fail at import time

Schema and query rules are enforced before anything hits the wire:

- explicit `schema="..."` on every `pgd.Table` and `pgd.TypeTable`;
- explicit `on_delete` on every foreign key and `NULLS [NOT] DISTINCT` on nullable uniques;
- `<table_name>_id` primary keys and `IMMUTABLE` volatility checks on generated/index expressions;
- unindexed joins (`JoinLintError`) and full-table `UPDATE`/`DELETE` (`UnsafeDmlError`) refused until you opt in.

- See it: [House Rules & Error Fixes](house-rules-and-errors.md).

## 6. Online migrations and gradual schema coexistence

Versioned migrations are planned from your models, checked for lock hazards, and executed online (`CREATE INDEX CONCURRENTLY`, `NOT VALID` + `VALIDATE`, `AddUnique(using_index=...)`, `ReindexIndex(concurrently=True)`, and capability-gated `RepackTable(concurrently=True)`). Full catalog introspection tracks covering `INCLUDE` indexes, per-column opclasses, and ICU collations in zero extra RTTs. `pgdorm` is designed first for greenfield PostgreSQL services; teams adopting it beside an existing database can coexist in dedicated PostgreSQL schemas (`schema="..."`) and audit legacy tables before bringing them under typed models.

- See it: [Migrations Quickstart](migrations-quickstart.md), [Migration Cookbook](../migrations/cookbook.md), [When NOT to Use pgdorm](when-not-to-use.md), [Adopting Existing Databases](../assimilation/index.md).

## 7. Benchmarks, with the method shown

7 ORMs — including both a Rust-backed Python ORM and a native compiled Rust contender — run 17 workloads against live PostgreSQL through a wire proxy that counts every round trip, byte, hardware CPU instruction (client + PostgreSQL server), and Python heap allocation, with full contender implementations extracted side by side:

- **1-RTT wire dominance across multi-statement and nested workloads:** **17 of 17** wire round-trip wins or ties (**13 of 17** strictly fewer RTTs than every peer) and **14 of 17** lowest peak Python heap scores among Python ORMs, thanks to single-`Sync` transaction pipelining, constant `UNNEST` / `= ANY($1)` shapes, lightweight `__slots__` entities, and decorrelated CTE server-side JSON aggregation (`pool.json()`, `JsonMode.SERVER` default).
- **Pure Python beats Rust-core ORMs across real network traffic:** Because fixing protocol round trips and relational shapes beats shaving microseconds off SQL formatting behind an FFI boundary, `pgdorm` outperforms both chatty Python ORMs and Rust-core contenders across networked workloads — while staying 100% debuggable, agent-navigable pure Python (`py3-none-any`, zero FFI walls, zero platform-wheel matrices).
- **Honest trade-offs published alongside the wins:** `0 ms` localhost single-row CPU crossover against compiled Rust binaries (mitigated by `pgd.prepare()`) and repeated-PK session-cache workloads where Identity Map ORMs win are measured and documented explicitly.

> [!TIP]
> **Built for humans and coding agents (`pgdorm.codegraph`):** Strict schemas, zero raw SQL, and deterministic ASTs also power **`pgdorm-codegraph`** (built straight into `pgdorm`), indexing Python packages, `pgd.Table` models, migrations, and live Markdown docs directly inside PostgreSQL's disposable `_pgdc` schema — with Copy-on-Write worktree overlays, selective test execution (`pgdorm-codegraph test`), `schema` topology queries, architectural `audit` checks, Python Graphviz `viz` diagrams, and a **10-tool MCP server** ([Postgres CodeGraph](codegraph.md)).

- See it: [Benchmarks](../benchmarks/index.md), [Where pgdorm Does Not Win](../benchmarks/trade-offs.md).

## Where to go next

- Switching from another Python or SQL ORM? [Coming From Another ORM?](coming-from-other-orms.md) maps the vocabulary.
- Ready to run code? [Quickstart](first-shift.md) or [The Elephant Dormitory Prologue](../story/00_prologue.md).

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Quickstart](first-shift.md) | [When NOT to Use pgdorm →](when-not-to-use.md) |
<!-- /dorm:nav -->
