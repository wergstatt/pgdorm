# Building a Library on `pgdorm`

Shipping a reusable async Python package (`my-library[pgdorm]`) — such as a job queue, workflow checkpointer, auth extension, or event store — has different requirements from an application. Your library must **never** pollute the host app's global registry, **must** participate cleanly in the caller's transactions, and **must** behave predictably behind PgBouncer.

This guide covers the exact contracts for embedding `pgdorm` inside a downstream package.

---

## 1. Isolated `pgd.Registry()` & `FrozenRegistry`

Construct a private `pgd.Registry()`, register your library's tables into it, and call `.freeze()` to produce an immutable `FrozenRegistry` validated by `validate_schema_set`:

<!-- dorm:test-code tests/integration/docs/test_doc_quickstart_and_library.py#lib_registry -->
```python title="tests/integration/docs/test_doc_quickstart_and_library.py · lib_registry"
class Job(pgd.Table, schema="public"):
    job_id: pgd.Col[int] = pgd.pk()
    queue: pgd.Col[str] = pgd.col(index=True)
    payload: pgd.Col[str] = pgd.col()


class JobAttempt(pgd.Table, schema="public"):
    job_attempt_id: pgd.Col[int] = pgd.pk()
    job_id: pgd.Col[int] = pgd.fk(Job.job_id, on_delete=pgd.enums.OnDelete.NO_ACTION)


def build_registry() -> pgt.FrozenRegistry:
    reg = pgd.Registry()
    reg.register(Job, JobAttempt)
    return reg.freeze()


LIB_REGISTRY: pgt.FrozenRegistry = build_registry()
```
<!-- /dorm:test-code -->

Passing `LIB_REGISTRY` (or `list(LIB_REGISTRY.tables)`) to `pool.create_all(...)` or `MigrationApp` keeps your package's schema completely isolated from the host application's tables.

---

## 2. Accepting Caller Connections via `pgdorm.typing`

Never force host applications to hand your library a raw DSN and spin up a second connection pool. Accept the caller's `Pool` or active `Transaction` using the protocols in `pgdorm.typing` (see [Typing & Testing Reference](../reference/typing-and-testing.md)):

| Protocol / Type | Accepts | Use When |
| :--- | :--- | :--- |
| `ReadPool` | `Pool`, `Transaction` (read-only surface) | Read-only queries (`select`, `all`, `one`, `one_or_none`, `first`) — `from pgdorm.typing import ReadPool` |
| `ReadPipeline` | `ReadPool.pipeline()`, `ReadTransaction.pipeline()` | Batching read-only statements in 1 RTT — `from pgdorm.typing import ReadPipeline` |
| `Pool` | Top-level connection pool | Library manages its own transactions or pipelines |
| `ReadTransaction` | Active read-only transaction | Consistent multi-query reads inside caller's snapshot |
| `Transaction` | Active read/write transaction | Library mutations must commit/rollback atomically with caller's work |
| `ReadQuery[Row]` | `Select[Row]` | Helper functions that compose or execute read queries |
| `Executable[Row]` | `Select`, `Insert`, `Update`, `Delete`, `Merge` | Generic execution helpers accepting reads or writes |

<!-- dorm:test-code tests/integration/docs/test_doc_quickstart_and_library.py#lib_protocols -->
```python title="tests/integration/docs/test_doc_quickstart_and_library.py · lib_protocols"
async def get_job(conn: ReadPool | Transaction, job_id: int) -> Job | None:
    return await conn.one_or_none(pgd.select(Job).where(Job.job_id == job_id))


async def enqueue_job(tx: Transaction, queue: str, payload: str) -> Job:
    return await tx.one(pgd.insert(Job).values(Job(queue=queue, payload=payload)).returning(Job))
```
<!-- /dorm:test-code -->

Because `Transaction` satisfies `ReadPool`, `get_job(tx, ...)` and `get_job(pool, ...)` both type-check cleanly under a strict type checker.

---

## 3. Schema-Scoped Embedded Migrations

Isolate your library's tables into a dedicated PostgreSQL schema (`schema="my_lib"`) and run migrations programmatically inside your library's `async def setup(pool: pgd.Pool)` lifecycle hook using `pgdorm.migrate` (see [Migrations Runner Reference](../reference/migrations-runner.md)):

<!-- dorm:test-code tests/integration/docs/test_doc_quickstart_and_library.py#lib_migrations -->
```python title="tests/integration/docs/test_doc_quickstart_and_library.py · lib_migrations"
APP = MigrationApp(
    schemas=("my_lib", "public"),
    tables=LIB_REGISTRY.tables,
    schema="my_lib",
)


async def setup_library(pool: pgd.Pool, schema: str = "my_lib") -> None:
    await sync_schema(pool, tables=LIB_REGISTRY.tables, title="init_library", schema=schema)


async def ensure_no_drift(pool: pgd.Pool, schema: str = "my_lib") -> None:
    report = await check_drift(pool, tables=LIB_REGISTRY.tables, schema=schema)
    if not report.in_sync:
        raise RuntimeError(f"my_lib schema drift detected: {report}")
```
<!-- /dorm:test-code -->

For development or ephemeral test databases, `await sync_schema(pool, tables=LIB_REGISTRY.tables, schema="my_lib")` reconciles schema state directly without maintaining revision files.

---

## 4. Error Contracts & Retries

Catch specific `pgdorm` exceptions rather than parsing error strings (see [Errors & Linters Reference](../reference/errors-and-linters.md)):

- **`pgd.errors.UniqueViolationError`** (`23505`): Idempotent inserts or duplicate natural keys.
- **`pgd.errors.LockNotAvailableError`** (`55P03`): `NOWAIT` lock contention when claiming a resource.
- **`pgd.errors.RetryablePgError`** (`40001` serialization failure, `40P01` deadlock): Wrap retryable library operations in `pool.retry_transaction(...)`.
- **`pgd.errors.PostgresError`**: Base class for all server-returned PostgreSQL errors (exposes `.sqlstate`, `.message`, `.constraint_name`).

<!-- dorm:test-code tests/integration/docs/test_doc_quickstart_and_library.py#lib_idempotent -->
```python title="tests/integration/docs/test_doc_quickstart_and_library.py · lib_idempotent"
async def claim_idempotent(pool: pgd.Pool, job_id: int) -> bool:
    try:
        await pool.execute(
            pgd.insert(Job).values(Job(job_id=job_id, queue="default", payload=f"job:{job_id}"))
        )
    except pgd.errors.UniqueViolationError:
        return False
    return True
```
<!-- /dorm:test-code -->

---

## 5. Observability & PgBouncer Compatibility

### Telemetry (`TelemetryHook` & `set_telemetry`)

`pgdorm` ships zero built-in OpenTelemetry or logging adapters. Instead, host applications register a lightweight `TelemetryHook` via `pool.set_telemetry(hook)` or `Pool.connect(..., telemetry=hook)` (see [Runtime & Pool Reference](../reference/runtime-and-pool.md)). As a library author, attach `.tag("my_lib.<operation>")` to every query you build — `pgdorm` emits `/* op:my_lib.<operation> */` and forwards the tag to the host's telemetry hook automatically.

### `PoolMode` Capability Contract (`DIRECT` vs `TRANSACTION`)

Host applications frequently run behind PgBouncer or Supavisor in transaction-pooling mode (`Pool.connect(..., pool_mode=pgd.enums.PoolMode.TRANSACTION)`). Design your library against this capability matrix:

| Capability | `PoolMode.DIRECT` | `PoolMode.TRANSACTION` | Library Author Guidance |
| :--- | :--- | :--- | :--- |
| Standard queries & `tx.pipeline()` | Supported | Supported | Safe everywhere |
| `local_settings=` (`set_config(..., true)`) | Supported | Supported | Always use transaction-scoped settings |
| `pg_temp` staging (`temp=pgd.enums.OnCommit.DROP`) | Supported | Supported | Always use `OnCommit.DROP` (never `OnCommit.DELETE_ROWS`) |
| Prepared statements | Enabled by default | Optional (`prepared_statements=False`) | Works transparently with unnamed statements |
| Session-level `LISTEN / NOTIFY` | Supported | **Not supported** | Require a dedicated direct connection for listeners |
| Session advisory locks (`pg_advisory_lock`) | Supported | **Not safe** | Use transaction-scoped `pg_advisory_xact_lock` instead |

---

## 6. Downstream Pytest Harness (`pgdorm.testing`)

Install the optional `pgdorm[testing]` extra in your package's dev dependencies to reuse `pgdorm`'s zero-mock PostgreSQL test harness in your own `conftest.py` (see [Typing & Testing Reference](../reference/typing-and-testing.md)):

- **`PG18_IMAGE`** & **`postgres_container(...)`**: Launches a stock PostgreSQL container at the supported baseline (lazy-imports `testcontainers`).
- **`TemplateDatabase(dsn, tables=..., setup=...)`**: Runs schema creation and seed setup once on a session-scoped template database, then exposes `async with tpl.clone() as db:` for fast per-test isolated databases (with automatic schema fallback on `42501` and teardown connection-leak checks).
- **`isolated_db(dsn, tables=..., setup=...)`**: Single-test async context manager that provisions an isolated `TestDB` database (or fallback schema), warns on leaked connections at teardown, and cleans up automatically (`keep_on_failure=True` for debugging).
- **`reset_tables(pool, *tables, exclude=...)`**: Clears all rows from mutable tables in reverse foreign-key dependency order inside a single 1-RTT pipeline (skipping `TypeTable` and `read_only=True` tables, and nulling nullable self-FKs first).
- **`TestDB`**: Per-test isolated `Pool` subclass pinned to an isolated database or schema (`t_<hex>`) so parallel pytest workers never collide.
- **`assert_compiles(query, expected_sql)`**: Fast, zero-Docker unit assertion for verifying compiled SQL shapes.
- **`make_syrupy_extension(...)`**: Deterministic snapshot extension for pinning SQL and `EXPLAIN` plans in CI.

<!-- dorm:test-code tests/integration/docs/test_doc_quickstart_and_library.py#lib_conftest title="tests/conftest.py" -->
```python title="tests/conftest.py"
@pytest.fixture(scope="session")
def example_pg_dsn() -> Iterator[str]:
    with postgres_container(image=PG18_IMAGE) as pg_container:
        yield pg_container.get_connection_url()


@pytest.fixture
async def example_db(example_pg_dsn: str) -> AsyncIterator[TestDB]:
    schema = f"t_{uuid4().hex[:12]}"
    async with await pgd.Pool.connect(example_pg_dsn) as admin:
        await admin.create_schema(schema)
    try:
        async with await pgd.Pool.connect(example_pg_dsn, search_path=schema) as pool:
            test_db = TestDB(pool, schema=schema)
            await test_db.create_all(*LIB_REGISTRY.tables)
            yield test_db
    finally:
        async with await pgd.Pool.connect(example_pg_dsn) as admin:
            await admin.drop_schema(schema, cascade=True)
```
<!-- /dorm:test-code -->

---

## 7. Type-Checker Guarantees & Wheel Packaging

- **`py.typed` marker**: `pgdorm` ships strict inline PEP 561 type annotations across all pure-Python modules with zero `Any` leaks.
- **Strict type checkers**: The public API is fully annotated and checked in strict mode, so your type checker sees precise types without stubs or plugins.
- **Universal `py3-none-any` wheels**: `pgdorm` ships as a pure-Python universal wheel built on `psycopg`, `pydantic`, and lazy-loaded `typer` CLIs, supporting both standard (with optional `pgdorm[binary]`) and free-threaded `3.15t` CPython builds without custom native compilation.
