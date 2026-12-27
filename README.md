# pgDormitory (`pgdorm`)

*The pure-Python antidote to "rewrite everything in Rust" ORMs — weaving typed PostgreSQL schemas, 1-RTT binary pipelining, server-side JSON aggregation, SQL AST branch verification, lock-safe migrations, and codebase awareness into one transparent `py3-none-any` system.*

**[Documentation](https://pgdorm.wergstatt.eu/)** · **[Quickstart & Sandbox](https://pgdorm.wergstatt.eu/guide/first-shift/)** · **[Why pgdorm](https://pgdorm.wergstatt.eu/guide/why-pgdorm/)** · **[Benchmarks](https://pgdorm.wergstatt.eu/benchmarks/)** · **[Migrations](https://pgdorm.wergstatt.eu/migrations/)** · **[Cookbook](https://pgdorm.wergstatt.eu/cookbook/)** · **[When NOT to Use](https://pgdorm.wergstatt.eu/guide/when-not-to-use/)**

> Looking for runnable examples, live-verified wire transcripts, or the 60-second zero-install sandbox? Visit the [documentation site](https://pgdorm.wergstatt.eu/) — install with `uv add pgdorm` (or `uv add "pgdorm[binary]"` for bundled `libpq`; see [Requirements](https://pgdorm.wergstatt.eu/guide/first-shift/#requirements)). This README intentionally contains no code blocks: it explains what has been missing in Python's PostgreSQL stack and why `pgdorm` weaves every piece together.

---

## What Has Been Missing

Engineers who push back on ORMs in Python are usually reacting to two real architectural failures:

1. **Database latency was never bottlenecked on Python formatting SQL strings — you do not need to "oxidize" your ORM core behind an opaque Rust FFI wall.** Rewriting an ORM engine in Rust still pays every network round trip, prepared-statement cache miss, and chatty hydration pattern while trading Python stack traces, debuggers, static analysis, and coding-agent transparency for opaque native panics and a platform-wheel build matrix. `pgdorm` fixes the wire and relational model instead, standing on Python's gold-standard ecosystem pillars — `psycopg` (`libpq`), `pydantic` (`pydantic-core`), and lazy-loaded `typer` CLIs — while keeping `pgd.Table` models as lightweight, zero-`__dict__` `__slots__` objects. Across the live 7-ORM [Benchmarks](https://pgdorm.wergstatt.eu/benchmarks/), this 100% pure-Python universal wheel (`py3-none-any`, Python 3.14+ and free-threaded `3.15t`) holds **17 of 17** wire round-trip wins or ties, **14 of 17** lowest peak Python heap scores, and beats both chatty Python ORMs and Rust-core (PyO3 and native compiled Rust) contenders across real network traffic — proving where the real cost lived all along: chatty multi-round-trip protocols, variable-length `VALUES`/`IN` statement churn, stateful session and Identity-Map overhead, redundant Python object hydration on read-only JSON endpoints, and lowest-common-denominator SQL dialects that leave PostgreSQL's strongest relational features (`WITHOUT OVERLAPS`, `MERGE … RETURNING OLD/NEW`, `NULLS NOT DISTINCT`, `UNNEST WITH ORDINALITY`, declarative partitioning, row-level security, `LISTEN`/`NOTIFY`, native binary `COPY`) behind.
2. **100% Python test coverage is an illusion once an application talks to a database.** Even 100% Python branch coverage stops at the driver boundary. Every `WHERE`, `CASE`, `COALESCE`, outer `JOIN`, `ON CONFLICT`, and `MERGE` branch runs inside PostgreSQL completely unobserved — while stringly-typed raw SQL escapes blind static type checkers and query linters, mock-heavy or substitute-database tests hide real planner choices and locks, lock-blind migrations discover blocking `ACCESS EXCLUSIVE` locks only during a live deploy, and fragmented tooling forces both humans and coding agents to guess how tables, foreign keys, indexes, and policies fit together.

---

## The Opinionated Ladder

`pgdorm` commits exclusively to modern PostgreSQL and replaces those disconnected islands with a single closed, typed architecture built on a **three-rung opinionated ladder**:

1. **Strong PostgreSQL-native defaults for the common path:** Zero boilerplate, strict 1-to-1 `snake_case` naming, explicit schemas on every table, auto-indexed foreign keys (`pgd.FkOptions`), database-enforced lookup tables (`pgd.TypeTable`), constant O(1) SQL shapes (`= ANY($1)`, `UNNEST`), 1-RTT wire pipelining, server-aggregated JSON (`JsonMode.SERVER`), and a single-source `pgd.Registry`.
2. **Explicit, typed, lintable escape hatches when reality departs:** When a legitimate workload needs to leave the default path, `pgdorm` provides deliberate, auditable opt-outs — such as `pgd.logical_fk()`, `read_only=True`, `pgd.public_id(server_managed=False)`, `pgd.select_expr()`, `pgd.func()`, `pgd.cast()`, `pgd.Exclude`, `.allow_seq_scan()`, `.allow_full_table()`, and `JsonMode.CLIENT`. Guardrails stay visible in code review and static analysis instead of vanishing silently.
3. **Zero raw SQL — extend the typed AST instead:** Public raw-SQL execution (`execute_raw`, `query_raw`, `pgd.raw`, `RunSql`) does not exist by design. Keeping the AST closed is not dogma; it is the exact constraint that makes compile-time join linting, deterministic SQL shapes, lock-aware migration planning, and 100% live SQL AST branch coverage mathematically possible.

---

## Why `pgdorm` Weaves All Five Pieces Together

Because schema definitions, query compilation, 1-RTT pipelined execution, testing oracles, and migration planning share one pure-Python engine and one typed relational model, each layer reinforces the others:

### 1. Typed PostgreSQL-Native Schema (`pgd.Table`, `pgd.TypeTable`, `pgd.Registry`)

Tables, constraints, indexes, and security rules are checked at import time before a single byte hits the network. Permanent tables enforce explicit schemas, `<table_name>_id` identity primary keys paired with `pgd.public_id()` UUIDv7 external identifiers, explicit `on_delete` and null-uniqueness semantics, `IntEnum` lookup tables (`pgd.TypeTable`) instead of fragile string discriminators, inline `pgd.generated()` virtual/stored columns and `pgd.partition_key()` partitioning, and typed `pgd.jsonb()` payloads rather than untyped blobs. Joins are index-enforced (`JoinLintError`), RBAC and Row-Level Security are declared alongside the schema (`pgd.Role`, `pgd.Grant`, `pgd.Policy`, `pgd.policy_of`), queries hydrate straight into Pydantic `BaseModel` (with `validation_alias` and `AliasChoices`) or `@dataclass` DTOs (`pgd.Create`, `pgd.Patch`, `Select.into()`), and `Registry.describe()` exposes structured metadata for introspection and tooling.

### 2. Pure-Python AST Compiler & 1-RTT `psycopg` Binary Pipelining

By committing 100% to modern PostgreSQL and building on `psycopg` (`libpq 18+` with optional `pgdorm[binary]` Cython wheels, or pure `psycopg` + system `libpq` on free-threaded Python `3.15t`) and `pydantic` (`pydantic-core`), `pgdorm` ships as a universal pure-Python `py3-none-any` wheel (Python 3.14+, free-threaded `3.15t`) with zero FFI walls, zero opaque native panics, and zero platform-wheel matrices — giving humans, type checkers, debuggers, and coding agents one transparent Python codebase end to end. Fusing multi-statement transactions into single-flush 1-RTT `conn.pipeline()` batches (`tx.pipeline(commit=True)`), emitting constant O(1) query shapes (`= ANY($1)`, `UNNEST`, `MERGE`, unified `pool.insert(rows)`), assembling flat and nested JSON responses directly in PostgreSQL via decorrelated CTEs (`pool.json()`, defaulting to `JsonMode.SERVER` with `JsonMode.CLIENT` opt-in), streaming native binary `COPY`, typing `LISTEN`/`NOTIFY` (`pgd.Channel`), and supporting PgBouncer transaction pooling (`pgd.DualPool`) keep Python services fast and predictable. Models are lightweight `__slots__` objects — no hidden session, no identity map, and no surprise lazy loads.

### 3. Verification Built Into the Database Layer (`pgdorm.testing`)

The zero-mock testing toolkit ships inside the same wheel with zero production overhead:

- **Structural SQL AST Branch Coverage** (`pytest --pgdorm-sql-cov`) compiles deterministic probes straight into PostgreSQL so untested `WHERE`, `CASE`, `COALESCE`, outer `JOIN`, `ON CONFLICT`, and `MERGE` arms surface right beside Python coverage.
- **Wire & Planner Guardrails** assert exact round-trip, statement, and SQL-shape budgets (`assert_wire`, `pool.trace()`) and verify index choices directly against the PostgreSQL query planner (`pgd.ExplainPolicy`, `vet_plans`).
- **Sub-100 ms Local PostgreSQL, Factories & Composable Matchers** (`NativePgCluster`, `make_db_fixtures`, `make_factory`, `create`, `build`, `assert_matches`) auto-discover local PostgreSQL binaries (with automatic Docker fallback), clone isolated test databases in milliseconds (or run single-connection rollback isolation), build multi-table fixture graphs, and assert deep nested DTO trees cleanly against real PostgreSQL.

### 4. Self-Hosted Forward-Only Online Migrations (`pgdorm.migrate`)

Schema evolution lives inside the same typed system rather than an external bolt-on, complete with a built-in lazy-loaded `typer` CLI (`pgdorm`). Migrations record history in a self-hosted `_pgdm` ledger with zero raw-SQL escape hatches (`RunSql` does not exist), inspect PostgreSQL lock modes up front, fail closed on table rewrites and destructive drops until explicitly opted in, choreograph online-safe expansion (`CONCURRENTLY`, `NOT VALID` + `VALIDATE`, batched 1-RTT backfills), verify live `pg_catalog` drift, and support schema-isolated coexistence alongside existing databases.

### 5. AI-Native Codebase & Schema Awareness

A closed, strictly typed pure-Python ORM does not just help compilers and human reviewers — it gives coding agents ground truth instead of guesswork. Built directly into `pgdorm`, **`pgdorm.codegraph`** (`pgdorm-codegraph`) stores a PostgreSQL-backed code and schema graph in the disposable `_pgdc` schema with Copy-on-Write worktree overlays, selective test execution (`pgdorm-codegraph test`), blast-radius analysis, and a 10-tool MCP server and CLI, complemented by version-pinned bundled Agent Skills (`pgdorm skills install`) and machine-readable documentation (`/llms.txt`, `/llms-full.txt`).

---

## Trade-Offs, Trust & How It Is Built

Strong opinions always carry clear trade-offs. `pgdorm` intentionally says **no** to multi-database portability, synchronous runtimes, stateful identity maps, untyped document schemas, and raw SQL strings. Before adopting it, read the candid guides on [When NOT to Use `pgdorm`](https://pgdorm.wergstatt.eu/guide/when-not-to-use/) and [Trade-Offs & Design Choices](https://pgdorm.wergstatt.eu/benchmarks/trade-offs/).

`pgdorm` is designed around explicit architectural invariants and built heavily with coding agents — which raises the right question for a pre-v1 database library: why trust it? Not on anyone's word, but because the verification bar is executable and non-negotiable. Every commit runs against live PostgreSQL and PgBouncer with zero mocks: strict static typing, enforced package boundaries, code-health budgets, live Hypothesis property oracles, 100% Python statement and branch coverage, wire round-trip budgets, live `EXPLAIN` index proofs, and 100% dogfooded SQL AST branch coverage. The mechanical oracles built to keep both coding agents and late-night humans honest are the exact same tools shipped in the wheel for your own application.

Nobody should move a mission-critical production database onto a pre-v1 ORM on faith. If this philosophy resonates, explore the runnable sandbox or read-only Postgres Hygiene Auditor in the [Quickstart](https://pgdorm.wergstatt.eu/guide/first-shift/), try it on a side project or isolated schema, and [open an issue](https://gitlab.com/wergstatt/pgdorm/-/issues) wherever it falls short.

---

## Explore the Documentation

| Looking for… | Start here |
| :--- | :--- |
| **Install, sandbox & philosophy** | [Quickstart & 60s Sandbox](https://pgdorm.wergstatt.eu/guide/first-shift/) · [Why `pgdorm`?](https://pgdorm.wergstatt.eu/guide/why-pgdorm/) · [When NOT to Use](https://pgdorm.wergstatt.eu/guide/when-not-to-use/) |
| **Hands-on narrative tour** | [The Elephant Dormitory Story](https://pgdorm.wergstatt.eu/story/) · [Dormitory Schema (Full ERD)](https://pgdorm.wergstatt.eu/reference/dormitory-schema/) |
| **Lock-safe online migrations** | [The Renovations Story](https://pgdorm.wergstatt.eu/migrations/) · [Migrations Quickstart](https://pgdorm.wergstatt.eu/guide/migrations-quickstart/) · [Migration Cookbook](https://pgdorm.wergstatt.eu/migrations/cookbook/) |
| **Testing, coverage & guardrails** | [SQL Branch Coverage](https://pgdorm.wergstatt.eu/guide/sql-branch-coverage/) · [Testing Your App](https://pgdorm.wergstatt.eu/story/20_testing_your_app/) · [House Rules & Error Fixes](https://pgdorm.wergstatt.eu/guide/house-rules-and-errors/) |
| **Production recipes & security** | [Cookbook](https://pgdorm.wergstatt.eu/cookbook/) · [Production Apps](https://pgdorm.wergstatt.eu/guide/production-apps/) · [Declarative RBAC & RLS](https://pgdorm.wergstatt.eu/guide/rbac-and-rls/) · [Cloud PostgreSQL](https://pgdorm.wergstatt.eu/guide/cloud-postgres/) |
| **Benchmarks & comparing stacks** | [Benchmarks](https://pgdorm.wergstatt.eu/benchmarks/) · [Trade-Offs](https://pgdorm.wergstatt.eu/benchmarks/trade-offs/) · [Package Footprint](https://pgdorm.wergstatt.eu/benchmarks/package-footprint/) · [Coming From Another ORM](https://pgdorm.wergstatt.eu/guide/coming-from-other-orms/) · [Schema Coexistence](https://pgdorm.wergstatt.eu/assimilation/) |
| **Reference & AI tooling** | [API Reference](https://pgdorm.wergstatt.eu/reference/) · [CLI & Skills Reference](https://pgdorm.wergstatt.eu/reference/cli/) · [Postgres CodeGraph](https://pgdorm.wergstatt.eu/guide/codegraph/) · [`/llms.txt`](https://pgdorm.wergstatt.eu/llms.txt) · [`/llms-full.txt`](https://pgdorm.wergstatt.eu/llms-full.txt) |
| **Architecture & licensing** | [Backstage Architecture](https://pgdorm.wergstatt.eu/backstage/architecture/) · [Stability & SemVer](https://pgdorm.wergstatt.eu/guide/stability-and-semver/) · [MIT License](https://gitlab.com/wergstatt/pgdorm/-/blob/main/LICENSE) |
