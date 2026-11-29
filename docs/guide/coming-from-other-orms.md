# Coming From Another ORM?

Already comfortable with SQLAlchemy, Django ORM, Tortoise, Piccolo, or Peewee? Welcome — this page translates your mental model onto **pgdorm** in five minutes so you can jump straight to the chapters you care about.

## The three biggest shifts

1. **No Session, no identity map, no hidden lazy loads.** Models are lightweight `__slots__` objects. A `Guest` never quietly fires a SQL query when you access an attribute. If you want related rows, ask explicitly with `.join(...)` or `pool.split_load(...)` (see [Chapter 5](../story/05_joins_and_folios.md)), or read the full side-by-side comparison against SQLAlchemy 2 `AsyncSession` in [Field Note 1 · Unit of Work & Identity Map](../story/field_notes_uow_and_identity_map.md).
2. **PostgreSQL only — by design.** Instead of lowest-common-denominator abstractions across five SQL dialects, pgdorm builds directly on modern PostgreSQL primitives (`RETURNING OLD/NEW`, `WITHOUT OVERLAPS`, `uuidv7()`, virtual generated columns, `MERGE … RETURNING`, `COPY BINARY`, `LISTEN/NOTIFY`, `UNNEST WITH ORDINALITY`, and `= ANY($1)`).
3. **Zero raw SQL execution.** There is no `text()`, `raw()`, or `execute_raw()`. Every feature — from recursive CTEs with `SEARCH`/`CYCLE` to `ROLLUP`/`QUALIFY`, RLS policies, and online migrations — is expressed in typed Python so your editor (`ty` / `mypy`) catches type errors before runtime.

## Vocabulary map

| If you know… | In `pgdorm` | Where to see it |
| :--- | :--- | :--- |
| `Session` / `AsyncSession` | `pg.Pool` + `async with pool.transaction() as tx:` | [Ch. 1](../story/01_hello_dorm.md), [Ch. 8](../story/08_transactions_locks_queue.md) |
| `session.add(obj); session.commit()` | `await pool.one(pg.insert(T).values(obj).returning(T))` | [Ch. 1](../story/01_hello_dorm.md) |
| `bulk_insert_mappings` / `bulk_create` | `pg.insert_many(T, rows)` (`UNNEST WITH ORDINALITY`) | [Ch. 3](../story/03_bulk_insert_and_upsert.md) |
| `.where(Col.in_(values))` | `Col.in_any(values)` (always `= ANY($1)`) | [Ch. 3](../story/03_bulk_insert_and_upsert.md) |
| `selectinload()` / `prefetch_related()` | `pool.split_load(parent_q, relations=(...))` (2 RTTs) | [Ch. 5](../story/05_joins_and_folios.md) |
| `exclude_unset=True` PATCH boilerplate | `pg.UNSET` + `pg.Patch[T]` + `.patch(body)` | [Ch. 2](../story/02_patch_and_returning.md), [Ch. 18](../story/18_web_api_and_telemetry.md) |
| String `polymorphic_identity` | `pg.discriminator(TypeTable.pk)` + `variant=Enum.X` | [Ch. 7](../story/07_inheritance_payments_tasks.md) |
| `with_for_update(skip_locked=True)` | `.for_update(skip_locked=True)` | [Ch. 8](../story/08_transactions_locks_queue.md) |
| Multiple sequential `await`s | `pool.pipeline()` (reads) or `tx.pipeline(commit=True)` + `pg.currval()` (1 RTT) | [Ch. 10](../story/10_pipelining_prepared_stream.md) |
| Alembic autogenerate | `pgdorm.migrate` (`plan_migration`, `sync_schema`, `check_drift`) | [Ch. 19](../story/19_online_migrations.md) |
| `inspectdb` / `sqlacodegen` | `pgdorm audit-schema` + `pgdorm scaffold` + `adopt-plan` | [Assimilation](../assimilation/index.md) |
| `BaseModel` Create/Patch DTOs | `pg.Create[T]` and `pg.Patch[T]` | [Ch. 18](../story/18_web_api_and_telemetry.md) |
| Pandas `read_sql` / CSV ETL | `pool.arrow()`, `copy_to_arrow()`, `copy_from_arrow()` | [Ch. 16](../story/16_arrow_polars_analytics.md), [Ch. 17](../story/17_arrow_duckdb_lakehouse.md) |

## House rules that will surprise you (in a good way)

- **Strict `<table_name>_id` PKs:** Permanent tables declare `<table_name>_id` (for instance `guest_id`, `booking_id`). That lets `.join(Booking)` emit `JOIN "booking" USING ("booking_id")` automatically — and fail loudly with `JoinLintError` on ambiguous or unindexed joins.
- **No accidental full-table wipes:** `pg.delete(Room)` or `pg.update(Room).set(...)` without a `.where(...)` raises `UnsafeDmlError` at query-build time (before anything hits the wire) unless you explicitly pass `.allow_full_table(reason="...")`.
- **Constant SQL shapes (one prepared statement forever):** `in_any(...)` always compiles to `= ANY($1)` and `insert_many(...)` always compiles to `UNNEST(...)`. Whether you send 3 items or 3,000, PostgreSQL sees **one** SQL text, **one** prepared statement, and **one** cached plan. (Modern PostgreSQL also squashes variable `IN` lists inside `pg_stat_statements`; pgdorm gives you the same stability at the wire protocol level and for bulk inserts too.)
- **PgBouncer-first:** `Pool.connect(..., pool_mode="transaction")` handles transaction-pooling constraints cleanly, `local_settings=` uses transaction-scoped `set_config(..., true)`, and `on_commit="drop"` keeps temp staging tables collision-free.

Ready to see how all 20 pieces fit together? Jump into the [Story Map](../story/index.md), migrate an existing schema in the [Assimilation Hub](../assimilation/index.md), compare numbers in [Benchmarks](../benchmarks/index.md), or start with the [Prologue](../story/00_prologue.md).

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Before Your First Shift](first-shift.md) | [Cloud & Managed Postgres →](cloud-postgres.md) |
<!-- /dorm:nav -->
