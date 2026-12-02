# Reference

Hand-crafted API reference covering every public export of `pgdorm`, `pgdorm.typing`, `pgdorm.migrate`, `pgdorm.testing`, and the `pgdorm` CLI. Signatures are checked against Python 3.15 syntax on every build, and symbol coverage is verified bidirectionally against each package's `__all__`.

For concepts, tutorials, and end-to-end walkthroughs, start with [First Shift](../guide/first-shift.md) or [The Elephant Dormitory Story](../story/index.md).

## Layered Public Packages

| Package | Purpose | Reference Page |
| :--- | :--- | :--- |
| `pgdorm` | Core ORM surface: models, types, query/DML builders, expressions, runtime pool, and typed exceptions | [Models & Types](models-and-types.md), [Queries & DML](queries-and-dml.md), [Expressions & Functions](expressions-and-functions.md), [Runtime & Pool](runtime-and-pool.md), [Errors & Linters](errors-and-linters.md) |
| `pgdorm.typing` | Strictly typed protocols, type aliases, and helper types (zero runtime helper functions) | [Typing](typing-and-testing.md) |
| `pgdorm.migrate` | Online schema migrations, AST diffing, lock-timeout guards, and rollback planning | [Migrations](migrations-and-assimilation.md) |
| `pgdorm.testing` | Zero-mock test helpers, PostgreSQL 18+ container factories, and schema isolation fixtures | [Testing](typing-and-testing.md) |
| `pgdorm` CLI | Command-line migration runner, schema inspection, and `doctor` diagnostics | [CLI](cli.md) |

## Type-Checker Guarantees

`pgdorm` targets **Python 3.15+** natively (PEP 649 deferred annotations, PEP 695 `type` aliases, PEP 800 `@typing.disjoint_base`, PEP 810 `lazy import`, built-in `frozendict`) and is continuously verified against both:

- **`ty --error unused-ignore-comment`**
- **`mypy --strict`**

All `Table` subclasses are slot-backed (`__slots__`, zero `__dict__`), query builders propagate row and column types through `Select[T]`, `Executable[RetT]`, and `ReadQuery[RetT]`, and read-only pools (`ReadPool` / `ReadTransaction`) statically reject write statements at type-check time.

## Machine-Readable Indexes

- [`/pgdorm/llms.txt`](../llms.txt) — Concise site map and API overview for LLM agents
- [`/pgdorm/llms-full.txt`](../llms-full.txt) — Full concatenated documentation corpus

## Reference Pages

1. **[Models & Types](models-and-types.md)** — `Table`, `TypeTable`, `Col`, column/constraint descriptors, `Registry`, `Create`/`Patch` DTOs, PostgreSQL type markers, `Range`, JSON/FTS types, ERD export, and version helpers.
2. **[Queries & DML](queries-and-dml.md)** — `select`, `insert`, `insert_many`, `insert_subtype`, `update`, `delete`, `merge`, `RETURNING`, CTEs, `LATERAL` joins, set operations, subqueries, `compile`, `prepare`, and `ResultRow`.
3. **[Expressions & Functions](expressions-and-functions.md)** — `Expr`, `OrderSpec`, `param`, `lit`, `func`, `cast`, `case`, aggregates, grouping sets, window functions & frames, full-text search, and JSONB/SQL-JSON helpers.
4. **[Runtime & Pool](runtime-and-pool.md)** — `Pool`, `ReadPool`, `Connection`, `Transaction`, `Pipeline`, `RowStream`, `ArrowStream`, `SplitResult`, `Listener`, `ExplainPlan`, `Trace`, `TelemetryHook`, and `doctor`.
5. **[Errors & Linters](errors-and-linters.md)** — `PgdormError` hierarchy, schema/join/DML linters, and typed PostgreSQL SQLSTATE exceptions with retryability rules.
6. **[Typing](typing-and-testing.md)** — Public protocols, type aliases, and generic bounds in `pgdorm.typing`.
7. **[Migrations](migrations-and-assimilation.md)** — `pgdorm.migrate` schema snapshots, diffs, operations, and online migration runner.
8. **[Testing](typing-and-testing.md)** — `pgdorm.testing` container helpers and database fixtures.
9. **[CLI](cli.md)** — `pgdorm` command-line subcommands and flags.
