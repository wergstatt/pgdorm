# Prepared Queries

For hot single-row endpoints and tight multi-statement transactions, hoist `pgd.prepare(...)` once at module import to compile the typed AST, canonical SQL, and `ShapeHash` up front. Every request then binds typed parameters straight onto the wire — keeping 100% of that client-side speedup even behind PgBouncer with `prepared_statements=False`.

*Prefer a narrative walkthrough? See [Chapter 10 — Harbour Wi-Fi](../story/10_pipelining_prepared_stream.md) in **The Elephant Dormitory**.*

---

## Why compile once?

Every ad-hoc `pgd.select(...)` or `pgd.insert(...)` call builds a fresh typed AST and compiles deterministic SQL and a `ShapeHash`. For bulk queries or dynamic search screens that cost is noise; for **hot single-row endpoints** and **tight multi-statement transactions**, hoisting `pgd.prepare(...)` eliminates per-request AST construction and SQL compilation up front (see [Point Lookups](../benchmarks/point-lookup.md) and [Multi-Statement Transaction](../benchmarks/pipeline-tx.md)).

> [!WARNING]
> **Recompiling on every hot-path request**
>
<!-- dorm:test-code tests/unit/docs/test_doc_guide_recipes.py#prepared_adhoc_loop quote=true -->
> ```python title="tests/unit/docs/test_doc_guide_recipes.py · prepared_adhoc_loop"
> async def adhoc_kiosk_tap(pool: pgd.Pool, email: str) -> Guest:
>     # Rebuilds the Python AST and compiles SQL from scratch on every single tap!
>     return await pool.one(pgd.select(Guest).where(Guest.email == email))
> ```
<!-- /dorm:test-code -->

Calling `pgd.select(Guest).where(...)` inside a 10,000 req/s handler is completely safe and still uses PostgreSQL's server-side `Parse` cache — but each request reconstructs the AST and re-runs the SQL compiler.

Hoisting `pgd.prepare(...)` to module scope turns that work into a one-time import cost.

---

## 1. Two ways to write a prepared query (`pgd.param` vs `lambda`)

`pgd.prepare()` accepts either a statement containing typed `pgd.param("name", T)` placeholders or a `lambda` factory:

- **Typed `pgd.param("name", T)`** *(recommended for `SELECT`, `UPDATE`, `DELETE`, and `in_any()`)* — carries a PEP 747 `TypeForm` so static type checkers verify that your placeholder type matches the column type (`Guest.email == pgd.param("email", int)` is a static type error!).
- **`lambda` shorthand** — compact for one-liners and the idiomatic way to parameterize `pgd.insert(Model).values(Model(...))` constructors.

<!-- dorm:code prepared_queries#kiosk_lookup_prepared -->
```python title="examples/prepared_queries.py · kiosk_lookup_prepared" hl_lines="12 13"
async def kiosk_lookup_prepared(pool: pgd.Pool) -> None:
    # Bind positionally or by keyword; zero AST or SQL compilation per call.
    async with pool.pipeline() as pipe:
        h_jumbo = pipe.add(GUEST_BY_EMAIL_FN.bind("jumbo@savanna.org"))
        h_pip = pipe.add(GUEST_BY_EMAIL.bind(email="pip@borneo.org"))
        h_both = pipe.add(GUESTS_BY_EMAILS.bind(emails=["jumbo@savanna.org", "pip@borneo.org"]))
    jumbo = h_jumbo.one()
    pip = h_pip.one()
    both = h_both.all()
    print(f"kiosk hits: {jumbo.full_name} & {pip.full_name} ({len(both)} via = ANY($1))")
    print(f"params={GUESTS_BY_EMAILS.param_names}")
    # => kiosk hits: Jumbo Kalahari & Pip Kinabatangan (2 via = ANY($1))
    # => params=('emails',)
```
<!-- /dorm:code -->

**What just happened**

- `GUEST_BY_EMAIL_FN.bind("jumbo@savanna.org")` binds positionally; `GUEST_BY_EMAIL.bind(email="pip@borneo.org")` binds by keyword. Both skip per-request AST construction and SQL compilation completely.
- `GUESTS_BY_EMAILS` uses `pgd.param("emails", list[str])` with `.in_any(...)`, compiling to a single constant-shape `WHERE guest.email = ANY($1)` — one prepared statement whether the kiosk checks 1 email or 10,000.
- You can inspect any prepared template at any time via `.param_names` (`('emails',)`) and `.sql`.

---

## 2. Prepared writes + 1-RTT pipelines (`tx.pipeline(commit=True)`)

Where `pgd.prepare()` really shines is a multi-step check-in workflow. Hoist each `INSERT`, `UPDATE`, or `DELETE` at module scope, wire child inserts to the parent primary key with `pgd.fn.currval(...)`, and bind them inside a single `tx.pipeline(commit=True)`:

<!-- dorm:code prepared_queries#prepared_dml_pipeline -->
```python title="examples/prepared_queries.py · prepared_dml_pipeline" hl_lines="30"
async def prepared_dml_pipeline(pool: pgd.Pool, dorm_id: int, guest_id: int) -> None:
    # BEGIN + INSERT booking + INSERT charge (currval) + UPDATE guest + COMMIT = 1 RTT!
    async with pool.trace() as tr, pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        h_booking = pipe.add(
            INSERT_BOOKING.bind(
                dorm_id=dorm_id,
                guest_id=guest_id,
                stay=pgd.types.Range(lower=date(2026, 10, 1), upper=date(2026, 10, 4)),
                ref="KIOSK-701",
            )
        )
        h_charge = pipe.add(
            INSERT_OPENING_CHARGE.bind(
                desc="3-night express check-in",
                nights=3,
                rate=Decimal("110.00"),
            )
        )
        h_guest = pipe.add(AWARD_PEANUT_POINTS.bind(bonus=30, guest_id=guest_id))

    booking = h_booking.one()
    charge = h_charge.one()
    guest = h_guest.one()
    assert tr.rtts == 1
    print(
        f"express check-in {booking.reference_code}: EUR {charge.amount}, "
        f"{guest.first_name} now has {guest.peanut_points} pts "
        f"({tr.statement_count} stmts in {tr.rtts} RTT)"
    )
    # => express check-in KIOSK-701: EUR 330.00, Jumbo now has 30 pts (5 stmts in 1 RTT)
```
<!-- /dorm:code -->

**What just happened**

- `BEGIN`, `INSERT booking`, `INSERT charge` (reading `currval` inside PostgreSQL), `UPDATE guest` (awarding peanut points), and `COMMIT` all flush under **one** `Sync` (`tr.rtts == 1`) with **zero** per-request AST compilation.
- Notice the idiomatic split: `INSERT_BOOKING` and `INSERT_OPENING_CHARGE` use `lambda` placeholders inside `Booking(...)` / `Charge(...)`, while `AWARD_PEANUT_POINTS` uses typed `pgd.param("bonus", int)` and `pgd.param("guest_id", int)` inside `.set(...)` and `.where(...)`.

---

## 3. `ReadPreparedQuery` vs `PreparedQuery` (type-safe read replicas)

`pgd.prepare()` preserves read/write capability in its return type:

- `pgd.prepare(pgd.select(...))` returns **`ReadPreparedQuery[RetT]`**, whose `.bind(...)` returns **`ReadBoundQuery[RetT]`** — accepted by `pool.read_only()` (`ReadPool`) and `ReadTransaction`.
- `pgd.prepare(pgd.insert(...) | pgd.update(...) | pgd.delete(...) | pgd.merge(...))` returns **`PreparedQuery[RetT]`**, whose `.bind(...)` returns **`BoundQuery[RetT]`** — **statically rejected** if you ever try to pass it to a read replica!

<!-- dorm:code prepared_queries#read_pool_type_safety -->
```python title="examples/prepared_queries.py · read_pool_type_safety" hl_lines="8"
async def read_pool_type_safety(pool: pgd.Pool) -> None:
    # pgd.prepare(pgd.select(...)) yields ReadPreparedQuery -> ReadBoundQuery for ReadPool.
    ro = pool.read_only()
    async with ro.trace() as tr:
        guest = await ro.one(GUEST_BY_EMAIL.bind(email="jumbo@savanna.org"))
    assert tr.rtts == 1
    print(f"ReadPool prepared hit: {guest.full_name} in {tr.rtts} RTT")
    # => ReadPool prepared hit: Jumbo Kalahari in 1 RTT
```
<!-- /dorm:code -->

---

## 4. Two layers of "prepared" — and why transaction poolers still benefit

`pgd.prepare()` stays fast behind PgBouncer, AWS RDS Proxy, and Supabase Supavisor in transaction-pooling mode because `pgdorm` separates preparation into **two independent layers**:

<div class="dorm-flow" role="figure" aria-label="Two layers of prepared queries across direct and PgBouncer pools">
  <div class="dorm-flow__steps">
    <div class="dorm-flow__node">
      <span class="dorm-flow__kicker">Import (once)</span>
      <span class="dorm-flow__title"><code>pgd.prepare(stmt)</code></span>
      <span class="dorm-flow__desc">Compiles typed SQL template (SQL + <code>ShapeHash</code>)</span>
    </div>
    <span class="dorm-flow__arrow" aria-hidden="true"></span>
    <div class="dorm-flow__node dorm-flow__node--amber">
      <span class="dorm-flow__kicker">Hot Request</span>
      <span class="dorm-flow__title"><code>.bind(...)</code></span>
      <span class="dorm-flow__desc">Skips AST build &amp; SQL compile on every call</span>
    </div>
  </div>
  <div class="dorm-flow__branches">
    <div class="dorm-flow__branch">
      <span class="dorm-flow__tag dorm-flow__tag--ok">Direct · prepared_statements=True</span>
      <span class="dorm-flow__title">Named PostgreSQL Parse cache</span>
      <span class="dorm-flow__desc">0 AST compile, 0 PostgreSQL parse on repeat requests.</span>
    </div>
    <div class="dorm-flow__branch">
      <span class="dorm-flow__tag">PgBouncer / Transaction Pooler · prepared_statements=False</span>
      <span class="dorm-flow__title">Unnamed statement (pooler-safe)</span>
      <span class="dorm-flow__desc">0 AST compile, zero session pinning in transaction mode.</span>
    </div>
  </div>
</div>

| Layer | Controlled by | What it skips | Works with `prepared_statements=False`? |
| :--- | :--- | :--- | :--- |
| **Client template** | `pgd.prepare(...)` | AST build + SQL compilation + `ShapeHash` | **Yes — always** |
| **Server `Parse` cache** | `Pool.connect(..., prepared_statements=True)` | PostgreSQL `Parse` + plan lookup on direct connections | Disabled intentionally to avoid proxy session pinning |

<!-- dorm:test-code tests/unit/docs/test_doc_guide_recipes.py#prepared_transaction_pooler -->
```python title="tests/unit/docs/test_doc_guide_recipes.py · prepared_transaction_pooler"
GUEST_BY_EMAIL = pgd.prepare(pgd.select(Guest).where(Guest.email == pgd.param("email", str)))


async def kiosk_behind_pooler(dsn: str, email: str) -> Guest:
    # Transaction poolers (PgBouncer / RDS Proxy / Supavisor) disable server-side Parse caching,
    # yet pgd.prepare() STILL skips Python AST + SQL compilation on every request.
    pool = await pgd.Pool.connect(
        dsn,
        pool_mode=pgd.enums.PoolMode.TRANSACTION,
        prepared_statements=False,
    )
    try:
        return await pool.one(GUEST_BY_EMAIL.bind(email=email))
    finally:
        await pool.close()
```
<!-- /dorm:test-code -->

> [!TIP]
> **Multi-schema & `search_path` isolation**
>
> A single module-level `PreparedQuery` lazily caches one compiled SQL template per `search_path` (`_cache[search_path]`). You can safely share the same `GUEST_BY_EMAIL` constant across pools pointing at different tenant schemas without ever re-declaring it.

---

## 5. When to use `pgd.prepare()` vs ad-hoc builders

Reach for `pgd.prepare()` when the SQL shape is fixed and executed repeatedly; keep dynamic filter builders ad-hoc:

<!-- dorm:test-code tests/unit/docs/test_doc_guide_recipes.py#prepared_decision_dynamic -->
```python title="tests/unit/docs/test_doc_guide_recipes.py · prepared_decision_dynamic"
def build_optional_guest_search(*, email: str | None = None, limit: int = 50) -> pgt.Select[Guest]:
    # Optional filters change the SQL shape per request — keep dynamic queries ad-hoc.
    q = pgd.select(Guest)
    if email is not None:
        q = q.where(Guest.email == email)
    return q.order_by(Guest.guest_id.asc()).limit(limit)
```
<!-- /dorm:test-code -->

| Workload | Best choice | Why |
| :--- | :--- | :--- |
| Hot single-row API lookups (`GET /guests/{id}`) | **`pgd.prepare()`** | Zero AST build & SQL compilation per request; stays effective even with `prepared_statements=False` |
| Multi-step transactional workflows (`tx.pipeline(commit=True)`) | **`pgd.prepare()`** | Zero per-call AST/SQL compilation across every statement fused into the 1-RTT pipeline |
| Fixed batch lookups (`in_any(pgd.param("ids", list[int]))`) | **`pgd.prepare()`** | Constant `= ANY($1)` shape for any batch size |
| Dynamic search screens with optional `WHERE` / `ORDER BY` clauses | **Ad-hoc `pgd.select()`** | SQL shape varies per request; `pgdorm` still caches server `Parse` per shape |
| Bulk reads/writes (5,000+ rows) | **Ad-hoc** | Wire decode / I/O dominates; per-call AST cost is negligible |

---

## 6. Everyday Query, Hydration & Tracing Ergonomics

Alongside `pgd.prepare(...)`, several typed query and runtime ergonomics keep hot paths concise and predictable:

- **Single-column scalar lists (`scalars()`):** Call `await pool.scalars(q)`, `await tx.scalars(q)`, or `handle.scalars()` inside a pipeline whenever a query projects one column (`pgd.select(Guest).columns(Guest.email)`) to receive `list[str]` directly instead of unpacking 1-tuples.
- **`pgd.fn.currval(...)` across all DML:** In addition to `pgd.insert(...)`, `pgd.fn.currval(Parent.parent_id)` works inside `Update.set(...)`, `Insert.on_conflict_do_update(...)`, and `Merge` update/insert arms — keeping dependent parent/child writes fused inside a single 1-RTT pipeline.
- **Composing `.columns(...)` + `.include(...)` + `.into(Dto)`:** Narrow parent columns with `.columns(...)`, eagerly attach nested 1:N / M:N collections via `.include(...)`, and hydrate straight into a typed dataclass or DTO via `.into(Dto)` in 1 RTT. `TypeTable` FK columns hydrate consistently as their `IntEnum` member across `.into(...)`, `.columns(...)`, and `RETURNING`.
- **Concise predicates & ranges:** Construct ranges positionally with `pgd.types.Range(lower, upper)`, test scalar membership with `Booking.stay.contains(target_date)`, combine bare `Col[bool]` columns directly with `&`, `|`, and `~` (`Guest.reinforced_floor & ~Guest.marketing_opt_in`), and pass untyped `pgd.lit(None)` for SQL `NULL` literals.
- **Task-isolated tracing:** `async with pool.trace() as tr:` uses `contextvars`, so concurrent `asyncio.gather(...)` tasks record strictly their own wire statements and RTT counts.

<!-- dorm:test-code tests/unit/docs/test_doc_guide_recipes.py#query_ergonomics_showcase -->
```python title="tests/unit/docs/test_doc_guide_recipes.py · query_ergonomics_showcase"
@dataclass(frozen=True, kw_only=True, slots=True)
class GuestSpeciesReviewsDto:
    guest_id: int
    species_type_id: SpeciesType  # Hydrates directly as the SpeciesType IntEnum member
    reviews: list[ReviewBrief]


async def query_ergonomics_examples(pool: pgd.Pool, guest_id: int) -> list[GuestSpeciesReviewsDto]:
    # 1. Single-column scalar list (`pool.scalars`, `tx.scalars`, `PipeHandle.scalars`)
    _emails: list[str] = await pool.scalars(
        pgd.select(Guest)
        .columns(Guest.email)
        .where(Guest.reinforced_floor & ~Guest.marketing_opt_in)
    )

    # 2. Positional pg.Range(lower, upper), scalar .contains(date), pg.lit(None), & currval in SET
    _stay_filter = Booking.stay.contains(date(2026, 7, 15))
    _stay_range = pgd.types.Range(date(2026, 7, 1), date(2026, 7, 31))
    _clear_phone = pgd.update(Guest).set(phone=pgd.lit(None)).where(Guest.guest_id == guest_id)
    _relink_booking = (
        pgd.update(Booking)
        .set(primary_guest_id=pgd.fn.currval(Guest.guest_id))
        .where(Booking.booking_id == 1)
    )

    # 3. Compose .columns(...) + .include(...) + .into(Dto) with IntEnum hydration
    q = (
        pgd.select(Guest)
        .columns(Guest.guest_id, Guest.species_type_id)
        .include(
            pgd.include(GuestReview, alias="reviews", order_by=(GuestReview.guest_review_id.asc(),))
        )
        .where(Guest.guest_id == guest_id)
        .into(GuestSpeciesReviewsDto)
    )
    _ = (_emails, _stay_filter, _stay_range, _clear_phone, _relink_booking)
    return await pool.all(q)
```
<!-- /dorm:test-code -->

---

## Live wire transcript

Every query above ran against PostgreSQL; expand to inspect the exact SQL and `= ANY($1)` / `currval` wire statements captured from the live example:

<!-- dorm:wire prepared_queries -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 11 statements in 3 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 3 statements pipelined ──
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE email = $1;
-- → 1 row
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE email = $1;
-- → 1 row
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE email = ANY($1)
ORDER BY guest_id ASC;
-- → 2 rows

-- ── round trip 2 · 5 statements pipelined ──
BEGIN;
INSERT INTO desk.booking (dormitory_id, primary_guest_id, booking_status_type_id, booking_channel_type_id, stay, reference_code)
VALUES ($1, $2, $3, $4, $5, $6)
RETURNING booking_id, dormitory_id, primary_guest_id, booking_status_type_id, booking_channel_type_id, stay, reference_code, created_at, updated_at;
-- → 1 row
INSERT INTO desk.charge (booking_id, charge_kind_type_id, description, quantity, unit_price)
VALUES (currval(pg_get_serial_sequence('desk.booking', 'booking_id')), $1, $2, $3, $4)
RETURNING charge_id, booking_id, charge_kind_type_id, description, quantity, unit_price, amount;
-- → 1 row
UPDATE desk.guest
SET peanut_points = peanut_points + $1
WHERE guest_id = $2
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at;
-- → 1 row
COMMIT;

-- ── round trip 3 · 3 statements pipelined ──
BEGIN READ ONLY;
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE email = $1;
-- → 1 row
COMMIT;
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **Summary**
>
> - Hoist hot fixed-shape queries to module scope with `pgd.prepare(...)`.
> - Prefer typed `pgd.param("name", T)` for `SELECT` / `UPDATE` / `DELETE` / `in_any()`, and `lambda` placeholders for `pgd.insert(Model).values(Model(...))`.
> - Combine prepared writes with `pgd.fn.currval(...)` inside `tx.pipeline(commit=True)` for 1-RTT, zero-compile workflows.
> - Rely on `ReadPreparedQuery` for static `ReadPool` safety, and keep using `pgd.prepare()` even behind PgBouncer (`prepared_statements=False`).
> - See also: [Chapter 10 — Harbour Wi-Fi](../story/10_pipelining_prepared_stream.md), [Cloud & Managed Postgres](cloud-postgres.md), and the [Queries & DML Reference](../reference/queries-and-dml.md#prepare).

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Cloud & Managed Postgres](cloud-postgres.md) | [Building Libraries on pgdorm →](library-authors.md) |
<!-- /dorm:nav -->
