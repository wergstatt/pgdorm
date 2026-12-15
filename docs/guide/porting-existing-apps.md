# Porting Existing Apps & Cutover Strategy

Moving a live application from Django, SQLAlchemy, Tortoise, Piccolo, or Peewee onto `pgdorm` has two halves: migrating the **schema** (covered in [Assimilation](../assimilation/index.md)) and migrating the **application code**. This guide covers the four architectural shifts that hit every real port — plus the zero-downtime cutover sequence.

---

## 1. `pgdorm` Is 100% Async-Only

`pgdorm` has **no synchronous API**. Every `Pool` and `Transaction` method is `async def`, powered by a Tokio PostgreSQL wire client.

| Legacy caller | Recommended migration path |
| :--- | :--- |
| FastAPI / Starlette / Litestar / Quart | Already async — open `pg.Pool` in `lifespan` (see [Production Apps](production-apps.md)) |
| Django 5+ views | Convert views to `async def` (Django ASGI) or bridge individual sync views via `asgiref.sync.async_to_sync` |
| Celery tasks / cron jobs / CLI management scripts | Wrap the task body in `asyncio.run(...)` (opening and closing a small pool per job, or a dedicated background loop thread for high-frequency sync workers) |
| Flask / sync WSGI apps | Use `flask[async]` or run a dedicated background event-loop thread shared by WSGI workers |

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#port_sync_bridge -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · port_sync_bridge"
def run_in_sync_job[T](coro: Coroutine[object, object, T]) -> T:
    """Bridge one-off Celery tasks, management commands, or CLI scripts into async pgdorm."""
    return asyncio.run(coro)
```
<!-- /dorm:test-code -->

---

## 2. Porting `StrEnum` / `TextChoices` / `CharEnumField` Columns

`pgdorm` forbids string-keyed enums and discriminators: declaring `status: pg.Col[MyStrEnum]` raises `SchemaLintError`. Legacy codebases use `TextChoices`, `Enum(StrEnum)`, or `CharEnumField` on `varchar` columns everywhere. Pick one of three explicit paths:

| Path | When to choose it | Schema change? |
| :--- | :--- | :--- |
| **A. `TypeTable` + `IntEnum`** *(recommended long-term)* | You want FK-enforced lookup values, compact `int4` storage, and lock-free code renames | Expand-contract backfill from `varchar` → `int4` FK |
| **B. `Col[str]` + `pg.Check`** | Fast zero-downtime transitional bridge while porting application code | None (keeps existing `varchar` column intact) |
| **C. `Annotated[str, pg.CustomType(pg_type="...")]`** | Existing native PostgreSQL `CREATE TYPE ... AS ENUM` kept as-is during assimilation | None (keeps existing enum type intact) |

---

## 3. Porting Slotted Models (`__slots__`, No Relationship Attributes)

`pg.Table` models use `__slots__` and have **no `__dict__`**, no lazy relationship descriptors (`user.orders`), and no hidden session state:

- **1:N navigation (`user.orders`)**: replace with `Select.include(Order, alias="orders").into(UserWithOrders)` (1 RTT, zero N+1) and hydrate straight into a frozen `@dataclass(frozen=True, kw_only=True, slots=True)` or Pydantic DTO.
- **N:1 / 1:1 navigation (`order.user`)**: project straight into a nested dataclass DTO via `Select.into(OrderCard)` in **1 RTT** (see [Field Note 3](../story/field_notes_nested_hydration.md)).
- **Computed `@property` & pure methods**: work identically on `pg.Table` subclasses as long as they only read declared columns (no ad-hoc `self._cache = ...` attributes).
- **Custom constructors (`__init__`)**: prefer `@classmethod def new(...) -> Self:` factory methods so `pgdorm`'s slot hydration constructor stays untouched.

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#port_slotted_models -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · port_slotted_models"
@dataclass(frozen=True, kw_only=True, slots=True)
class ReviewBrief:
    guest_review_id: int
    title: str


@dataclass(frozen=True, kw_only=True, slots=True)
class GuestWithReviews:
    guest_id: int
    email: str
    reviews: list[ReviewBrief]


async def load_guests_with_reviews(pool: pg.Pool) -> list[GuestWithReviews]:
    # Replaces `guest.reviews` lazy attributes: 1 RTT total, zero N+1, zero __dict__.
    return await pool.all(
        pg.select(Guest)
        .include(GuestReview, alias="reviews", order_by=(GuestReview.guest_review_id.asc(),))
        .order_by(Guest.guest_id.asc())
        .into(GuestWithReviews)
    )
```
<!-- /dorm:test-code -->

---

## 4. Zero-Downtime Cutover & Retiring Legacy Migrations

Adopt an existing database schema-by-schema so legacy services keep running untouched while new services build cleanly on `pgdorm`:

1. **Isolate owned schemas**: place new `pgdorm` tables in a dedicated schema (for example `schema="billing"`), pass `schemas=("billing",)` to `pgm.MigrationApp`, and declare any legacy tables you read or join against as `read_only=True` stubs paired with indexed logical ID columns and `.join(LegacyTable, on=...)` (see [Adopting Existing Databases](../assimilation/index.md)).
2. **Port application code incrementally**: switch endpoints and workers over to `pgdorm` (see [Coming From Another ORM?](coming-from-other-orms.md) for QuerySet/Session translations).
3. **Retire legacy migration ownership**:
   - Keep `ignore_tables=("alembic_version",)` or `("django_migrations",)` in `pgm.MigrationPolicy(ignore_tables=...)`.
   - Record a `pgm.baseline_schema(pool, TABLES, title="baseline")` snapshot in `_pgdorm.migration`.
   - Remove `alembic upgrade` / `manage.py migrate` from your deploy pipeline so two migration tools can never race on the same schema.
4. **Verify drift, status, and lock safety**: run `pgdorm status`, `pgdorm drift`, and `pgdorm plan` in CI on every PR before promoting changes to production.

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Adopting Existing Databases](../assimilation/index.md) | [Coming From Another ORM? →](coming-from-other-orms.md) |
<!-- /dorm:nav -->
