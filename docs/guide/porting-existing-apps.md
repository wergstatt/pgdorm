# Porting Existing Apps & Cutover Strategy

Moving a live application from Django, SQLAlchemy, SQLModel, Flask, Tortoise, Piccolo, or Peewee onto `pgdorm` has two halves: migrating the **schema** (covered in [Assimilation](../assimilation/index.md)) and migrating the **application code**. This guide covers the four architectural shifts that hit every real port — plus the zero-downtime cutover sequence.

---

## 1. `pgdorm` Is 100% Async-Only

`pgdorm` has **no synchronous API**. Every `Pool` and `Transaction` method is `async def`, executing 1-RTT PostgreSQL binary wire pipelines over async `psycopg` and `libpq`.

| Legacy caller | Recommended migration path |
| :--- | :--- |
| FastAPI / Starlette / Litestar / Quart | Already async — open `pgd.Pool` in `lifespan` (see [Production Apps](production-apps.md)) |
| Django 5+ views | Convert views to `async def` (Django ASGI) or bridge sync views via `AsyncPoolBridge` / `asgiref.sync.async_to_sync` |
| Celery tasks / cron jobs / CLI management scripts | Wrap one-off jobs in `asyncio.run(...)` (`run_in_sync_job`) or share an `AsyncPoolBridge` per worker process |
| Flask / sync WSGI apps | Use `flask[async]` or share one `AsyncPoolBridge` daemon event-loop thread across WSGI worker threads |

For one-off CLI commands or short-lived batch jobs, wrap the coroutine in `asyncio.run(...)`:

<!-- dorm:test-code tests/unit/docs/test_doc_guide_recipes.py#port_sync_bridge -->
```python title="tests/unit/docs/test_doc_guide_recipes.py · port_sync_bridge"
def run_in_sync_job[T](coro: Coroutine[object, object, T]) -> T:
    """Bridge one-off Celery tasks, management commands, or CLI scripts into async pgdorm."""
    return asyncio.run(coro)
```
<!-- /dorm:test-code -->

For long-lived sync WSGI servers (Flask, Django WSGI, Gunicorn sync/gthread workers), **do not** call `asyncio.run(...)` per request — opening and closing a pool on every request destroys connection reuse and prepared statement caching. Instead, host one `pgd.Pool` on a dedicated background daemon event-loop thread with `AsyncPoolBridge`:

<!-- dorm:test-code tests/unit/docs/test_doc_guide_recipes.py#port_async_pool_bridge -->
```python title="tests/unit/docs/test_doc_guide_recipes.py · port_async_pool_bridge"
class AsyncPoolBridge:
    """Thread-safe daemon event-loop bridge hosting one pg.Pool for sync Flask/Django/WSGI apps."""

    __slots__ = ("_closed", "_lock", "_loop", "_pool", "_ready", "_stop", "_thread")

    def __init__(self, *, name: str = "pgdorm-loop") -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop: asyncio.Event | None = None
        self._pool: pgd.Pool | None = None
        self._closed = False
        self._lock = threading.RLock()
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run_loop, name=name, daemon=True)
        self._thread.start()
        self._ready.wait()

    def _run_loop(self) -> None:
        asyncio.run(self._serve())

    async def _serve(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._stop = asyncio.Event()
        self._ready.set()
        await self._stop.wait()

    def connect(
        self,
        dsn: str,
        *,
        max_size: int = 8,
        pool_mode: pgd.enums.PoolMode = pgd.enums.PoolMode.DIRECT,
    ) -> pgd.Pool:
        """Open the shared pg.Pool on the background loop (call once at WSGI worker startup)."""
        with self._lock:
            if self._closed:
                raise RuntimeError("AsyncPoolBridge is already closed")
            if self._pool is None:
                self._pool = self.run(pgd.Pool.connect(dsn, max_size=max_size, pool_mode=pool_mode))
            return self._pool

    @property
    def pool(self) -> pgd.Pool:
        if self._pool is None:
            raise RuntimeError("AsyncPoolBridge.connect(...) has not been called yet")
        return self._pool

    def run[T](self, coro: Coroutine[object, object, T], *, timeout: float | None = None) -> T:
        """Submit any async pgdorm coroutine from any sync worker thread and wait for its result."""
        with self._lock:
            if self._closed or self._loop is None:
                coro.close()
                raise RuntimeError("AsyncPoolBridge is closed")
            future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        try:
            return future.result(timeout=timeout)
        except TimeoutError:
            future.cancel()
            raise

    def close(self) -> None:
        """Drain and close the pool, cancel remaining tasks, and join the thread (idempotent)."""
        with self._lock:
            if self._closed:
                return
            pool, self._pool = self._pool, None
            loop, stop = self._loop, self._stop
            self._closed = True
        if loop is not None:
            try:
                if pool is not None:
                    pool.drain()
                    asyncio.run_coroutine_threadsafe(pool.close(), loop).result(timeout=10.0)
            finally:
                if stop is not None:
                    loop.call_soon_threadsafe(stop.set)
        self._thread.join(timeout=5.0)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()
```
<!-- /dorm:test-code -->

Call `bridge.connect(DATABASE_URL, pool_mode=pgd.enums.PoolMode.TRANSACTION)` once per WSGI worker process (e.g. in Gunicorn `post_fork`, never before `fork()`), submit queries from any sync thread with `bridge.run(bridge.pool.one(...))`, and register `bridge.close()` on worker shutdown (`atexit`).

> [!NOTE]
> **Runtime & ownership boundaries:** `pgdorm` intentionally targets the minimum CPython and PostgreSQL baseline in [Requirements](first-shift.md#requirements) (deploying smoothly as a dedicated service or container in polyglot/monorepo stacks), keeps `AsyncPoolBridge` as an explicit copy-paste recipe rather than a hidden sync runtime, and does not share open transactions across foreign DB drivers. Keep each schema owned by one migration tool.

> [!NOTE]
> **Django `TestCase` transaction isolation gotcha:** Django's `TestCase` wraps each test in an uncommitted transaction on Django's DB connection. Rows inserted by Django inside `TestCase` are invisible to `pgdorm`'s separate `asyncio` pool connections. Use `TransactionTestCase` whenever a test exercises both Django ORM and `pgdorm` against the same database.

---

## 2. Porting `StrEnum` / `TextChoices` / `CharEnumField` Columns

`pgdorm` forbids string-keyed enums and discriminators: declaring `status: pgd.Col[MyStrEnum]` raises `SchemaLintError`. Legacy codebases use `TextChoices`, `Enum(StrEnum)`, or `CharEnumField` on `varchar` columns everywhere. Pick one of three explicit paths:

| Path | When to choose it | Schema change? |
| :--- | :--- | :--- |
| **A. `TypeTable` + `IntEnum`** *(recommended long-term)* | You want FK-enforced lookup values, compact `int4` storage, and lock-free code renames | Expand-contract backfill from `varchar` → `int4` FK |
| **B. `Col[str]` + `pgd.Check`** | Fast zero-downtime transitional bridge while porting application code | None (keeps existing `varchar` column intact) |
| **C. `Annotated[str | MyStrEnum, pgd.types.CustomType(pg_type="...")]`** | Existing native PostgreSQL `CREATE TYPE ... AS ENUM` kept as-is during assimilation (works with both `str` and `StrEnum`/`Enum` + `typing.NewType` domain wrappers) | None (keeps existing enum type intact) |

---

## 3. Porting Slotted Models (`__slots__`, No Relationship Attributes)

`pgd.Table` models use `__slots__` and have **no `__dict__`**, no lazy relationship descriptors (`user.orders`), and no hidden session state:

- **1:N navigation (`user.orders`)**: replace with `Select.include(pgd.include(Order, alias="orders")).into(UserWithOrders)` (1 RTT, zero N+1) and hydrate straight into a frozen `@dataclass(frozen=True, kw_only=True, slots=True)` or Pydantic DTO.
- **N:1 / 1:1 navigation (`order.user`)**: project straight into a nested dataclass DTO via `Select.into(OrderCard)` in **1 RTT** (see [Field Note 3](../story/field_notes_nested_hydration.md)).
- **Legacy UUIDs & write-once fields**: use `pgd.public_id(version=7, server_managed=False)` to accept client/legacy UUIDs on `INSERT` while blocking mutations on `UPDATE`/`Patch`, and mark write-once audit or ownership columns with `immutable=True` on `pgd.col()` / `pgd.fk()` / `pgd.logical_fk()`.
- **Computed `@property` & pure methods**: work identically on `pgd.Table` subclasses as long as they only read declared columns (no ad-hoc `self._cache = ...` attributes).
- **Custom constructors (`__init__`)**: prefer `@classmethod def new(...) -> Self:` factory methods so `pgdorm`'s slot hydration constructor stays untouched.

<!-- dorm:test-code tests/unit/docs/test_doc_guide_recipes.py#port_slotted_models -->
```python title="tests/unit/docs/test_doc_guide_recipes.py · port_slotted_models"
@dataclass(frozen=True, kw_only=True, slots=True)
class ReviewBrief:
    guest_review_id: int
    title: str


@dataclass(frozen=True, kw_only=True, slots=True)
class GuestWithReviews:
    guest_id: int
    email: str
    reviews: list[ReviewBrief]


async def load_guests_with_reviews(pool: pgd.Pool) -> list[GuestWithReviews]:
    # Replaces `guest.reviews` lazy attributes: 1 RTT total, zero N+1, zero __dict__.
    return await pool.all(
        pgd.select(Guest)
        .include(
            pgd.include(GuestReview, alias="reviews", order_by=(GuestReview.guest_review_id.asc(),))
        )
        .order_by(Guest.guest_id.asc())
        .into(GuestWithReviews)
    )
```
<!-- /dorm:test-code -->

---

## 4. Zero-Downtime Cutover & Retiring Legacy Migrations

Adopt an existing database schema-by-schema so legacy services keep running untouched while new services build cleanly on `pgdorm` (see the [Brownfield Preparational Migrations Playbook](../assimilation/index.md#brownfield-preparational-migrations-playbook) for PK, JTI/MTI, `*Type`, Django `db_column`, and `pg_type` recipes):

1. **Isolate owned schemas**: place new `pgdorm` tables in a dedicated schema (for example `schema="billing"`), pass `schemas=("billing",)` to `pgdm.MigrationApp`, and declare any legacy tables you read or join against as `read_only=True` stubs linked with `pgd.logical_fk(...)` so `.join(LegacyTable)` auto-resolves without cross-schema FK DDL (see [Adopting Existing Databases](../assimilation/index.md)).
2. **Port application code incrementally**: switch endpoints and workers over to `pgdorm` (see [Coming From Another ORM?](coming-from-other-orms.md) for QuerySet/Session translations).
3. **Retire legacy migration ownership**:
   - Ignore legacy migration metadata tables with a `frozenset[str]` in `pgdm.MigrationApp(SCHEMA, policy=pgdm.MigrationPolicy(ignore_tables=frozenset({"alembic_version"})))` or `pgdm.MigrationPolicy(ignore_tables=frozenset({"django_migrations"}))`.
   - Record a `pgdm.baseline_schema(pool, SCHEMA, title="baseline")` snapshot in `_pgdm.migration_record`. (`baseline_schema()` returns a persisted `MigrationRecord` ledger row — never pass it into `MigrationApp(..., migrations=...)` or `upgrade_schema(..., migrations=...)`, which reject non-`pgdm.Migration` entries with `TypeError`.)
   - Remove `alembic upgrade` / `manage.py migrate` / Aerich from your deploy pipeline so two migration tools can never race on the same schema.
4. **Verify drift, status, and lock safety**: run `pgdorm status`, `pgdorm drift`, and `pgdorm plan` in CI on every PR before promoting changes to production.

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Adopting Existing Databases](../assimilation/index.md) | [Coming From Another ORM? →](coming-from-other-orms.md) |
<!-- /dorm:nav -->
