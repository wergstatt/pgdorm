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
| **B. `Col[str]` + `pg.Check` / `pgm.legacy_check`** | Fast zero-downtime transitional bridge while porting application code | None (keeps existing `varchar` column intact) |
| **C. `Annotated[str, pg.CustomType(pg_type="...")]`** | Existing native PostgreSQL `CREATE TYPE ... AS ENUM` kept as-is during assimilation | None (keeps existing enum type intact) |

---

## 3. Porting Slotted Models (`__slots__`, No Relationship Attributes)

`pg.Table` models use `__slots__` and have **no `__dict__`**, no lazy relationship descriptors (`user.orders`), and no hidden session state:

- **1:N navigation (`user.orders`)**: replace with `pool.split_load(...)` (2 RTTs, zero N+1) and wrap `(parent, children)` in a frozen `@dataclass(frozen=True, kw_only=True, slots=True)` or return a typed tuple.
- **N:1 / 1:1 navigation (`order.user`)**: project straight into a nested dataclass DTO via `Select.into(OrderCard)` in **1 RTT** (see [Field Note 3](../story/field_notes_nested_hydration.md)).
- **Computed `@property` & pure methods**: work identically on `pg.Table` subclasses as long as they only read declared columns (no ad-hoc `self._cache = ...` attributes).
- **Custom constructors (`__init__`)**: prefer `@classmethod def new(...) -> Self:` factory methods so `pgdorm`'s slot hydration constructor stays untouched.

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#port_slotted_models -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · port_slotted_models"
@dataclass(frozen=True, kw_only=True, slots=True)
class GuestWithReviews:
    guest: Guest
    reviews: list[GuestReview]


async def load_guests_with_reviews(pool: pg.Pool) -> list[GuestWithReviews]:
    # Replaces `guest.reviews` lazy attributes: 2 RTTs total, zero N+1, zero __dict__.
    reviews_rel = pg.SplitRelation(
        name="reviews",
        child_table=GuestReview,
        child_fk=GuestReview.guest_id,
        parent_key=Guest.guest_id,
        order_by=(GuestReview.guest_review_id.asc(),),
    )
    bundle = await pool.split_load(
        pg.select(Guest).order_by(Guest.guest_id.asc()),
        relations=(reviews_rel,),
    )
    return [
        GuestWithReviews(guest=g, reviews=bundle.for_parent(reviews_rel, g.guest_id))
        for g in bundle.parents
    ]
```
<!-- /dorm:test-code -->

---

## 4. Zero-Downtime Cutover, Retiring Legacy Migrations & Rollback

Phase 2 assimilation renames (`accounts` → `account`, `id` → `account_id`) immediately break any legacy app still querying the old names. Follow this safe sequence:

1. **Audit & scaffold**: run `pgdorm adopt audit --json` followed by `pgdorm adopt scaffold --out app/models.py` to generate opinionated `pgdorm` models and an `ADOPTION_MAP`.
2. **Port application code incrementally**: switch endpoints/workers over to `pgdorm` (see [Coming From Another ORM?](coming-from-other-orms.md) for QuerySet/Session translations).
3. **Retire legacy migration ownership**:
   - Keep `--ignore-table alembic_version` / `--ignore-table django_migrations` in `MigrationApp(ignore_tables=...)`.
   - Record a `pgm.baseline_schema(pool, TABLES, title="baseline")` snapshot in `_pgdorm.migration`.
   - Remove `alembic upgrade` / `manage.py migrate` from your deploy pipeline so two migration tools can never race on the same schema.
4. **Assimilate in a cutover window (or via compatibility views)**: once no legacy writers remain, run `apply_adoption.py` (see [Assimilation Playbook Step 5](../assimilation/index.md)) and verify `pgdorm drift` + `pgdorm status`.
5. **Rollback plan**: take a logical/snapshot backup before Phase 2 renames; because Phase 2 runs in a single atomic transaction, any error rolls back cleanly with zero partial renames, and Phase 4 online `CONCURRENTLY` indexes are purely additive (never breaking old code).

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Field-Tested Patterns](../assimilation/field-patterns.md) | [Deal Breakers & Matrix →](../assimilation/deal-breakers.md) |
<!-- /dorm:nav -->
