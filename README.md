# pgDormitory (`pgdorm`)

*The Python ORM that loves PostgreSQL unconditionally — weaving typed schemas, 1-RTT binary pipelining, SQL verification, lock-safe migrations, and codebase awareness into one compiled system.*

**[Documentation](https://pgdorm.wergstatt.eu/)** · **[Quickstart & Sandbox](https://pgdorm.wergstatt.eu/guide/first-shift/)** · **[Why pgdorm](https://pgdorm.wergstatt.eu/guide/why-pgdorm/)** · **[Benchmarks](https://pgdorm.wergstatt.eu/benchmarks/)** · **[Migrations](https://pgdorm.wergstatt.eu/migrations/)** · **[Cookbook](https://pgdorm.wergstatt.eu/cookbook/)** · **[When NOT to Use](https://pgdorm.wergstatt.eu/guide/when-not-to-use/)**

> Looking for runnable examples, live-verified wire transcripts, or the 60-second zero-install sandbox? Visit the [documentation site](https://pgdorm.wergstatt.eu/) — install with `uv add pgdorm` (see [Requirements](https://pgdorm.wergstatt.eu/guide/first-shift/#requirements)). This README intentionally contains no code blocks: it explains what has been missing in Python's PostgreSQL stack and why `pgdorm` weaves every piece together.

---

## What Has Been Missing

Engineers who push back on ORMs in Python are usually reacting to a real architectural fracture. Traditional stacks split PostgreSQL work across half a dozen disconnected islands that never truly understand one another:

- **Lowest-common-denominator models:** Multi-database ORMs reduce PostgreSQL to a generic SQL dialect. Once a team commits to PostgreSQL, its strongest relational capabilities — temporal `WITHOUT OVERLAPS` keys, `MERGE … RETURNING OLD/NEW`, `NULLS NOT DISTINCT`, `UNNEST WITH ORDINALITY`, declarative partitioning, row-level security, `LISTEN`/`NOTIFY`, and native binary `COPY` — become second-class plugins or hand-rolled strings.
- **Chatty sessions and hidden network behavior:** Stateful sessions, identity maps, and lazy attribute loads conceal when and how queries cross the wire. Applications quietly accumulate N+1 round trips, hold unnecessary object graphs in memory, and pollute prepared-statement caches with variable-length `IN ($1, $2, …)` shapes.
- **Stringly-typed raw SQL escapes:** The moment a query moves beyond basic CRUD, teams drop down to raw SQL strings. Static type checkers lose visibility, query linters stop working, and schema refactors turn into production surprises.
- **A verification blind spot at the driver boundary:** Even 100% Python test coverage stops before SQL executes. Every `WHERE`, `CASE`, `COALESCE`, outer `JOIN`, `ON CONFLICT`, and `MERGE` branch runs inside PostgreSQL completely unobserved — while mock-heavy or substitute-database test suites hide real planner choices, locks, and constraints.
- **Migrations detached from production operations:** Schema evolution lives in a separate tool that generates lock-blind DDL, relies on unverified raw-SQL scripts, and only discovers schema drift or blocking `ACCESS EXCLUSIVE` locks during a live deploy.
- **Opaque context for humans and coding agents:** Models, queries, migrations, wire behavior, and documentation drift into separate worlds, forcing developers — and AI coding agents — to guess how tables, foreign keys, indexes, and policies actually fit together.

---

## The Opinionated Ladder

`pgdorm` commits exclusively to modern PostgreSQL and replaces those disconnected islands with a single closed, typed architecture built on a **three-rung opinionated ladder**:

1. **Strong PostgreSQL-native defaults for the common path:** Zero boilerplate, strict 1-to-1 `snake_case` naming, explicit schemas on every table, auto-indexed foreign keys (`pgd.FkOptions`), database-enforced lookup tables (`pgd.TypeTable`), constant O(1) SQL shapes (`= ANY($1)`, `UNNEST`), 1-RTT wire pipelining, and a single-source `pgd.Registry`.
2. **Explicit, typed, lintable escape hatches when reality departs:** When a legitimate workload needs to leave the default path, `pgdorm` provides deliberate, auditable opt-outs — such as `pgd.logical_fk()`, `read_only=True`, `pgd.public_id(server_managed=False)`, `pgd.select_expr()`, `pgd.func()`, `pgd.cast()`, `pgd.Exclude`, `.allow_seq_scan()`, and `.allow_full_table()`. Guardrails stay visible in code review and static analysis instead of vanishing silently.
3. **Zero raw SQL — extend the typed AST instead:** Public raw-SQL execution (`execute_raw`, `query_raw`, `pgd.raw`, `RunSql`) does not exist by design. Keeping the AST closed is not dogma; it is the exact constraint that makes compile-time join linting, deterministic SQL shapes, lock-aware migration planning, and live SQL AST branch coverage mathematically possible.

---

## Why `pgdorm` Weaves All Five Pieces Together

Because schema definitions, query compilation, binary wire execution, testing oracles, and migration planning share one compiled Rust core and one typed relational model, each layer reinforces the others:

### 1. Typed PostgreSQL-Native Schema (`pgd.Table`, `pgd.TypeTable`, `pgd.Registry`)

Tables, constraints, indexes, and security rules are checked at import time before a single byte hits the network. Permanent tables enforce explicit schemas, `<table_name>_id` identity primary keys paired with `pgd.public_id()` UUIDv7 external identifiers, explicit `on_delete` and null-uniqueness semantics, `IntEnum` lookup tables (`pgd.TypeTable`) instead of fragile string discriminators, and typed `pgd.jsonb()` payloads rather than untyped blobs. Joins are index-enforced (`JoinLintError`), RBAC and Row-Level Security are declared alongside the schema (`pgd.Role`, `pgd.Grant`, `pgd.Policy`, `pgd.policy_of`), queries hydrate straight into Pydantic or `@dataclass` DTOs (`pgd.Create`, `pgd.Patch`, `Select.into()`), and `Registry.describe()` exposes structured metadata for introspection and tooling.

### 2. Deterministic Rust AST Compiler & 1-RTT Binary Wire Pipelining

SQL compilation, PostgreSQL v3 binary protocol framing, 1-RTT transaction pipelining (`tx.pipeline(commit=True)`), and wire-to-JSON transcoding (`pool.json()`) run in compiled Rust inside a single zero-dependency core wheel with free-threaded Python support. Because network round trips dominate real service latency, fusing multi-statement transactions into one wire flush with constant O(1) query shapes (`= ANY($1)`, `UNNEST`, `MERGE`), native binary `COPY` streaming, typed `LISTEN`/`NOTIFY` (`pgd.Channel`), and PgBouncer transaction-pooling support (`pgd.DualPool`) lets Python services stay fast and predictable. Models are lightweight `__slots__` objects — no hidden session, no identity map, and no surprise lazy loads.

### 3. Verification Built Into the Database Layer (`pgdorm.testing`)

The testing toolkit ships inside the same wheel with zero mocks and zero production overhead:

- **Structural SQL AST Branch Coverage** (`pytest --pgdorm-sql-cov`) compiles deterministic probes straight into PostgreSQL so untested `WHERE`, `CASE`, `COALESCE`, outer `JOIN`, `ON CONFLICT`, and `MERGE` arms surface right beside Python coverage.
- **Wire & Planner Guardrails** assert exact round-trip budgets (`pool.trace()`) and verify index choices directly against the PostgreSQL query planner (`pgd.ExplainPolicy`, `vet_plans`).
- **Graph-Aware Factories & Composable Matchers** (`make_factory`, `create`, `build`, `assert_matches`) build full multi-table fixture graphs and assert deep nested DTO trees cleanly against real PostgreSQL — making real database tests easier to write and maintain than mocks.

### 4. Self-Hosted Forward-Only Online Migrations (`pgdorm.migrate`)

Schema evolution lives inside the same typed system rather than an external bolt-on. Migrations record history in a self-hosted `_pgdorm` ledger with zero raw-SQL escape hatches (`RunSql` does not exist), inspect PostgreSQL lock modes up front, fail closed on table rewrites and destructive drops until explicitly opted in, choreograph online-safe expansion (`CONCURRENTLY`, `NOT VALID` + `VALIDATE`, batched 1-RTT backfills), verify live `pg_catalog` drift, and support schema-isolated coexistence alongside existing databases.

### 5. AI-Native Codebase & Schema Awareness

A closed, strictly typed ORM does not just help compilers and human reviewers — it gives coding agents ground truth instead of guesswork. The same engine powers **`pgdorm[codegraph]`**, a PostgreSQL-backed code and schema graph with Copy-on-Write worktree overlays, blast-radius analysis, and an MCP server/CLI, complemented by version-pinned bundled Agent Skills (`pgdorm skills install`) and machine-readable documentation (`/llms.txt`, `/llms-full.txt`).

---

## Trade-Offs, Trust & How It Is Built

Strong opinions always carry clear trade-offs. `pgdorm` intentionally says **no** to multi-database portability, synchronous runtimes, stateful identity maps, untyped document schemas, and raw SQL strings. Before adopting it, read the candid guides on [When NOT to Use `pgdorm`](https://pgdorm.wergstatt.eu/guide/when-not-to-use/) and [Trade-Offs & Design Choices](https://pgdorm.wergstatt.eu/benchmarks/trade-offs/).

`pgdorm` is designed around explicit architectural invariants and built heavily with coding agents — which raises the right question for a pre-v1 database library: why trust it? Not on anyone's word, but because the verification bar is executable and non-negotiable. Every commit runs against live PostgreSQL and PgBouncer with zero mocks: strict static typing, enforced package boundaries, code-health budgets, full Python and Rust core coverage, wire round-trip budgets, live `EXPLAIN` index proofs, and dogfooded SQL AST branch coverage. The mechanical oracles built to keep both coding agents and late-night humans honest are the exact same tools shipped in the wheel for your own application.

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
