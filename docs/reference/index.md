# Reference

Hand-crafted API reference covering every public export of `pgdorm`, `pgdorm.typing`, `pgdorm.migrate`, `pgdorm.testing`, and the `pgdorm` CLI. Signatures are checked against the source on every build, and symbol coverage is verified bidirectionally against each package's `__all__`.

For concepts, tutorials, and end-to-end walkthroughs, start with [First Shift](../guide/first-shift.md) or [The Elephant Dormitory Story](../story/index.md).

## Layered Public Packages

| Package | Purpose | Reference Page |
| :--- | :--- | :--- |
| `pgdorm` | Core ORM surface: models, types, query/DML builders, expressions, runtime pool, and typed exceptions | [Models & Types](models-and-types.md), [Queries & DML](queries-and-dml.md), [Expressions & Functions](expressions-and-functions.md), [Runtime & Pool](runtime-and-pool.md), [Errors & Linters](errors-and-linters.md) |
| `pgdorm.typing` | Strictly typed protocols, type aliases, and helper types (zero runtime helper functions) | [Typing](typing-and-testing.md) |
| `pgdorm.migrate` | Online schema migrations, AST diffing, lock-timeout guards, and drift verification | [Runner](migrations-runner.md), [Snapshots & Diff](migrations-snapshots-and-diff.md), [Ops](migrations-ops.md) |
| `pgdorm.testing` | Zero-mock test helpers, PostgreSQL container factories, and schema isolation fixtures | [Testing](typing-and-testing.md) |
| `pgdorm.codegraph` | Built-in PostgreSQL-backed code graph extractor, Typer CLI (`pgdorm-codegraph`), and 10-tool MCP server | [Postgres CodeGraph Guide](../guide/codegraph.md), [`pgdorm-codegraph` CLI](cli.md#pgdorm-codegraph) |
| `pgdorm` CLI | Built-in Typer migration runner, schema inspection, skills installer, and `doctor` diagnostics | [CLI](cli.md) |

## Type-Checker Guarantees

The public API is written in modern, fully annotated Python and checked in strict mode, so standard type checkers infer precise types with no stubs or plugins.

All `Table` subclasses are slot-backed (`__slots__`, zero `__dict__`), query builders propagate row and column types through `Select[T]`, `Executable[RetT]`, and `ReadQuery[RetT]`, and read-only pools (`ReadPool` / `ReadTransaction`) statically reject write statements at type-check time.

## Machine-Readable Indexes

- **[`llms.txt`](https://pgdorm.wergstatt.eu/llms.txt)** — curated `llmstxt.org` site map linking directly to raw Markdown twins for AI assistants and agents.
- **[`llms-full.txt`](https://pgdorm.wergstatt.eu/llms-full.txt)** — single-file concatenated Quickstart, House Rules, When NOT to Use `pgdorm`, and complete API Reference with decorative markup stripped.
- **Per-page `.md` twins** — every page serves a clean Markdown twin (replace a trailing `/` with `.md`, or append `index.md` on section indexes, e.g. `reference/models-and-types.md` and `reference/index.md`; also advertised via `<link rel="alternate" type="text/markdown">` and the page's **Markdown** action menu).

## Reference Pages

1. **[Dormitory Schema (Full Example)](dormitory-schema.md)** — complete 4-schema PostgreSQL showcase (`core`, `desk`, `ops`, `security`) with full SVG ERD, table-to-feature matrix, and `pgd.Registry` manifest.
2. **[Models & Types](models-and-types.md)** — `Table`, `TypeTable`, `Col`, column/constraint descriptors (`pk`, `public_id`, `partition_key`, `constraint_name`, `index_name`), `Registry`, `Create`/`Patch` DTOs, PostgreSQL type markers, `Range`, FTS types, ERD export, and version helpers.
3. **[Queries & DML](queries-and-dml.md)** — `select`, `Select.include`, `insert`, `insert_many`, `update`, `delete`, `merge`, `RETURNING`, CTEs, `LATERAL` joins, set operations, subqueries, `compile`, `prepare`, and `ResultRow`.
4. **[Expressions & Functions](expressions-and-functions.md)** — `Expr`, `OrderSpec`, `param`, `lit`, `func`, `cast`, `case`, aggregates, grouping sets, window functions & frames, full-text search, and JSON aggregation helpers.
5. **[Runtime & Pool](runtime-and-pool.md)** — `Pool`, `PoolConfig`, `ReadPool`, `Connection`, `Transaction`, `Pipeline`, `RowStream`, `Listener`, `ExplainPlan`, `Trace`, `TelemetryHook`, and `doctor`.
6. **[Errors & Linters](errors-and-linters.md)** — `PgdormError` hierarchy, schema/join/DML linters, and typed PostgreSQL SQLSTATE exceptions with retryability rules.
7. **[Typing](typing-and-testing.md)** — Public protocols, type aliases, and generic bounds in `pgdorm.typing`.
8. **[Migrations: Runner & Ledger](migrations-runner.md)** · **[Snapshots & Diff](migrations-snapshots-and-diff.md)** · **[Operations](migrations-ops.md)** — `pgdorm.migrate` execution lifecycle, `pg_catalog` snapshots, and typed `MigrationOp`s.
9. **[Testing](typing-and-testing.md)** — `pgdorm.testing` container helpers and database fixtures.
10. **[CLI](cli.md)** — `pgdorm` command-line subcommands and flags.
