# House Rules & Error Fixes

`pgdorm` catches schema mistakes, ambiguous joins, accidental full-table wipes, and invalid SQL shapes **before a query ever touches PostgreSQL**. If you or your AI coding agent (Cursor, Claude Code, Antigravity) hit a linter or runtime exception, find the error below for the exact cause and idiomatic fix.

> For full exception signatures and inheritance, see the [Errors & Linters Reference](../reference/errors-and-linters.md).

## Quick Symptom-to-Fix Index

| Exception | Raised When | Typical Cause | Jump To |
| :--- | :--- | :--- | :--- |
| `SchemaLintError` | Class definition / `Registry.freeze()` | Missing `schema=`, `name="..."`, `id` PK, missing `*Type` suffix, non-`IMMUTABLE` expression | [SchemaLintError](#schemalinterror) |
| `JoinLintError` | Query build (`select().join(...)`) | Multiple FKs between two tables, unindexed FK, violated `require_using=True` | [JoinLintError](#joinlinterror) |
| `ExplainPlan` assertions | `pool.explain()` in CI | Unexpected `Seq Scan`, missed index / `Index Only Scan`, or temp disk spill | [Planner Guardrails](#planner-guardrails-poolexplain) |
| `UnsafeDmlError` | Query build (`update()` / `delete()`) | `UPDATE` or `DELETE` without `.where(...)` | [UnsafeDmlError](#unsafedmlerror) |
| `QueryBuildError` | Query build | Writable CTE missing `.returning(...)`, invalid `GROUP BY` / window / expression | [QueryBuildError](#querybuilderror) |
| `NoResultError` / `MultipleResultsError` | Wire execution (`.one()`, `.one_or_none()`) | Expected 1 row, got 0 or >1 | [Result Cardinality Errors](#noresulterror-multipleresultserror) |
| `RetryablePgError` | Wire execution (`40001` / `40P01`) | Serialization failure or deadlock | [RetryablePgError](#retryablepgerror) |

---

## `SchemaLintError`

Raised when a `pgd.Table` or `pgd.TypeTable` violates `pgdorm`'s schema hygiene rules.

### 1. Explicit `name="..."` override (and plural-name convention)

Explicit `name="..."` overrides raise `SchemaLintError` at class definition; table names always derive strictly 1-to-1 from the singular `PascalCase` class name.

**Invalid:**

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#bad_table_name -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · bad_table_name"
class _Users(
    pgd.Table, name="users", schema="public"
):  # SchemaLintError: explicit name= is forbidden
    id: pgd.Col[int] = pgd.pk()
```
<!-- /dorm:test-code -->

**Fix:** Name the class in singular `PascalCase`; `pgdorm` derives singular `snake_case`, as the Dormitory's `BookingGuest` -> `booking_guest` shows. Avoid PostgreSQL reserved/type/column keywords (`user`, `order`, `group`, `window`, etc.) — they raise `SchemaLintError` so compiled SQL stays cleanly unquoted:

<!-- dorm:schema BookingGuest -->
```python title="examples/schema/ · BookingGuest"
class BookingGuest(DeskTable):
    booking_guest_id: Col[int] = pgd.pk()
    booking_id: Col[int] = pgd.fk(Booking, on_delete=pgd.enums.OnDelete.CASCADE)
    guest_id: Col[int] = pgd.fk(Guest, on_delete=pgd.enums.OnDelete.RESTRICT)

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (pgd.Unique(cls.booking_id, cls.guest_id),)
```
<!-- /dorm:schema -->

### 2. Generic `id` primary key instead of `<table_name>_id`

**Invalid:**

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#bad_pk_name -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · bad_pk_name"
class _Guest(pgd.Table, schema="public"):
    id: pgd.Col[int] = pgd.pk()  # SchemaLintError: expected guest_id
```
<!-- /dorm:test-code -->

**Fix:** Declare `<table_name>_id` (the Dormitory's `Region` owns `region_id`) so joins emit `JOIN ... USING (region_id)` cleanly. For existing brownfield databases with non-conforming legacy schemas, keep legacy tables in their own schema and build new `pgdorm`-owned schemas alongside them (see [Adopting Existing Databases](../assimilation/index.md)):

<!-- dorm:schema Region -->
```python title="examples/schema/ · Region"
class Region(CoreTable):
    region_id: Col[int] = pgd.pk()
    code: Col[Code] = pgd.col(unique=True)
    name: Col[str]
    parent_region_id: Col[int | None] = pgd.self_fk(
        on_delete=pgd.enums.OnDelete.SET_NULL,
        defer=pgd.enums.DeferMode.DEFERRED,
        default=None,
    )
```
<!-- /dorm:schema -->

### 3. `TypeTable` missing `*Type` suffix (or regular `Table` ending in `Type`)

**Invalid:**

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#bad_type_table_suffix -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · bad_type_table_suffix"
class _BadRoomStatus(
    pgd.TypeTable, schema="public"
):  # SchemaLintError: must end with 'Type'
    AVAILABLE = 1
```
<!-- /dorm:test-code -->

**Fix:** `pgd.TypeTable` subclasses must end with `Type` (`_type`), and regular `pgd.Table` subclasses cannot. Every `TypeTable` has strictly `(<table_name>_id, code)` — attach extra domain metadata via Python `@property` methods on the `IntEnum` subclass, customize code formatting with `code_fn=`, or share a schema and code convention across lookup tables via an abstract base `pgd.TypeTable(..., abstract=True, schema=..., code_fn=...)` (if stateful columns are needed, model them in a separate `pgd.Table`):

<!-- dorm:schema SpeciesType -->
```python title="examples/schema/ · SpeciesType"
class SpeciesType(pgd.TypeTable, schema="core"):
    SAVANNA = 1
    FOREST = 2
    PYGMY = 3
    MAMMOTH = 4
```
<!-- /dorm:schema -->

<!-- dorm:test-code tests/test_support/abstract_types.py#good_abstract_type_table -->
```python title="tests/test_support/abstract_types.py · good_abstract_type_table"
def upper_code(member: IntEnum) -> str:
    return member.name.upper()


def kebab_code(member: IntEnum) -> str:
    return member.name.lower().replace("_", "-")


class AbstractSchemaTypeBase(pgd.TypeTable, schema="core", abstract=True):
    @property
    def display_label(self) -> str:
        return self.name.replace("_", " ").title()


class AbstractUpperTypeBase(AbstractSchemaTypeBase, code_fn=upper_code, abstract=True):
    pass


class AbstractBareTypeBase(pgd.TypeTable, abstract=True):
    pass


class InheritedLookupType(AbstractUpperTypeBase):
    FRONT_DESK = 1
    NIGHT_AUDIT = 2
```
<!-- /dorm:test-code -->

### 4. String discriminators on polymorphic tables

**Invalid:**

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#bad_discriminator -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · bad_discriminator"
class _Payment(pgd.Table, schema="public"):
    payment_id: pgd.Col[int] = pgd.pk()
    kind: pgd.Col[str] = pgd.discriminator(PaymentMethodType)  # SchemaLintError
```
<!-- /dorm:test-code -->

**Fix:** Point `pgd.discriminator(...)` at a `TypeTable` primary key backed by an `IntEnum` (see [Chapter 7](../story/07_inheritance_payments_tasks.md)):

<!-- dorm:schema Payment -->
```python title="examples/schema/ · Payment"
class Payment(DeskTable):
    payment_id: Col[int] = pgd.pk()
    payment_method_type_id: Col[PaymentMethodType] = pgd.discriminator(PaymentMethodType)
    booking_id: Col[int] = pgd.fk(Booking, on_delete=pgd.enums.OnDelete.CASCADE)
    amount: Col[Money]
    paid_at: Col[datetime] = pgd.col(default=pgd.now(), server_managed=True)
```
<!-- /dorm:schema -->

### 5. Partitioned table primary key missing the partition key

PostgreSQL requires every `PRIMARY KEY` / `UNIQUE` constraint on a partitioned table to include all partition-key columns. Declare a composite primary key (e.g., `(door_event_id, scanned_at)`) when `pgd.PartitionBy` is returned from `@classmethod def __constraints__(cls)` (see [Chapter 15](../story/15_partitioning_door_events.md)).

### 6. Explicit `schema=`, `IMMUTABLE` volatility, `on_delete`, `UniqueNulls`, & SQL keywords

- **Mandatory `schema="..."`**: Every concrete `pgd.Table` and `pgd.TypeTable` must declare an explicit `schema="..."` (directly on the class or inherited from an abstract base such as `class CoreTable(pgd.Table, schema="core", abstract=True):` or `class CoreTypeTable(pgd.TypeTable, abstract=True, schema="core", code_fn=...):`). Omitting `schema=` or targeting reserved internal schemas (`_pgdm`, `_pgdc`) raises `SchemaLintError`.
- **`IMMUTABLE` volatility on generated & index expressions**: PostgreSQL requires expressions inside `pgd.Generated(...)`, expression `pgd.Index(...)`, and `pgd.PartitionBy(...)` to be `IMMUTABLE` (not `STABLE` or `VOLATILE`, e.g. `pgd.now()` or timezone-dependent casts). `pgdorm` rejects non-`IMMUTABLE` expressions with `SchemaLintError` at model definition time.
- **Explicit `on_delete`**: Every `pgd.fk(...)`, `pgd.self_fk(...)`, and `pgd.ForeignKey(...)` must declare `on_delete=pgd.enums.OnDelete.<ACTION>` (or `pgd.SetNull(...)`). Implicit `TypeTable` auto-FKs (`room_category_type_id: Col[RoomCategoryType]`) and `pgd.discriminator(...)` default to `OnDelete.RESTRICT` (raising `pgd.RestrictViolationError` / SQLSTATE `23001` when deleting an in-use lookup value).
- **Unified FK column naming**: Every FK column must be named `<ref_col>` (e.g. `guest_id`) or `<role>_<ref_col>` (e.g. `primary_guest_id`, `primary_voltage_level_type_id`).
- **Explicit `UniqueNulls` on nullable `UNIQUE`**: Any nullable `pgd.col(unique=...)` or unguarded `pgd.Index(..., unique=...)` must specify `unique=pgd.enums.UniqueNulls.DISTINCT` or `unique=pgd.enums.UniqueNulls.NOT_DISTINCT` (and `pgd.Unique(..., nulls=...)` requires explicit `nulls=pgd.enums.UniqueNulls.*`).
- **PostgreSQL keyword hygiene**: Table and column names must match `^[a-z][a-z0-9_]*$` and cannot be any of PostgreSQL's `R`/`T`/`C` keywords (`order`, `user`, `group`, `window`, `table`, etc.).

### 7. Untyped JSON / JSONB columns are forbidden

`pgdorm` rejects untyped `dict`, `Mapping`, `frozendict`, and `json`/`jsonb`/`jsonpath` `CustomType` or `TypeDecorator` table columns with `SchemaLintError`.

**Fix:** Use `pgd.jsonb()` with a Pydantic `BaseModel` or `@dataclass` schema for validated JSONB payloads (see [Extensions, Typed JSONB & Temporal Constraints](extensions-and-jsonb.md)), or model structured variants with typed relational columns, Single-Table Inheritance (`pgd.discriminator()` — see [Chapter 7 — Payments & Chores](../story/07_inheritance_payments_tasks.md)), or composite-FK 1:1 extension tables (see [Composite-FK 1:1 Subtype Composition](../cookbook/composite-fk-subtypes.md)).

### 8. Unreferenced `*_id` columns & ghost entities (`validate_schema_set`)

When freezing a `pgd.Registry(...).freeze()` (or running `create_all`, `to_svg_erd`, or migrations), `pgdorm` inspects every permanent table's `*_id` columns (excluding primary keys, declared FKs, and `pgd.public_id()`):

- **Forgotten FK:** If a table declares an unreferenced `*_id` column whose name matches another permanent table's primary key (e.g. `booking_id: Col[int]` without `pgd.fk(Booking, ...)`), `SchemaLintError` fails fast and points straight at the missing `pgd.fk(...)`.
- **Ghost entity:** If the same unreferenced `*_id` natural-key column repeats across two or more permanent tables (e.g. `external_account_id` copied onto two tables without a parent entity), `SchemaLintError` prompts you to normalize it into a parent table and reference it with `pgd.fk(...)`.

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#bad_unreferenced_id -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · bad_unreferenced_id"
class UnlinkedCharge(pgd.Table, schema="desk"):
    unlinked_charge_id: pgd.Col[int] = pgd.pk()
    booking_id: pgd.Col[int] = pgd.col()  # SchemaLintError: matches Booking.booking_id PK!

pgd.Registry(Booking, UnlinkedCharge).freeze()
```
<!-- /dorm:test-code -->

### 9. Readable auto-generated constraint & index naming

Every auto-generated constraint and index name (`pgd.constraint_name(...)`, `pgd.index_name(...)`) follows a deterministic, human-readable double-underscore format with a 6-letter lowercase SHA-256 hash suffix:

- **Standard (untruncated):** `<kind>__<table>__<parts>__<h6>` — for example, `fk__room__dormitory_id__dormitory__<h6>` or `ix__room__dormitory_id__room_category_type_id__<h6>` (`kind` is one of `pk`, `uq`, `fk`, `ix`, `ck`, `tp`, `tu`, `nn`).
- **Clamped at 63 bytes:** When an identifier would exceed PostgreSQL's 63-byte `NAMEDATALEN - 1` limit, `pgdorm` truncates the readable prefix cleanly on a UTF-8 boundary and uses a **triple-underscore** separator `<clamped_prefix>___<h6>` so truncation is visually obvious while collision resistance stays intact.

---

## `JoinLintError`

Raised at query-build time when a `.join(...)` is ambiguous, unindexed, or violates `USING` symmetry.

### 1. Multiple foreign keys between the same two tables

**Invalid:**

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#bad_ambiguous_join -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · bad_ambiguous_join"
# Both booking.primary_guest_id and booking_guest.guest_id reference guest
pgd.select(Booking).join(BookingGuest).join(Guest)  # JoinLintError: ambiguous FK path
```
<!-- /dorm:test-code -->

**Fix:** Name the foreign key to follow with `via=` (or pass an explicit `on=` condition, and alias the table with `.alias(...)` if joining twice):

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#good_ambiguous_join -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · good_ambiguous_join"
party = pgd.select(Booking).join(BookingGuest).join(Guest, via=BookingGuest.guest_id)
```
<!-- /dorm:test-code -->

### 2. Joining on an unindexed foreign key

By default `FkOptions(auto_index=True)` indexes foreign keys automatically. If no index covers the foreign key you join on (for example, when you disabled `FkOptions(auto_index=False)` on an append-only archive table such as `GuestReviewArchive`), `pgdorm` refuses to silently trigger a sequential scan.

**Fix:** Either add an index on the FK column, or explicitly acknowledge the sequential scan with a reason:

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#good_allow_seq_scan -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · good_allow_seq_scan"
q = (
    pgd.select(Guest)
    .join(GuestReviewArchive)
    .allow_seq_scan(reason="cold archive audit scans small archive batches intentionally")
)
```
<!-- /dorm:test-code -->

### 3. `require_using=True` violated

When `require_using=True` is set on a join, both sides must share the exact `<table_name>_id` column name so PostgreSQL can emit `JOIN ... USING (...)`. For role-named FKs (like `approved_by_guest_id`), omit `require_using=True` and pass `on=...`.

---

## Planner Guardrails (`pool.explain()`)

Compile-time checks like `JoinLintError` catch missing FK indexes before SQL leaves Python; `pool.explain()` closes the loop by verifying what **PostgreSQL's planner** actually chooses for a query — including index scans, covering `Index Only Scan`s, partition pruning, RLS predicate pushdown, and disk-spill budgets.

<!-- dorm:test-code tests/integration/docs/test_doc_quickstart_and_library.py#house_rules_explain_guardrails title="test_plans.py · pool.explain(..., analyze=True, buffers=True)" -->
```python title="test_plans.py · pool.explain(..., analyze=True, buffers=True)" hl_lines="11 12 13"
plan = await pool.explain(
    lookup,
    pgd.ExplainOptions(disable_seqscan=True, analyze=True, buffers=True),
)
plan.assert_no_seq_scan()
plan.assert_index_only_scan(dir_idx)
plan.assert_no_temp_spill()
assert plan.execution_time_ms is not None
assert plan.shared_hit_blocks is not None
print(plan.format_structure())
# => Limit
# =>   -> [Outer] Index Only Scan using ix__guest__last_name__guest_id__hlopfa on guest
# =>        index_cond: (ROW(last_name, guest_id) > ROW('Name02'::text, '0'::bigint))
```
<!-- /dorm:test-code -->

| Check / Metric | Requires | What it guarantees |
| :--- | :--- | :--- |
| `plan.assert_no_seq_scan(except_tables=...)` | default (`disable_seqscan=True`) | Fails if any non-exempt table falls back to a `Seq Scan`. |
| `plan.assert_uses_index(index_name)` | default (`disable_seqscan=True`) | Fails unless PostgreSQL's plan actually uses the named index. |
| `plan.assert_index_only_scan(index_name)` | default (`disable_seqscan=True`) | Fails unless a covering `INCLUDE` index satisfies the query via `Index Only Scan`. |
| `plan.assert_no_temp_spill()` | `analyze=True, buffers=True` | Fails if any sort, hash, or materialization node spills to temporary disk blocks. |
| `plan.format_structure()` | default or `analyze=True` | Renders a deterministic, **cost- and timing-free** plan tree for readable diffs and Syrupy `.ambr` snapshots. |
| `plan.planning_time_ms`, `execution_time_ms`, `actual_rows`, `shared_hit_blocks`, `shared_read_blocks`, `temp_written_blocks` | `analyze=True, buffers=True` | Typed runtime timing and buffer counters (`PlanNode` also exposes per-node `plan_rows`, `actual_loops`, `rows_removed_by_filter`, and `heap_fetches`). |

### Curated plan pinning vs. blanket snapshots

`pgdorm.testing.make_syrupy_extension()` serializes `ExplainPlan` directly into cost-free `.ambr` snapshots (`assert plan == pg_snapshot`), while keeping runtime timing and buffer metrics out of `format_structure()`.

- **Pin curated, architecturally critical plans** in a dedicated suite (keyset pagination, covering `Index Only Scan`, partition pruning, RLS tenant pushdown, lateral `.include()`, `= ANY($1)`, and staged `MERGE`) — alongside explicit `assert_uses_index(...)` / `assert_no_seq_scan()` assertions so intent stays obvious in review.
- **Avoid blanket-snapshotting every toy test:** unlike wire SQL (which is deterministic from the compiler), planner choices vary across PostgreSQL majors and tiny 1-page tables. Pair `ExplainOptions(disable_seqscan=True)` with curated snapshots pinned to one CI server major; see [Chapter 9 — Keyset Pagination & Plans](../story/09_keyset_pagination_plans.md) and [Chapter 20 — Testing Your App](../story/20_testing_your_app.md).

---

## `UnsafeDmlError`

Raised at query-build time when `pgd.update(T)` or `pgd.delete(T)` has no `.where(...)` predicate.

**Invalid:**

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#bad_unsafe_dml -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · bad_unsafe_dml"
pgd.compile(pgd.delete(GuestReviewArchive))  # UnsafeDmlError: full-table DELETE blocked
```
<!-- /dorm:test-code -->

**Fix:** Add a `.where(...)` clause — or, if a full-table mutation is genuinely intentional, opt in explicitly with `.allow_full_table(reason="...")`:

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#good_safe_dml -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · good_safe_dml"
# Scoped delete (almost always what you want):
scoped = pgd.delete(GuestReviewArchive).where(
    GuestReviewArchive.archived_at < pgd.func("now", returns=datetime)
)

# Intentional full-table clear:
full = pgd.delete(GuestReviewArchive).allow_full_table(reason="archive moved to cold storage")
```
<!-- /dorm:test-code -->

---

## `QueryBuildError`

Raised at query-build time for structurally invalid SQL that would otherwise fail on PostgreSQL or produce undefined results.

### 1. Writable CTE (`pgd.cte`) without `.returning(...)`

**Invalid:**

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#bad_write_cte -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · bad_write_cte"
# Missing .returning(...) — outer query cannot reference columns from the CTE
pgd.cte(
    "claimed", pgd.update(Task).set(claimed_by="night-shift").where(Task.done.is_false())
)
```
<!-- /dorm:test-code -->

**Fix:** Always attach `.returning(...)` to a data-modifying CTE so its columns are typed and selectable downstream:

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#good_write_cte -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · good_write_cte"
claimed = pgd.cte(
    "claimed",
    pgd.update(Task)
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

**Fix:** Use `pool.one_or_none(q)` for lookups that may legitimately miss (e.g., `GET /guests/{id}` -> HTTP 404), and add a unique filter or `.limit(1)` when calling `.one()`.

---

## `RetryablePgError`

PostgreSQL raises SQLSTATE `40001` (`serialization_failure`) under `SERIALIZABLE` / `REPEATABLE READ` contention and `40P01` (`deadlock_detected`) under conflicting lock orders. Both inherit from `pgd.RetryablePgError`.

**Invalid:**

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#bad_raw_serializable_tx -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · bad_raw_serializable_tx"
# Raw transaction without retry — crashes on transient 40001 / 40P01
async with pool.transaction(
    pgd.TxOptions(isolation=pgd.enums.IsolationLevel.SERIALIZABLE)
) as tx:
    await transfer_balance(tx, from_id, to_id, amount)
```
<!-- /dorm:test-code -->

**Fix:** Wrap idempotent transactional work in `pool.retry_transaction(...)`, which catches `RetryablePgError` and retries with bounded backoff:

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#good_retry_transaction -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · good_retry_transaction"
async def _step(tx: pgd.Transaction) -> None:
    await transfer_balance(tx, from_id, to_id, amount)

await pool.retry_transaction(
    _step,
    options=pgd.TxOptions(isolation=pgd.enums.IsolationLevel.SERIALIZABLE),
    retry=pgd.RetryPolicy(max_attempts=5),
)
```
<!-- /dorm:test-code -->

For the full exception class hierarchy and SQLSTATE mapping, see [Errors & Linters Reference](../reference/errors-and-linters.md).
