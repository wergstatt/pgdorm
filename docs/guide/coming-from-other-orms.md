# Coming From Another ORM?

Already comfortable with SQLAlchemy 2, SQLModel, Django ORM, Prisma, Supabase SDK, or Psycopg 3? Welcome — this page translates your mental model onto **pgdorm** in five minutes so you can jump straight to the chapters you care about.

For side-by-side Python and compiled SQL across search, `LATERAL` joins, and DML, see **[Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md)**, or browse exact signatures in the **[API Reference](../reference/index.md)**.

## The three biggest shifts

1. **No Session, no identity map, no hidden lazy loads.** Models are lightweight `__slots__` objects. A `Guest` never quietly fires a SQL query when you access an attribute. If you want related rows, ask explicitly with `.join(...)` or `Select.include(...)` (see [Chapter 5](../story/05_joins_and_folios.md)), or read the full side-by-side comparison against SQLAlchemy 2 `AsyncSession` in [Field Note 1 · Unit of Work & Identity Map](../story/field_notes_uow_and_identity_map.md).
2. **PostgreSQL only.** `pgdorm` targets modern PostgreSQL directly and exposes native primitives (`RETURNING OLD/NEW`, `WITHOUT OVERLAPS`, `uuidv7()`, virtual generated columns, `MERGE … RETURNING`, `LISTEN/NOTIFY`, `UNNEST WITH ORDINALITY`, and `= ANY($1)`) as first-class typed APIs.
3. **Zero raw SQL execution.** There is no `text()`, `raw()`, or `execute_raw()`. Every feature — from recursive CTEs with `SEARCH`/`CYCLE` to `LATERAL` top-K, `ROLLUP`, RLS policies, and online migrations — is expressed in typed Python so your editor and type checker catches type errors before runtime.

## Quick stack comparison (SQLModel, Prisma, Supabase SDK & classic ORMs)

| Stack | How it works | What changes in `pgdorm` |
| :--- | :--- | :--- |
| **SQLModel** | Pydantic + SQLAlchemy `Session` wrapper | Models are zero-`__dict__` `__slots__` classes (no Pydantic overhead on DB reads); `pgd.Create[T]` / `pgd.Patch[T]` (accepting `pgd.UNSET` and `pydantic.MISSING`) and `.into(BaseModel)` (with `validation_alias` / `AliasChoices` / `by_name=True`) integrate Pydantic v2 cleanly; 1-RTT `psycopg` pipelining replaces Session tracking. |
| **Prisma** | External schema DSL (`.prisma`) + codegen | Pure Python `pgd.Table` classes are the single source of truth — no separate DSL or codegen step, and native PostgreSQL primitives (`MERGE`, `SKIP LOCKED`, `WITHOUT OVERLAPS`, `LATERAL`) work without `$queryRaw`. |
| **Supabase SDK (`postgrest-py`)** | HTTP REST calls through PostgREST | Direct binary PostgreSQL v3 pipelining over `psycopg` / `libpq`: multi-statement transactions (`tx.pipeline(commit=True)`), `FOR UPDATE SKIP LOCKED`, `pg_temp` staging, and `local_settings=` RLS in **1 RTT** (and still works seamlessly against hosted Supabase + Supavisor via `pool_mode=pgd.enums.PoolMode.TRANSACTION`). |
| **SQLAlchemy 2 / Django / Psycopg 3** | Unit-of-work ORM or raw SQL strings | Explicit queries with zero implicit lazy loads, constant-shape prepared statements (`= ANY($1)` / `UNNEST`), compile-time `JoinLintError` / `UnsafeDmlError` guardrails, and 1-RTT pipelining. |

## Vocabulary map

| If you know… | In `pgdorm` | Where to see it |
| :--- | :--- | :--- |
| `Session` / `AsyncSession` | `pgd.Pool` + `async with pool.transaction() as tx:` | [Ch. 1](../story/01_hello_dorm.md), [Ch. 8](../story/08_transactions_locks_queue.md) |
| `session.add(obj); session.commit()` | `await pool.one(pgd.insert(T).values(obj).returning(T))` | [Ch. 1](../story/01_hello_dorm.md) |
| `bulk_insert_mappings` / `bulk_create` | `await pool.insert(rows)` or `pgd.insert(rows)` / `pgd.insert(T).values(rows)` (`UNNEST WITH ORDINALITY`) | [Ch. 3](../story/03_bulk_insert_and_upsert.md) |
| `.where(User.id.in_(values))` | `Col.in_any(values)` (always `= ANY($1)`) | [Ch. 3](../story/03_bulk_insert_and_upsert.md) |
| `and_(a, b)` / `or_(a, b)` / query composition | `pgd.and_(a, b)`, `pgd.or_(a, b)`, and `query.pipe(fn)` | [Queries & DML Reference](../reference/queries-and-dml.md) |
| `selectinload()` / `prefetch_related()` | `Select.include(pgd.include(Child, alias="...")).into(Dto)` (1 RTT) | [Ch. 5](../story/05_joins_and_folios.md) |
| Correlated `LATERAL` subquery / Top-K per group | `Select.join_lateral(subq, ...)` | [Field Note 6](../story/field_notes_search_json_and_dml.md) |
| `UPDATE ... FROM` / `DELETE ... USING` | `pgd.update(T).from_(S)` / `pgd.delete(T).using(S)` | [Field Note 6](../story/field_notes_search_json_and_dml.md), [Ch. 13](../story/13_staging_and_merge_import.md) |
| Data-modifying CTE (`WITH x AS (UPDATE ... RETURNING ...)`) | `pgd.cte("x", dml_stmt)` (`WriteCte`) | [Field Note 6](../story/field_notes_search_json_and_dml.md), [Ch. 8](../story/08_transactions_locks_queue.md) |
| `exclude_unset=True` PATCH boilerplate | `pgd.UNSET` / `pydantic.MISSING` + `pgd.Patch[T]` + `.patch(body)` (and auto-`xmin` on `pool.update(instance, body)`) | [Ch. 2](../story/02_patch_and_returning.md), [Ch. 18](../story/18_web_api_and_telemetry.md) |
| `DateTimeField(auto_now_add=True)` / `auto_now=True`, SQLAlchemy `server_default=func.now()` / `onupdate=func.now()` | Opt-in `pgd.created_at()` / `pgd.updated_at()` (server `DEFAULT now()`; pgdorm re-stamps `updated_at` on every UPDATE, upsert, and MERGE) | [Ch. 6](../story/06_temporal_bookings.md), [Models Reference](../reference/models-and-types.md#updated_at) |
| String `polymorphic_identity` | `pgd.discriminator(TypeTable.pk)` + `variant=Enum.X` | [Ch. 7](../story/07_inheritance_payments_tasks.md) |
| `with_for_update(skip_locked=True)` | `.for_update(skip_locked=True)` | [Ch. 8](../story/08_transactions_locks_queue.md) |
| Multiple sequential `await`s | `pool.pipeline()` (reads) or `tx.pipeline(commit=True)` + `pgd.fn.currval()` (1 RTT) | [Ch. 10](../story/10_pipelining_prepared_stream.md) |
| Server-side `json_agg` / fast JSON APIs | `await pool.json(q)` (`JsonMode.SERVER` default, or `mode=pgd.enums.JsonMode.CLIENT`) | [Ch. 18](../story/18_web_api_and_telemetry.md), [Runtime Reference](../reference/runtime-and-pool.md) |
| Alembic / Django migrations | `pgdorm.migrate` (`migration render --from-empty`, `baseline --as-of`, `plan --sql`, `upgrade --dry-run`, `rebase`, `squash`) | [Ch. 19](../story/19_online_migrations.md), [Migration Cookbook](../migrations/cookbook.md) |
| Existing DB adoption | `schemas=` + `read_only=True` stubs + logical `on=` joins + `baseline_schema` | [Adopting Existing Databases](../assimilation/index.md) |
| `BaseModel` Create/Patch DTOs | `pgd.Create[T]` and `pgd.Patch[T]` | [Ch. 18](../story/18_web_api_and_telemetry.md) |
| Soft-delete mixins / default query scopes | `@classmethod def __default_filter__(cls)` + `.unfiltered(reason=...)` | [Soft-Delete & Default Scoping](#soft-delete-default-scoping-with-__default_filter__) |

## Application-Code Translation: Django & SQLAlchemy 2

Moving an existing codebase? Read **[Porting Existing Apps](porting-existing-apps.md)** for async-only bridging, `StrEnum` migration, slotted models, and zero-downtime cutover, then translate queries using the tables below:

### Django ORM → `pgdorm`

| Django Pattern | `pgdorm` Equivalent |
| :--- | :--- |
| `Guest.objects.filter(a=1).exclude(b=2)` | `pgd.select(Guest).where((Guest.a == 1) & ~(Guest.b == 2))` |
| `Q(a=1) \| Q(b=2)` | `(Guest.a == 1) \| (Guest.b == 2)` or `pgd.or_(...)` |
| `Guest.objects.filter(id__in=ids)` | `pgd.select(Guest).where(Guest.guest_id.in_any(ids))` (`= ANY($1)`) |
| `F("peanut_points") + 10` | `pgd.update(Guest).set(peanut_points=Guest.peanut_points + 10).where(...)` |
| `.annotate(n=Count("booking")).values(...)` | `pgd.select(Guest).join(Booking).columns(Guest.guest_id, pgd.fn.count()).group_by(Guest.guest_id)` |
| `.aggregate(total=Sum("amount"))` | `await pool.one(pgd.select(Charge).columns(pgd.fn.sum(Charge.amount)))` |
| `.select_related("dormitory")` | `pgd.select(Room).join(Dormitory).into(RoomWithDorm)` (1 RTT) |
| `.prefetch_related("charges")` | `pgd.select(Booking).include(pgd.include(Charge, alias="charges")).into(BookingCard)` (1 RTT) |
| `get_or_create(...)` / `update_or_create(...)` | `pgd.insert(T).values(row).on_conflict_do_nothing().returning(T)` / `.on_conflict_do_update(...)` |
| `bulk_create(rows)` | `await pool.insert(rows)` or `await pool.execute(pgd.insert(T).values(rows))` (`UNNEST WITH ORDINALITY`) |
| `with transaction.atomic():` | `async with pool.transaction() as tx:` (or `tx.savepoint()` for nested) |
| Custom `Manager` / `QuerySet` methods | Plain Python functions composed via `query.pipe(active_only)` |
| Signals (`post_save`) / `save()` overrides | Explicit service functions inside `pool.transaction()` (zero hidden side effects) |
| `TestCase` transaction rollback | Per-test `t_<hex>` schema isolation ([Ch. 20](../story/20_testing_your_app.md)) |

### SQLAlchemy 2 & SQLModel → `pgdorm`

!!! tip "Quick API translations from SQLAlchemy & Django"
    - **Membership**: `.in_(ids)` / `id__in=ids` → `.in_any(ids)` (always compiles to constant-shape `= ANY($1)`).
    - **Column aliases**: `.label("total")` → `.alias("total")`.
    - **Column projection**: `select(User.id, User.email)` → `pgd.select(User).columns(User.user_id, User.email)`.

| Peer Pattern | `pgdorm` Equivalent |
| :--- | :--- |
| `select(User).options(joinedload(User.org))` | `pgd.select(User).join(Org).into(UserWithOrg)` (1 RTT) |
| `select(User).options(selectinload(User.orders))` | `pgd.select(User).include(pgd.include(Order, alias="orders")).into(UserWithOrders)` (1 RTT) |
| `session.merge(obj)` | `pgd.insert(T).values(obj).on_conflict_do_update(T.key, by_name=True).returning(T)` |
| `async with session.begin():` | `async with pool.transaction() as tx:` (or `tx.pipeline(commit=True)` for 1 RTT) |

## Relational Join Sugar You Don't Have to Hand-Roll

Most ORMs stop at `INNER` / `LEFT` joins and force you into `DISTINCT` band-aids, `NOT IN` `NULL` traps, or hand-written `LATERAL` subqueries for existence checks and time-series lookups. `pgdorm` ships four index-enforced relational join primitives that compile directly to optimal PostgreSQL plans:

| Need | SQLAlchemy 2 / Django / Prisma | `pgdorm` (1 line, zero raw SQL) | What PostgreSQL runs |
| :--- | :--- | :--- | :--- |
| **Existence filter without row multiplication** | Manual `exists(select(1).where(...))` or `JOIN ... DISTINCT` | `pgd.select(Guest).semi_join(Booking, where=...)` | Native **Semi Join** (`EXISTS`), auto-FK + `JoinLintError` ([Field Note 8](../story/field_notes_semi_and_anti_joins.md)) |
| **`NULL`-safe exclusion** | `~exists(...)` boilerplate or risky `NOT IN` (breaks on `NULL`) | `pgd.select(Guest).anti_join(Booking)` | Native **Anti Join** (`NOT EXISTS`), 100% `NULL`-safe ([Field Note 8](../story/field_notes_semi_and_anti_joins.md)) |
| **Point-in-time ASOF lookup** | Hand-rolled `LATERAL (SELECT ... ORDER BY ... LIMIT 1)` or `$queryRaw` | `pgd.select(Booking).asof_join(TariffQuote, by=..., on_at=..., tolerance=...)` | **1 B-tree seek** (`Index Scan Backward` + `LIMIT 1`, zero `Sort`), composite-index `JoinLintError` ([Field Note 9](../story/field_notes_asof_and_knn_joins.md)) |
| **Bidirectional closest-K (k-NN)** | `ORDER BY ABS(a - b)` (full scan + breaks on `interval`) or raw SQL | `pgd.select(Booking).knn_join(TariffQuote, by=..., on_at=..., k=2, max_distance=...)` | **2 B-tree seeks** (`UNION ALL` lateral, $O(k \log N)$, zero extensions), composite-index `JoinLintError` ([Field Note 9](../story/field_notes_asof_and_knn_joins.md)) |

## Soft-Delete & Default Scoping with `__default_filter__`

Need Rails-style default scopes or soft-delete filtering without hand-adding `.where(Note.deleted_at.is_null())` on every query? Define `@classmethod def __default_filter__(cls)` on a table or an abstract mixin:

<!-- dorm:test-code tests/test_support/model_fixtures.py#soft_delete_default_filter title="SoftDeleteMixin · __default_filter__ & .unfiltered()" -->
```python title="SoftDeleteMixin · __default_filter__ & .unfiltered()"
class SoftDeleteMixin(pgd.Table, abstract=True):
    deleted_at: pgd.Col[datetime | None] = pgd.col(default=None)

    @classmethod
    def __default_filter__(cls) -> pgd.Expr[bool]:
        return cls.deleted_at.is_null()


class SoftDeleteNote(SoftDeleteMixin, schema="app"):
    soft_delete_note_id: pgd.Col[int] = pgd.pk()
    body: pgd.Col[str]


async def manage_soft_deleted_notes(
    pool: pgd.Pool, note_id: int
) -> tuple[list[SoftDeleteNote], list[SoftDeleteNote]]:
    # Automatically applied on SELECT, JOIN, UPDATE, DELETE, and FROM/USING sources:
    active = await pool.all(pgd.select(SoftDeleteNote))

    # Soft-delete via explicit UPDATE (zero hidden DELETE interception):
    await pool.execute(
        pgd.update(SoftDeleteNote)
        .where(SoftDeleteNote.soft_delete_note_id == note_id)
        .set(deleted_at=pgd.fn.now())
    )

    # Explicit, auditable bypass (never bypasses STI discriminator scopes):
    all_notes = await pool.all(pgd.select(SoftDeleteNote).unfiltered(reason="admin_audit"))
    return active, all_notes
```
<!-- /dorm:test-code -->

Unlike repository-only read scopes that silently skip `UPDATE` and `DELETE`, `pgdorm` compiles `__default_filter__` uniformly across `SELECT`, `JOIN`, `UPDATE`, `DELETE`, and `FROM`/`USING` clauses — and inherits it cleanly from abstract mixins. Use `.unfiltered(reason="...")` whenever an admin, audit, or archival query legitimately needs hidden rows.

!!! warning "Soft-delete convenience vs. tenant security"
    `__default_filter__` is an **application-level visibility default** that callers can bypass with `.unfiltered(reason=...)`. For multi-tenant isolation or authorization boundaries that must hold unconditionally inside PostgreSQL, always use declarative `pgd.Policy` instead — see **[When to use `pgd.Policy` vs `Table.__default_filter__`](rbac-and-rls.md#when-to-use-pgdpolicy-vs-table__default_filter__)**.

### Adopting Existing Databases (Alembic & Django Cutover)

- **Two-command Alembic or Django cutover (`migration render --from-empty` + `baseline`):** Render an initial `Migration` from your models and record a `_pgdm` baseline at that version while leaving `alembic_version` or `django_migrations` untouched:
  ```bash
  # Render canonical initial migration and baseline an existing Alembic-managed DB
  pgdorm migration render --from-empty --title initial --dir shop/migrations --dsn "$DATABASE_URL"
  pgdorm baseline --as-of <version> --ignore-table alembic_version --dsn "$DATABASE_URL"

  # Same workflow for Django (leave django_migrations untouched)
  pgdorm baseline --as-of <version> --ignore-table django_migrations --dsn "$DATABASE_URL"
  ```
  If existing constraint or index names differ from `pgdorm`'s deterministic names, run `pgdorm plan --sql --ignore-table alembic_version` first to inspect the metadata-only `RENAME CONSTRAINT` / `RENAME INDEX` statements — see [Adopting Existing Databases](../assimilation/index.md).
- **Offline rendering, dry-run SQL review, branch rebase & squash:** Generate initial migrations offline (`pgdorm migration render --from-empty`), preview reviewable SQL (`pgdorm plan --sql` and `pgdorm migration upgrade --dry-run --sql`), resolve parallel branch timestamp collisions (`pgdorm migration rebase`), and compact history (`pgdorm migration squash --through <version>`).
- [Adopting Existing Databases](../assimilation/index.md) — incremental adoption with `schemas=`, `read_only=True` stubs + indexed logical joins, and `pgdm.baseline_schema(...)`.

## House rules that will surprise you (in a good way)

- **Explicit `schema="..."` & multi-schema migrations:** Every `pgd.Table` and `pgd.TypeTable` declares its PostgreSQL schema explicitly (directly or via an abstract base class), and `pgdorm.migrate` plans multi-schema DDL cleanly without leaking objects into `public`.
- **Strict `<table_name>_id` PKs:** Permanent tables declare `<table_name>_id` (for instance `guest_id`, `booking_id`). That lets `.join(Booking)` emit `JOIN booking USING (booking_id)` automatically — and fail loudly with `JoinLintError` on ambiguous or unindexed joins.
- **No accidental full-table wipes:** `pgd.delete(Room)` or `pgd.update(Room).set(...)` without a `.where(...)` raises `UnsafeDmlError` at query-build time (before anything hits the wire) unless you explicitly pass `.allow_full_table(reason="...")`.
- **Constant SQL shapes (one prepared statement forever):** `in_any(...)` always compiles to `= ANY($1)` and bulk `insert(...)` always compiles to `UNNEST(...)`. Whether you send 3 items or 3,000, PostgreSQL sees **one** SQL text, **one** prepared statement, and **one** cached plan. (Modern PostgreSQL also squashes variable `IN` lists inside `pg_stat_statements`; pgdorm gives you the same stability at the wire protocol level and for bulk inserts too.)
- **PgBouncer-first:** `Pool.connect(..., pool_mode=pgd.enums.PoolMode.TRANSACTION)` handles transaction-pooling constraints cleanly, `TxOptions(local_settings=...)` uses transaction-scoped `set_config(..., true)`, and `temp=pgd.enums.OnCommit.DROP` keeps temp staging tables collision-free.

Ready to see how all 17 story chapters fit together? Jump into the [Story Map](../story/index.md), migrate an existing schema in the [Assimilation Hub](../assimilation/index.md), compare numbers in [Benchmarks](../benchmarks/index.md), or start with the [Prologue](../story/00_prologue.md).

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Porting Existing Apps](porting-existing-apps.md) | [Unit of Work & Identity Map →](../story/field_notes_uow_and_identity_map.md) |
<!-- /dorm:nav -->
