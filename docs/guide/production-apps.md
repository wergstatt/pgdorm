# Production Apps: Wiring, Observability & Boundaries

How to wire `pgdorm` into a real production web service: pool lifecycle, graceful shutdown, request-scoped RLS transactions, HTTP error mapping, structured telemetry, read-replica routing, and an honest look at what `pgdorm`'s typed AST can and cannot express.

---

## 1. FastAPI / Starlette `lifespan`, RLS & HTTP Error Mapping

Open **one** `pg.Pool` per worker process inside the ASGI `lifespan`, drain in-flight queries on shutdown (`pool.drain()` then `pool.close()`), inject the pool via `Depends(...)`, and map `pgdorm`'s structured exceptions to HTTP status codes once at the app boundary:

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#prod_fastapi_lifespan -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · prod_fastapi_lifespan"
from fastapi import Depends, FastAPI, Request  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    pool = await pg.Pool.connect("postgresql://postgres:dorm@localhost:5432/postgres")
    app.state.pool = pool
    try:
        yield
    finally:
        pool.drain()
        await pool.close()


def get_pool(request: Request) -> pg.Pool:
    pool: pg.Pool = request.app.state.pool
    return pool


type PoolDep = Annotated[pg.Pool, Depends(get_pool)]


def create_app() -> FastAPI:
    app = FastAPI(lifespan=lifespan)

    @app.exception_handler(pg.NoResultError)
    async def _not_found(_req: Request, _exc: pg.NoResultError) -> JSONResponse:
        return JSONResponse({"detail": "Not found"}, status_code=404)

    @app.exception_handler(pg.UniqueViolationError)
    async def _conflict(_req: Request, exc: pg.UniqueViolationError) -> JSONResponse:
        return JSONResponse({"detail": exc.constraint or "Already exists"}, status_code=409)

    @app.exception_handler(pg.OptimisticLockError)
    async def _stale(_req: Request, _exc: pg.OptimisticLockError) -> JSONResponse:
        return JSONResponse({"detail": "Concurrent edit conflict"}, status_code=409)

    @app.exception_handler(pg.RetryablePgError)
    async def _retryable(_req: Request, _exc: pg.RetryablePgError) -> JSONResponse:
        return JSONResponse({"detail": "Transient database contention"}, status_code=503)

    @app.get("/healthz")
    async def healthz(pool: PoolDep) -> dict[str, object]:
        report = await pg.doctor(pool)
        return {"ok": report.ok, "open_conns": pool.stats().connections_open}

    @app.get("/tenants/{tenant_id}/guests/{guest_id}")
    async def get_tenant_guest(tenant_id: str, guest_id: int, pool: PoolDep) -> dict[str, object]:
        async with pool.transaction(local_settings={"app.tenant_id": tenant_id}) as tx:
            guest = await tx.one(pg.select(Guest).where(Guest.guest_id == guest_id))
            return {"guest_id": guest.guest_id, "email": guest.email}

    return app
```
<!-- /dorm:test-code -->

> [!TIP]
> **Declarative RBAC & zero-boilerplate tenant scoping:** For multi-tenant apps with `pg.Role`, `pg.Grant`, and declarative `pg.Policy` tables, inject a zero-cost, PgBouncer-safe `pg.ScopedPool` (`pool.as_role(APP_ROLE, local_settings={...})`) or `pg.ScopedReadPool` directly via FastAPI `Depends` — or pass `role=APP_ROLE` to `pool.transaction(...)` / `pool.read_transaction(...)`. See **[Declarative RBAC & Row-Level Security](rbac-and-rls.md)**.

| `pgdorm` Exception | Suggested HTTP Status | Notes |
| :--- | :---: | :--- |
| `pg.NoResultError` | `404` | Raised by `pool.one(q)` when 0 rows match |
| `pg.UniqueViolationError` | `409` | Inspect `exc.constraint` for the exact unique index/constraint |
| `pg.OptimisticLockError` | `409` | Stale `xmin` on `pool.update_versioned(...)` |
| `pg.ForeignKeyViolationError` | `409` / `422` | Inspect `exc.constraint` |
| `pg.CheckViolationError` | `422` | Inspect `exc.constraint` |
| `pg.RetryablePgError` | `503` (or retry) | SQLSTATE `40001` / `40P01` — safe to retry the transaction |

> [!TIP]
> **Multi-worker servers (Uvicorn / Gunicorn):** `pg.Pool` owns a Tokio runtime and connection pool per process — always open it inside `lifespan` (after fork), never at module import time.

---

## 2. Observability (`TelemetryHook` & `pool.stats()`)

`pgdorm` ships zero built-in OpenTelemetry or logging adapters so its core wheel stays lean. Implement the 1-method `pgt.TelemetryHook` protocol (`on_flush(event: pgt.WireFlushInfo)`) to forward every wire `Sync` — with duration, statement count, and `.tag("area.op")` labels — to `logging`, Prometheus, or OpenTelemetry:

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#prod_telemetry_hook -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · prod_telemetry_hook"
_LOG = logging.getLogger("pgdorm.wire")


class StructuredLogHook:
    """Implements pgt.TelemetryHook: emits one structured log record per wire Sync."""

    def on_flush(self, event: pgt.WireFlushInfo) -> None:
        tags = [s.op_tag for s in event.statements if s.op_tag]
        _LOG.info(
            "pg.flush stmts=%d wall_ms=%.2f tags=%s",
            len(event.statements),
            event.wall_us / 1000.0,
            tags,
        )


# Attach at connect time or later:
# pool = await pg.Pool.connect(dsn, telemetry=StructuredLogHook())
# pool.set_telemetry(StructuredLogHook())
```
<!-- /dorm:test-code -->

For pool saturation gauges, scrape `pool.stats()` (`connections_open`, `connections_in_use`, `acquire_wait_us_total`, `prepared_hit_ratio`, `errors_total`).

For per-request round-trip budgets and tests, `async with pool.trace() as tr:` is isolated per coroutine via `contextvars` — concurrent tasks running under `asyncio.gather(...)` each observe strictly their own statements and RTT counts without cross-talk.

---

## 3. Read-Replica Routing (`Pool` + `ReadPool`)

Route writes through `pg.Pool` and read-only endpoints through a dedicated `pgt.ReadPool` pointed at your read replica. `ReadPool` enforces read-only queries at **both** static type-check time and the PostgreSQL wire layer (`BEGIN READ ONLY`):

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#prod_read_replica -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · prod_read_replica"
async def connect_primary_and_replica(
    writer_dsn: str, replica_dsn: str
) -> tuple[pg.Pool, pgt.ReadPool]:
    writer = await pg.Pool.connect(writer_dsn)
    reader = await pgt.ReadPool.connect(replica_dsn)
    return writer, reader
```
<!-- /dorm:test-code -->

---

## 4. App Testing (`conftest.py`)

For a copy-paste per-test `t_<hex>` schema isolation `conftest.py` (zero mocks, parallel-safe under `pytest-xdist`), see **[Chapter 20 — Testing Your App](../story/20_testing_your_app.md#1-per-test-schema-isolation-in-one-container)**.

---

## 5. Query Boundaries: What `pgdorm` Can & Cannot Express

`pgdorm` forbids raw SQL execution (`pg.raw` / `pool.execute_raw` do not exist). Here is the honest boundary for green-field teams:

| Capability | Supported? | How to express it in `pgdorm` |
| :--- | :---: | :--- |
| Standard PostgreSQL SQL (`SELECT`, joins, CTEs, `WITH RECURSIVE`, `LATERAL`, windows, `ROLLUP`/`CUBE`, `MERGE`, `RETURNING OLD/NEW`) | **Yes** | Typed query builders (see [Field Note 6](../story/field_notes_search_json_and_dml.md)) |
| Extension functions (`pg_trgm` `similarity()`, `postgis` `ST_DWithin()`, `pgcrypto`, etc.) | **Yes** | `pg.func("similarity", Guest.full_name, term, returns=float)` |
| Extension column types (`citext`, `ltree`, `vector(384)`, `geometry`, custom `DOMAIN`s) | **Yes** | `Annotated[str, pg.CustomType(pg_type="...")]` + `pgm.CreateExtension(name="...")` |
| Custom infix extension operators not built into `Col` (e.g. `pgvector` `<->` / `<=>`, PostGIS `&&`, `pg_trgm` `%`) | **No (sidecar)** | PostgreSQL GiST/GIN/HNSW operator classes require infix operators — calling an underlying function via `pg.func(...)` bypasses the index. Run those queries on a dedicated sidecar `psycopg` pool |
| Multi-dimensional PostgreSQL arrays (`int[][]`) & `JSONB` table columns | **No** | 1-D `list[T]` only; `pgdorm` forbids `JSONB`/`JSON` table columns (`SchemaLintError`) — model structured attributes as typed relational columns, Class-Table Inheritance (CTI subtype tables), or normalized typed child tables |
| Legacy `INHERITS` / Foreign Tables (`FDW`) / Stored-procedure `CALL` | **No** | Keep unmanaged in PostgreSQL or use a dedicated `psycopg` pool for those specific routines |

For a full, candid breakdown of architectural boundaries and workloads where another tool is a better fit, see **[When NOT to Use `pgdorm` & Known Limitations](when-not-to-use.md)**.

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← House Rules & Error Fixes](house-rules-and-errors.md) | [RBAC & Row-Level Security →](rbac-and-rls.md) |
<!-- /dorm:nav -->
