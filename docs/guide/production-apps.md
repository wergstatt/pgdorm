# Production Apps: Wiring, Observability & Boundaries

How to wire `pgdorm` into a real production web service: pool lifecycle, graceful shutdown, request-scoped RLS transactions, HTTP error mapping, structured telemetry, read-replica routing, and an honest look at what `pgdorm`'s typed AST can and cannot express.

---

## 1. FastAPI / Starlette `lifespan`, Typed Responses & HTTP Error Mapping

Open **one** `pgd.Pool` per worker process inside the ASGI `lifespan`, drain in-flight queries on shutdown (`pool.drain()` then `await pool.close()`), inject the pool via `Depends(...)`, map `pgdorm`'s structured exceptions to HTTP status codes once at the app boundary, and return typed Pydantic `BaseModel` or `pgd.Table` responses — never hand-assembled `dict[str, object]` payloads:

<!-- dorm:test-code tests/integration/docs/test_doc_quickstart_and_library.py#prod_fastapi_lifespan -->
```python title="tests/integration/docs/test_doc_quickstart_and_library.py · prod_fastapi_lifespan"
from fastapi import Depends, FastAPI, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel


class HealthResponse(BaseModel):
    ok: bool
    open_conns: int
    prepared_hit_ratio: float


class GuestSummaryOut(BaseModel):
    guest_id: int
    email: str
    full_name: str


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    pool = await pgd.Pool.connect("postgresql://postgres:dorm@localhost:5432/postgres")
    app.state.pool = pool
    try:
        yield
    finally:
        pool.drain()
        await pool.close()


def get_pool(request: Request) -> pgd.Pool:
    pool: pgd.Pool = request.app.state.pool
    return pool


type PoolDep = Annotated[pgd.Pool, Depends(get_pool)]


def create_app() -> FastAPI:
    app = FastAPI(lifespan=lifespan)

    @app.exception_handler(pgd.errors.NoResultError)
    async def _not_found(_req: Request, _exc: pgd.errors.NoResultError) -> JSONResponse:
        return JSONResponse({"detail": "Not found"}, status_code=404)

    @app.exception_handler(pgd.errors.UniqueViolationError)
    async def _conflict(_req: Request, exc: pgd.errors.UniqueViolationError) -> JSONResponse:
        return JSONResponse({"detail": exc.constraint_name or "Already exists"}, status_code=409)

    @app.exception_handler(pgd.errors.OptimisticLockError)
    async def _stale(_req: Request, _exc: pgd.errors.OptimisticLockError) -> JSONResponse:
        return JSONResponse({"detail": "Concurrent edit conflict"}, status_code=409)

    @app.exception_handler(pgd.errors.RetryablePgError)
    async def _retryable(_req: Request, _exc: pgd.errors.RetryablePgError) -> JSONResponse:
        return JSONResponse({"detail": "Transient database contention"}, status_code=503)

    @app.get("/healthz")
    async def healthz(pool: PoolDep) -> HealthResponse:
        report = await pgd.doctor(pool)
        stats = pool.stats()
        return HealthResponse(
            ok=report.ok,
            open_conns=stats.connections_open,
            prepared_hit_ratio=stats.prepared_hit_ratio,
        )

    @app.get("/tenants/{tenant_id}/guests/{guest_id}")
    async def get_tenant_guest(tenant_id: str, guest_id: int, pool: PoolDep) -> GuestSummaryOut:
        async with pool.read_transaction(
            pgd.TxOptions(local_settings={"app.tenant_id": tenant_id})
        ) as tx:
            return await tx.one(
                pgd.select(DormGuest)
                .columns(DormGuest.guest_id, DormGuest.email, DormGuest.full_name)
                .where(DormGuest.guest_id == guest_id)
                .into(GuestSummaryOut)
            )

    return app
```
<!-- /dorm:test-code -->

### Idiomatic Typed FastAPI Routes (Zero Raw Dicts or Tuple Unpacking)

Combine `pgd.Create[T]`, `pgd.Patch[T]`, direct `pgd.Table` return types (automatically redacting `secret=True` columns), `Select.columns(..., expr.alias(...)).into(ResponseModel)`, `pool.pipeline()`, and zero-hydration `pool.json_one()` so every route is statically typed end-to-end:

<!-- dorm:test-code tests/integration/docs/test_doc_quickstart_and_library.py#prod_fastapi_typed_routes -->
```python title="tests/integration/docs/test_doc_quickstart_and_library.py · prod_fastapi_typed_routes"
class PatchGuestOut(BaseModel):
    guest_id: int
    email: str
    phone: str | None


class ScoreOut(BaseModel):
    guest_id: int
    email: str
    email_len: int


class GuestDashboardOut(BaseModel):
    guest: GuestSummaryOut
    review_count: int


def register_typed_guest_routes(app: FastAPI) -> None:
    @app.post("/guests", status_code=201)
    async def create_guest(body: pgd.Create[DormGuest], pool: PoolDep) -> DormGuest:
        # Table.__get_pydantic_core_schema__ serializes Guest directly and auto-redacts secret=True.
        return await pool.one(pgd.insert(DormGuest).values(body).returning(DormGuest))

    @app.patch("/guests/{guest_id}")
    async def patch_guest(
        guest_id: int, body: pgd.Patch[DormGuest], pool: PoolDep
    ) -> PatchGuestOut:
        return await pool.one(
            pgd.update(DormGuest)
            .patch(body)
            .where(DormGuest.guest_id == guest_id)
            .returning(DormGuest.guest_id, DormGuest.email, DormGuest.phone)
            .into(PatchGuestOut)
        )

    @app.get("/guests/{guest_id}/score")
    async def get_guest_score(guest_id: int, pool: PoolDep) -> ScoreOut:
        # .columns(..., expr.alias(...)).into(ScoreOut) eliminates positional tuple unpacking!
        return await pool.one(
            pgd.select(DormGuest)
            .columns(
                DormGuest.guest_id,
                DormGuest.email,
                pgd.func("length", DormGuest.email, returns=int).alias("email_len"),
            )
            .where(DormGuest.guest_id == guest_id)
            .into(ScoreOut)
        )

    @app.get("/guests/{guest_id}/dashboard")
    async def get_guest_dashboard(guest_id: int, pool: PoolDep) -> GuestDashboardOut:
        # Fuse multiple typed queries into 1 RTT with pool.pipeline() + .into(ResponseModel).
        async with pool.pipeline() as pipe:
            h_guest = pipe.add(
                pgd.select(DormGuest)
                .columns(DormGuest.guest_id, DormGuest.email, DormGuest.full_name)
                .where(DormGuest.guest_id == guest_id)
                .into(GuestSummaryOut)
            )
            h_reviews = pipe.scalar(
                pgd.select(DormGuestReview)
                .columns(pgd.fn.count())
                .where(DormGuestReview.guest_id == guest_id)
            )
        return GuestDashboardOut(guest=h_guest.one(), review_count=int(h_reviews.scalar() or 0))

    @app.get("/guests/{guest_id}/raw.json")
    async def get_guest_raw_json(guest_id: int, pool: PoolDep) -> Response:
        # Zero Python row hydration: PostgreSQL aggregates UTF-8 JSON directly (JsonMode.SERVER).
        payload = await pool.json_one(pgd.select(DormGuest).where(DormGuest.guest_id == guest_id))
        return Response(content=payload, media_type="application/json")
```
<!-- /dorm:test-code -->

- **Direct `pgd.Table` responses (`-> Guest`)**: Every `pgd.Table` implements Pydantic v2 core schema hooks, so FastAPI validates/serializes models directly and strips `secret=True` columns automatically.
- **Empty `PATCH` bodies (`EmptyPatchError`)**: Applying an empty `pgd.Patch[T]` (`{}`) raises `pgd.errors.EmptyPatchError` (a subclass of `QueryBuildError`). Register `@app.exception_handler(pgd.errors.EmptyPatchError)` to return HTTP `400` / `422` (or check `if not body:` to return the unchanged row) while leaving genuine `QueryBuildError` bugs as `500`.
- **Projected & computed models (`.columns(..., expr.alias(...)).into(ScoreOut)`)**: Hydrate column subsets and aliased SQL expressions straight into a `BaseModel` (honoring `validation_alias`, `AliasChoices`, and `by_name=True`) or slotted `@dataclass` — eliminating positional tuple unpacking and ad-hoc `dict` building.
- **Unified batch & optimistic-locking shortcuts**: `pool.insert(rows)` accepts either a single row or a sequence (compiling to `UNNEST`), while `pool.update(instance, patch)` and `pool.delete(instance)` automatically enforce `xmin` optimistic locking (`OptimisticLockError` on conflict) whenever `instance.xmin` is populated.
- **Connection startup timeouts (`PoolConfig`)**: Set `statement_timeout`, `lock_timeout`, and `idle_in_transaction_session_timeout` directly on `pgd.PoolConfig(...)` so every pooled connection enforces bounded deadlines from connect time (and applies them transaction-locally under `PoolMode.TRANSACTION`).
- **1-RTT multi-query endpoints (`pool.pipeline()`)**: Queue multiple `.into(ResponseModel)` reads and scalar aggregates in one wire `Sync`.
- **Zero-hydration JSON (`pool.json()` / `pool.json_one()`)**: Defaults to **`JsonMode.SERVER`**, compiling flat and nested (`Select.include(...).into(Dto)`) read endpoints into decorrelated CTE JSON aggregation (`WITH _p AS MATERIALIZED (...), _c0 AS (SELECT fk, json_agg(json_build_object(...) ORDER BY ...) ...) SELECT coalesce(json_agg(...), '[]'::json) ...`) that returns UTF-8 JSON bytes directly from PostgreSQL in **1 RTT** without constructing Python row objects (automatically redacting `secret=True` columns on embedded tables). Pass `mode=pgd.enums.JsonMode.CLIENT` to explicitly opt into client-side encoding.
- **Nested 1:N / M:N graphs**: See **[Cookbook · FastAPI Nested Endpoints](../cookbook/fastapi_nested_endpoints.md)** for `Select.include(...).into(BookingDetail)` with OpenAPI 3.1 schemas.

### Performance Best Practices (Distilled from the Benchmarks)

| Workload Pattern | Recommended `pgdorm` Path | Why It Wins |
| :--- | :--- | :--- |
| **Nested JSON API responses** | `pool.json(select(...).include(...).into(Dto))` (`JsonMode.SERVER` default) | 1 RTT, zero Python hydration via decorrelated CTE `json_agg(json_build_object(...))` directly in PostgreSQL (`mode=pgd.enums.JsonMode.CLIENT` available as explicit opt-in) |
| **Nested Python / Pydantic DTOs** | `select(...).include(...).into(Dto)` (with `through=` for M:N) | Decorrelated materialized CTE + binary `array_agg` + pre-bound `__slots__` setters and trusted Pydantic DTO hydration in 1 RTT with zero Cartesian row blowup |
| **Hot single-row lookups & checkout txs** | Pre-compile once at module scope with `pgd.prepare(...)` | Eliminates per-request AST compilation and `ShapeHash` computation while keeping 1 RTT (even behind PgBouncer with `prepared_statements=False`) |
| **Bulk writes (> ~1,000 rows)** | `pool.copy_in(Table, rows, by_name=True)` (or `insert(rows)` / `insert(Table).values(rows)` when needing `ON CONFLICT` / `RETURNING`) | Binary `PGCOPY` over `psycopg` / `UNNEST` streaming with O(1) SQL plan shapes and 2.3×–6.2× lower peak Python heap |
| **Multi-statement writes & RLS** | `tx.pipeline(commit=True)` + `pool.as_role(role, local_settings=...)` | Fuses `BEGIN` + `set_config` + statements + `COMMIT` into 1 PgBouncer-safe wire round trip |
| **Memory-constrained workers** | `pgd.Table` (`__slots__`), slotted `@dataclass(frozen=True, kw_only=True, slots=True)` DTOs, or `pool.json()` | Avoids per-row `__dict__` allocation and transient serializer trees — lowest peak Python heap in 14 of 17 benchmarks (up to 18× lower on JSON endpoints) |

### PgBouncer Deployments (`pgd.DualPool`)

Behind a transaction pooler (PgBouncer, RDS Proxy, Supavisor), open a `pgd.DualPool` in `lifespan`: normal HTTP queries flow through `db.tx` (`PoolMode.TRANSACTION`), while session-bound operations (`db.listen()`, advisory locks, `pgd.doctor(db.direct)`, migrations) use `db.direct` (`PoolMode.DIRECT`):

<!-- dorm:test-code tests/integration/docs/test_doc_quickstart_and_library.py#prod_fastapi_dual_pool -->
```python title="tests/integration/docs/test_doc_quickstart_and_library.py · prod_fastapi_dual_pool"
class DualHealthResponse(BaseModel):
    ok: bool
    tx_open_conns: int
    direct_open_conns: int


@asynccontextmanager
async def pgbouncer_lifespan(app: FastAPI) -> AsyncGenerator[None]:
    # Route HTTP queries through PgBouncer (tx) and LISTEN/advisory locks/DDL through direct.
    dual = await pgd.DualPool.connect(
        "postgresql://app:pass@pgbouncer.internal:6432/dorm",
        "postgresql://app:pass@postgres.internal:5432/dorm",
    )
    app.state.db = dual
    try:
        yield
    finally:
        dual.drain()
        await dual.close()


def get_dual_pool(request: Request) -> pgd.DualPool:
    dual: pgd.DualPool = request.app.state.db
    return dual


type DualPoolDep = Annotated[pgd.DualPool, Depends(get_dual_pool)]


def create_pgbouncer_app() -> FastAPI:
    app = FastAPI(lifespan=pgbouncer_lifespan)

    @app.get("/healthz")
    async def dual_healthz(db: DualPoolDep) -> DualHealthResponse:
        report = await pgd.doctor(db.direct)
        stats: pgt.DualPoolStats = db.stats()
        return DualHealthResponse(
            ok=report.ok,
            tx_open_conns=stats.tx.connections_open,
            direct_open_conns=stats.direct.connections_open,
        )

    @app.get("/guests/{guest_id}")
    async def get_guest_via_pooler(guest_id: int, db: DualPoolDep) -> GuestSummaryOut:
        return await db.one(
            pgd.select(DormGuest)
            .columns(DormGuest.guest_id, DormGuest.email, DormGuest.full_name)
            .where(DormGuest.guest_id == guest_id)
            .into(GuestSummaryOut)
        )

    return app
```
<!-- /dorm:test-code -->

> [!TIP]
> **Declarative RBAC & zero-boilerplate tenant scoping:** For multi-tenant apps with `pgd.Role`, `pgd.Grant`, and declarative `@classmethod def __policies__(cls)` tables, inject a zero-cost, PgBouncer-safe `pgd.ScopedPool` (`pool.as_role(APP_ROLE, local_settings={...})`) or `pgd.ScopedReadPool` directly via FastAPI `Depends` — or pass `role=APP_ROLE` to `pool.transaction(...)` / `pool.read_transaction(...)`. See **[Declarative RBAC & Row-Level Security](rbac-and-rls.md)**.

| `pgdorm` Exception | Suggested HTTP Status | Notes |
| :--- | :---: | :--- |
| `pgd.errors.NoResultError` | `404` | Raised by `pool.one(q)` when 0 rows match |
| `pgd.errors.UniqueViolationError` | `409` | Inspect `exc.constraint_name` for the exact unique index/constraint |
| `pgd.errors.OptimisticLockError` | `409` | Stale `xmin` on `pool.update(...)` or `pool.delete(...)` (by loaded instance or by key with `version=seen`) |
| `pgd.errors.ForeignKeyViolationError` | `409` / `422` | Inspect `exc.constraint_name` |
| `pgd.errors.CheckViolationError` | `422` | Inspect `exc.constraint_name` |
| `pgd.errors.RetryablePgError` | `503` (or retry) | SQLSTATE `40001` / `40P01` — safe to retry the transaction |
| `pgd.errors.InFailedSqlTransactionError` | `500` | SQLSTATE `25P02` — transaction aborted after an error or in-flight cancellation; roll back or use a savepoint |
| `pgd.errors.WireTimeoutError` | `504` | Per-statement or connection wire deadline exceeded |
| `pgd.errors.OutcomeUnknownError` | `503` | Transport drop after sending `COMMIT` (or non-idempotent write) — inspect state before retrying |
| `pgd.errors.OnCommitError` | `500` | Transaction committed in PostgreSQL, then one or more `tx.on_commit(...)` hooks failed (`ExceptionGroup`) |

> [!TIP]
> **Multi-worker servers, dead peers & pooler modes:** `pgd.Pool` binds to the active `asyncio` event loop per process and fails fast with `pgd.errors.PgdormError` if reused across `os.fork()` — always open it inside `lifespan` (after fork), never at module import time. Sockets enable TCP keepalives (plus `TCP_USER_TIMEOUT` on Linux) so silently dropped NAT/load-balancer connections fail fast instead of hanging. Behind session-mode poolers, pass `pool_mode=pgd.enums.PoolMode.SESSION`; `pgd.doctor(pool)` probes the connection and warns when `PoolMode.DIRECT` is pointed at PgBouncer.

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

Route writes through `pgd.Pool` and read-only endpoints through a dedicated `pgt.ReadPool` (imported via `import pgdorm.typing as pgt` or `from pgdorm.typing import ReadPool, ReadPipeline`) pointed at your read replica. `ReadPool` enforces read-only queries at **both** static type-check time and the PostgreSQL wire layer (`BEGIN READ ONLY`):

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#prod_read_replica -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · prod_read_replica"
async def connect_primary_and_replica(
    writer_dsn: str, replica_dsn: str
) -> tuple[pgd.Pool, pgt.ReadPool]:
    writer = await pgd.Pool.connect(writer_dsn)
    reader = await pgt.ReadPool.connect(replica_dsn)
    return writer, reader
```
<!-- /dorm:test-code -->

---

## 4. App Testing (`conftest.py`)

For a copy-paste per-test `t_<hex>` schema isolation `conftest.py` (zero mocks, parallel-safe under `pytest-xdist`), see **[Chapter 20 — Testing Your App](../story/20_testing_your_app.md#1-per-test-schema-isolation-in-one-container)**.

---

## 5. Query Boundaries: What `pgdorm` Can & Cannot Express

`pgdorm` forbids raw SQL execution (`pgd.raw` / `pool.execute_raw` do not exist). Here is the honest boundary for green-field teams:

| Capability | Supported? | How to express it in `pgdorm` |
| :--- | :---: | :--- |
| Standard PostgreSQL SQL (`SELECT`, joins, CTEs, `WITH RECURSIVE`, `LATERAL`, windows, `ROLLUP`/`CUBE`, `MERGE`, `RETURNING OLD/NEW`) | **Yes** | Typed query builders (see [Field Note 6](../story/field_notes_search_json_and_dml.md)) |
| Typed `JSONB` columns & schema evolution (`BaseModel`, `@dataclass`, `TypedDict`, discriminated `Union`) | **Yes** | `pgd.jsonb()` stores and loads whole typed documents with lazy Pydantic validation; promote filterable fields to real columns or filter hydrated models in Python (untyped `dict` bags and SQL JSON operators are strictly forbidden). See **[Extensions, Typed JSONB & Temporal Constraints](extensions-and-jsonb.md)** |
| Extension Author Toolkit (`pgvector`, PostGIS, `pg_trgm`, TimescaleDB, `btree_gist`, custom types/indexes/operators/SRFs) | **Yes** | `pgd.Extension`, `pgd.IndexAccessMethod`, `pgd.InfixOp`, `Expr.op()`, `pgd.Index(using=..., with_=...)`, `pgd.types.CustomType` comma typmods + `pgd.cast()`, `pgd.Registry(extensions=...)`, `pgd.lit(..., pg_type=...)`, `pgd.select_from_func()`, `pgd.fn.ts_headline()`, `pgd.Exclude`, `pgd.TemporalForeignKey`, and `pgd.ExternalPartition` |
| Untyped `JSONB` / `JSON` document bags (`dict`) & SQL JSON querying (`->`, `->>`, `@>`, `jsonb_path_*`) | **No** | Rejected at class-definition / query-build time (`SchemaLintError` / `QueryBuildError`) — model semi-structured payloads with a typed Pydantic `BaseModel` / `@dataclass` / `TypedDict` / discriminated `Union` via `pgd.jsonb()`, promote filterable fields to real columns, or filter hydrated models in Python |
| Multi-dimensional PostgreSQL arrays (`int[][]`) | **No** | 1-D typed `list[T]` arrays only |
| Legacy `INHERITS` / Foreign Tables (`FDW`) / Stored-procedure `CALL` | **No** | Keep unmanaged in PostgreSQL or use a dedicated `psycopg` pool for those specific routines |

For a full, candid breakdown of architectural boundaries and workloads where another tool is a better fit, see **[When NOT to Use `pgdorm` & Known Limitations](when-not-to-use.md)**.

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← House Rules & Error Fixes](house-rules-and-errors.md) | [RBAC & Row-Level Security →](rbac-and-rls.md) |
<!-- /dorm:nav -->
