# House Rules & Error Fixes

`pgdorm` catches schema mistakes, ambiguous joins, accidental full-table wipes, and invalid SQL shapes **before a query ever touches PostgreSQL**. If you or your AI coding agent (Cursor, Claude Code, Antigravity) hit a linter or runtime exception, find the error below for the exact cause and idiomatic fix.

> For full exception signatures and inheritance, see the [Errors & Linters Reference](../reference/errors-and-linters.md).

## Quick Symptom-to-Fix Index

| Exception | Raised When | Typical Cause | Jump To |
| :--- | :--- | :--- | :--- |
| `SchemaLintError` | Class definition / `Registry.freeze()` | Missing `schema=`, `name="..."`, `id` PK, missing `*Type` suffix, non-`IMMUTABLE` expression | [SchemaLintError](#schemalinterror) |
| `JoinLintError` | Query build (`select().join(...)`) | Multiple FKs between two tables, unindexed FK, violated `require_using=True` | [JoinLintError](#joinlinterror) |
| `UnsafeDmlError` | Query build (`update()` / `delete()`) | `UPDATE` or `DELETE` without `.where(...)` | [UnsafeDmlError](#unsafedmlerror) |
| `QueryBuildError` | Query build | Writable CTE missing `.returning(...)`, invalid `GROUP BY` / window / expression | [QueryBuildError](#querybuilderror) |
| `NoResultError` / `MultipleResultsError` | Wire execution (`.one()`, `.one_or_none()`) | Expected 1 row, got 0 or >1 | [Result Cardinality Errors](#noresulterror-multipleresultserror) |
| `RetryablePgError` | Wire execution (`40001` / `40P01`) | Serialization failure or deadlock | [RetryablePgError](#retryablepgerror) |

---

## `SchemaLintError`

Raised when a `pg.Table` or `pg.TypeTable` violates `pgdorm`'s schema hygiene rules.

### 1. Explicit `name="..."` override (and plural-name convention)

Explicit `name="..."` overrides raise `SchemaLintError` at class definition; singular `snake_case` naming is also audited on legacy databases by `pgdorm adopt audit` (`TABLE_NAME_PLURAL`).

**What your AI agent wrote:**

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#bad_table_name -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · bad_table_name"
class _Users(
    pg.Table, name="users", schema="public"
):  # SchemaLintError: explicit name= is forbidden
    id: pg.Col[int] = pg.pk()
```
<!-- /dorm:test-code -->

**Idiomatic `pgdorm` fix:** Name the class in singular `PascalCase`; `pgdorm` derives singular `snake_case`, as the Dormitory's `BookingGuest` -> `booking_guest` shows. Avoid PostgreSQL reserved/type/column keywords (`user`, `order`, `group`, `window`, etc.) — they raise `SchemaLintError` so compiled SQL stays cleanly unquoted:

<!-- dorm:schema BookingGuest -->
```python title="examples/schema/ · BookingGuest"
class BookingGuest(DeskTable):
    booking_guest_id: Col[int] = pg.pk(default=pg.identity())
    booking_id: Col[int] = pg.fk(Booking, on_delete=pg.enums.OnDelete.CASCADE)
    guest_id: Col[int] = pg.fk(Guest, on_delete=pg.enums.OnDelete.RESTRICT)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Unique(cls.booking_id, cls.guest_id),)
```
<!-- /dorm:schema -->

### 2. Generic `id` primary key instead of `<table_name>_id`

**What your AI agent wrote:**

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#bad_pk_name -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · bad_pk_name"
class _Guest(pg.Table, schema="public"):
    id: pg.Col[int] = pg.pk()  # SchemaLintError: expected guest_id
```
<!-- /dorm:test-code -->

**Idiomatic `pgdorm` fix:** Declare `<table_name>_id` (the Dormitory's `Region` owns `region_id`) so joins emit `JOIN ... USING (region_id)` cleanly. For legacy tables with bare `id` primary keys, normalize them atomically with `pgdorm adopt scaffold` + `pgdorm adopt plan` (see the [Assimilation Handbook](../assimilation/index.md)):

<!-- dorm:schema Region -->
```python title="examples/schema/ · Region"
class Region(CoreTable):
    region_id: Col[int] = pg.pk(default=pg.identity())
    code: Col[Code] = pg.col(unique=True)
    name: Col[str]
    parent_region_id: Col[int | None] = pg.col(default=None)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.ForeignKey(
                local_refs=(cls.parent_region_id,),
                ref_cols=(cls.region_id,),
                on_delete=pg.enums.OnDelete.SET_NULL,
                deferrable=True,
                initially_deferred=True,
            ),
        )
```
<!-- /dorm:schema -->

### 3. `TypeTable` missing `*Type` suffix (or regular `Table` ending in `Type`)

**What your AI agent wrote:**

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#bad_type_table_suffix -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · bad_type_table_suffix"
class _BadRoomStatus(
    pg.TypeTable, schema="public"
):  # SchemaLintError: must end with 'Type'
    AVAILABLE = 1
```
<!-- /dorm:test-code -->

**Idiomatic `pgdorm` fix:** `pg.TypeTable` subclasses must end with `Type` (`_type`), and regular `pg.Table` subclasses cannot. The Dormitory's species lookup:

<!-- dorm:schema SpeciesType -->
```python title="examples/schema/ · SpeciesType"
class SpeciesType(pg.TypeTable, schema="core"):
    SAVANNA = 1
    FOREST = 2
    PYGMY = 3
    MAMMOTH = 4
```
<!-- /dorm:schema -->

### 4. String discriminators on polymorphic tables

**What your AI agent wrote:**

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#bad_discriminator -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · bad_discriminator"
class _Payment(pg.Table, schema="public"):
    payment_id: pg.Col[int] = pg.pk()
    kind: pg.Col[str] = pg.discriminator(PaymentMethodType)  # SchemaLintError
```
<!-- /dorm:test-code -->

**Idiomatic `pgdorm` fix:** Point `pg.discriminator(...)` at a `TypeTable` primary key backed by an `IntEnum` (see [Chapter 7](../story/07_inheritance_payments_tasks.md)):

<!-- dorm:schema Payment -->
```python title="examples/schema/ · Payment"
class Payment(DeskTable):
    payment_id: Col[int] = pg.pk(default=pg.identity())
    payment_method_type_id: Col[PaymentMethodType] = pg.discriminator(PaymentMethodType)
    booking_id: Col[int] = pg.fk(Booking, on_delete=pg.enums.OnDelete.CASCADE)
    amount: Col[Money]
    paid_at: Col[datetime] = pg.col(default=pg.now(), server_managed=True)
```
<!-- /dorm:schema -->

### 5. Partitioned table primary key missing the partition key

PostgreSQL requires every `PRIMARY KEY` / `UNIQUE` constraint on a partitioned table to include all partition-key columns. Declare a composite primary key (e.g., `(door_event_id, scanned_at)`) when `pg.PartitionBy` is returned from `@classmethod def __constraints__(cls)` (see [Chapter 15](../story/15_partitioning_door_events.md)).

### 6. Explicit `schema=`, `IMMUTABLE` volatility, `on_delete`, `UniqueNulls`, & SQL keywords

- **Mandatory `schema="..."`**: Every concrete `pg.Table` and `pg.TypeTable` must declare an explicit `schema="..."` (directly on the class or inherited from an abstract base such as `class CoreTable(pg.Table, schema="core", abstract=True):`). Omitting `schema=` or targeting `_pgdorm` raises `SchemaLintError`.
- **`IMMUTABLE` volatility on generated & index expressions**: PostgreSQL requires expressions inside `pg.Generated(...)`, expression `pg.Index(...)`, and `pg.PartitionBy(...)` to be `IMMUTABLE` (not `STABLE` or `VOLATILE`, e.g. `pg.now()` or timezone-dependent casts). `pgdorm` rejects non-`IMMUTABLE` expressions with `SchemaLintError` at model definition time.
- **Explicit `on_delete`**: Every `pg.fk(...)`, `pg.self_fk(...)`, and `pg.ForeignKey(...)` must declare `on_delete=pg.enums.OnDelete.<ACTION>` (or `pg.SetNull(...)`). Implicit `TypeTable` auto-FKs (`room_category_type_id: Col[RoomCategoryType]`) and `pg.discriminator(...)` default to `OnDelete.RESTRICT` (raising `pg.RestrictViolationError` / SQLSTATE `23001` when deleting an in-use lookup value).
- **Unified FK column naming**: Every FK column must be named `<ref_col>` (e.g. `guest_id`) or `<role>_<ref_col>` (e.g. `primary_guest_id`, `primary_voltage_level_type_id`).
- **Explicit `nulls=` on nullable `UNIQUE`**: Any nullable `pg.col(unique=True)`, `pg.Unique(...)`, or unguarded `pg.Index(..., unique=True)` must specify `nulls=pg.enums.UniqueNulls.DISTINCT` or `pg.enums.UniqueNulls.NOT_DISTINCT`.
- **PostgreSQL keyword hygiene**: Table and column names must match `^[a-z][a-z0-9_]*$` and cannot be any of PostgreSQL's `R`/`T`/`C` keywords (`order`, `user`, `group`, `window`, `table`, etc.).

---

## `JoinLintError`

Raised at query-build time when a `.join(...)` is ambiguous, unindexed, or violates `USING` symmetry.

### 1. Multiple foreign keys between the same two tables

**What your AI agent wrote:**

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#bad_ambiguous_join -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · bad_ambiguous_join"
# Both booking.primary_guest_id and booking_guest.guest_id reference guest
pg.select(Booking).join(BookingGuest).join(Guest)  # JoinLintError: ambiguous FK path
```
<!-- /dorm:test-code -->

**Idiomatic `pgdorm` fix:** Name the foreign key to follow with `via=` (or pass an explicit `on=` condition, and alias the table with `.alias(...)` if joining twice):

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#good_ambiguous_join -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · good_ambiguous_join"
party = pg.select(Booking).join(BookingGuest).join(Guest, via=BookingGuest.guest_id)
```
<!-- /dorm:test-code -->

### 2. Joining on an unindexed foreign key

By default `auto_index_fk = True` indexes foreign keys automatically. If no index covers the foreign key you join on (you disabled `auto_index_fk`, bound a legacy table, or, as in the Dormitory, `CleaningTask`'s composite `(task_id, task_kind_type_id)` foreign key to `Task` is only covered by its single-column primary key), `pgdorm` refuses to silently trigger a sequential scan.

**Idiomatic `pgdorm` fix:** Either add an index on the FK column, or explicitly acknowledge the sequential scan with a reason:

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#good_allow_seq_scan -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · good_allow_seq_scan"
q = (
    pg.select(Task)
    .join(CleaningTask)
    .allow_seq_scan(reason="cleaning_task rows match their task by primary key")
)
```
<!-- /dorm:test-code -->

### 3. `require_using=True` violated

When `require_using=True` is set on a join, both sides must share the exact `<table_name>_id` column name so PostgreSQL can emit `JOIN ... USING (...)`. For role-named FKs (like `approved_by_guest_id`), omit `require_using=True` and pass `on=...`.

---

## `UnsafeDmlError`

Raised at query-build time when `pg.update(T)` or `pg.delete(T)` has no `.where(...)` predicate.

**What your AI agent wrote:**

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#bad_unsafe_dml -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · bad_unsafe_dml"
pg.compile(pg.delete(GuestReviewArchive))  # UnsafeDmlError: full-table DELETE blocked
```
<!-- /dorm:test-code -->

**Idiomatic `pgdorm` fix:** Add a `.where(...)` clause — or, if a full-table mutation is genuinely intentional, opt in explicitly with `.allow_full_table(reason="...")`:

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#good_safe_dml -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · good_safe_dml"
# Scoped delete (almost always what you want):
scoped = pg.delete(GuestReviewArchive).where(
    GuestReviewArchive.archived_at < pg.func("now", returns=datetime)
)

# Intentional full-table clear:
full = pg.delete(GuestReviewArchive).allow_full_table(reason="archive moved to cold storage")
```
<!-- /dorm:test-code -->

---

## `QueryBuildError`

Raised at query-build time for structurally invalid SQL that would otherwise fail on PostgreSQL or produce undefined results.

### 1. Writable CTE (`pg.cte`) without `.returning(...)`

**What your AI agent wrote:**

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#bad_write_cte -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · bad_write_cte"
# Missing .returning(...) — outer query cannot reference columns from the CTE
pg.cte("claimed", pg.update(Task).set(claimed_by="night-shift").where(Task.done.is_false()))
```
<!-- /dorm:test-code -->

**Idiomatic `pgdorm` fix:** Always attach `.returning(...)` to a data-modifying CTE so its columns are typed and selectable downstream:

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#good_write_cte -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · good_write_cte"
claimed = pg.cte(
    "claimed",
    pg.update(Task)
    .set(claimed_by="night-shift")
    .where(Task.claimed_by.is_null() & Task.done.is_false())
    .returning(Task.task_id, Task.room_id),
)
```
<!-- /dorm:test-code -->

### 2. Invalid `GROUP BY`, window, or scalar expression

Common causes include mixing ungrouped columns with aggregates, passing a non-boolean expression to `.where(...)`, or referencing an unjoined table in `.select(...)`. Check the error message for the exact offending column and see the [Queries & DML Reference](../reference/queries-and-dml.md).

---

## `NoResultError` / `MultipleResultsError`

Raised at execution time by cardinality-checked helpers:

| Method | 0 rows | 1 row | 2+ rows |
| :--- | :--- | :--- | :--- |
| `pool.one(q)` | `NoResultError` | returns row | `MultipleResultsError` |
| `pool.one_or_none(q)` | returns `None` | returns row | `MultipleResultsError` |
| `pool.all(q)` | returns `[]` | returns `[row]` | returns `[...]` |

**Idiomatic `pgdorm` fix:** Use `pool.one_or_none(q)` for lookups that may legitimately miss (e.g., `GET /guests/{id}` -> HTTP 404), and add a unique filter or `.limit(1)` when calling `.one()`.

---

## `RetryablePgError`

PostgreSQL raises SQLSTATE `40001` (`serialization_failure`) under `SERIALIZABLE` / `REPEATABLE READ` contention and `40P01` (`deadlock_detected`) under conflicting lock orders. Both inherit from `pg.RetryablePgError`.

**What your AI agent wrote:**

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#bad_raw_serializable_tx -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · bad_raw_serializable_tx"
# Raw transaction without retry — crashes on transient 40001 / 40P01
async with pool.transaction(isolation=pg.enums.IsolationLevel.SERIALIZABLE) as tx:
    await transfer_balance(tx, from_id, to_id, amount)
```
<!-- /dorm:test-code -->

**Idiomatic `pgdorm` fix:** Wrap idempotent transactional work in `pool.retry_transaction(...)`, which catches `RetryablePgError` and retries with bounded backoff:

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#good_retry_transaction -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · good_retry_transaction"
async def _step(tx: pg.Transaction) -> None:
    await transfer_balance(tx, from_id, to_id, amount)

await pool.retry_transaction(
    _step, isolation=pg.enums.IsolationLevel.SERIALIZABLE, max_attempts=5
)
```
<!-- /dorm:test-code -->

For the full exception class hierarchy and SQLSTATE mapping, see [Errors & Linters Reference](../reference/errors-and-linters.md).
