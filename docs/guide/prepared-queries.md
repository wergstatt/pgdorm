# Prepared Queries — The Express Check-In Lane

<!-- dorm:comic scene=cafe -->
> *Rush hour at the Lisbon & Porto kiosks. Jumbo and Pip tap their keycards fifty times an hour.*
>
> **👩‍💻 Maya (worried):** The kiosk runs the exact same guest lookup and check-in transaction thousands of times a day. Even in 1 RTT, rebuilding the Python AST and compiling SQL on every single tap feels wasteful!
>
> **🐼 Panda (smug):** Easy! Just stash raw SQL strings in a Python dict and format the values right in!
>
> **🦀 Ferris (happy):** No raw strings on my watch. Hoist `pg.prepare(...)` once at module import — I compile the Rust IR, canonical SQL, and `ShapeHash` once, and every tap just binds parameters straight onto the wire.
>
> **🦏 Rocco (neutral):** And even when I run transaction pooling with `prepared_statements=False`, Maya still keeps 100% of that client-side speedup.

---

## Why compile once?

Every ad-hoc `pg.select(...)` or `pg.insert(...)` call builds a fresh typed Python AST and crosses into Rust to compile deterministic SQL and a `ShapeHash`. For bulk queries or dynamic search screens that cost is noise; for **hot single-row endpoints** and **tight multi-statement transactions** it is roughly half of your client CPU (see [Point Lookups](../benchmarks/point-lookup.md) and [Multi-Statement Transaction](../benchmarks/pipeline-tx.md)).

> [!WARNING]
> **🐼 The Panda's plan**
>
<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#prepared_panda_loop quote=true -->
> ```python title="tests/unit/docs/test_doc_guide_snippets.py · prepared_panda_loop"
> async def panda_kiosk_tap(pool: pg.Pool, email: str) -> Guest:
>     # Rebuilds the Python AST and compiles Rust SQL from scratch on every single tap!
>     return await pool.one(pg.select(Guest).where(Guest.email == email))
> ```
<!-- /dorm:test-code -->
>
> Calling `pg.select(Guest).where(...)` inside a 10,000 req/s kiosk handler is completely safe and still uses PostgreSQL's server-side `Parse` cache — but Python reconstructs the AST and re-runs the Rust compiler on every single request.

Hoisting `pg.prepare(...)` to module scope turns that work into a one-time import cost.

---

## 1. Two ways to write a prepared query (`pg.param` vs `lambda`)

`pg.prepare()` accepts either a statement containing typed `pg.param("name", T)` placeholders or a `lambda` factory:

- **Typed `pg.param("name", T)`** *(recommended for `SELECT`, `UPDATE`, `DELETE`, and `in_any()`)* — carries a PEP 747 `TypeForm` so static type checkers verify that your placeholder type matches the column type (`Guest.email == pg.param("email", int)` is a static type error!).
- **`lambda` shorthand** — compact for one-liners and the idiomatic way to parameterize `pg.insert(Model).values(Model(...))` constructors.

<!-- dorm:code prepared_queries#kiosk_lookup_prepared -->
```python title="examples/144_prepared_queries.py · kiosk_lookup_prepared" hl_lines="8 9"
async def kiosk_lookup_prepared(pool: pg.Pool) -> None:
    # Bind positionally or by keyword; zero Python AST or Rust SQL compilation per call.
    jumbo = await pool.one(GUEST_BY_EMAIL_FN.bind("jumbo@savanna.org"))
    pip = await pool.one(GUEST_BY_EMAIL.bind(email="pip@borneo.org"))
    both = await pool.all(GUESTS_BY_EMAILS.bind(emails=["jumbo@savanna.org", "pip@borneo.org"]))
    print(f"kiosk hits: {jumbo.full_name} & {pip.full_name} ({len(both)} via = ANY($1))")
    print(f"params={GUESTS_BY_EMAILS.param_names}")
    # => kiosk hits: Jumbo Kalahari & Pip Kinabatangan (2 via = ANY($1))
    # => params=('emails',)
```
<!-- /dorm:code -->

**What just happened**

- `GUEST_BY_EMAIL_FN.bind("jumbo@savanna.org")` binds positionally; `GUEST_BY_EMAIL.bind(email="pip@borneo.org")` binds by keyword. Both skip Python AST construction and Rust SQL compilation completely.
- `GUESTS_BY_EMAILS` uses `pg.param("emails", list[str])` with `.in_any(...)`, compiling to a single constant-shape `WHERE guest.email = ANY($1)` — one prepared statement whether the kiosk checks 1 email or 10,000.
- You can inspect any prepared template at any time via `.param_names` (`('emails',)`) and `.sql`.

---

## 2. Prepared writes + 1-RTT pipelines (`tx.pipeline(commit=True)`)

Where `pg.prepare()` really shines is a multi-step check-in workflow. Hoist each `INSERT`, `UPDATE`, or `DELETE` at module scope, wire child inserts to the parent primary key with `pg.currval(...)`, and bind them inside a single `tx.pipeline(commit=True)`:

<!-- dorm:code prepared_queries#prepared_dml_pipeline -->
```python title="examples/144_prepared_queries.py · prepared_dml_pipeline" hl_lines="30"
async def prepared_dml_pipeline(pool: pg.Pool, dorm_id: int, guest_id: int) -> None:
    # BEGIN + INSERT booking + INSERT charge (currval) + UPDATE guest + COMMIT = 1 RTT!
    async with pool.trace() as tr, pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        h_booking = pipe.add(
            INSERT_BOOKING.bind(
                dorm_id=dorm_id,
                guest_id=guest_id,
                stay=pg.Range(lower=date(2026, 10, 1), upper=date(2026, 10, 4)),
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
- Notice the idiomatic split: `INSERT_BOOKING` and `INSERT_OPENING_CHARGE` use `lambda` placeholders inside `Booking(...)` / `Charge(...)`, while `AWARD_PEANUT_POINTS` uses typed `pg.param("bonus", int)` and `pg.param("guest_id", int)` inside `.set(...)` and `.where(...)`.

---

## 3. `ReadPreparedQuery` vs `PreparedQuery` (type-safe read replicas)

`pg.prepare()` preserves read/write capability in its return type:

- `pg.prepare(pg.select(...))` returns **`ReadPreparedQuery[RetT]`**, whose `.bind(...)` returns **`ReadBoundQuery[RetT]`** — accepted by `pool.read_only()` (`ReadPool`) and `ReadTransaction`.
- `pg.prepare(pg.insert(...) | pg.update(...) | pg.delete(...) | pg.merge(...))` returns **`PreparedQuery[RetT]`**, whose `.bind(...)` returns **`BoundQuery[RetT]`** — **statically rejected** if you ever try to pass it to a read replica!

<!-- dorm:code prepared_queries#read_pool_type_safety -->
```python title="examples/144_prepared_queries.py · read_pool_type_safety" hl_lines="8"
async def read_pool_type_safety(pool: pg.Pool) -> None:
    # pg.prepare(pg.select(...)) yields ReadPreparedQuery -> ReadBoundQuery, accepted by ReadPool.
    ro = pool.read_only()
    async with ro.trace() as tr:
        guest = await ro.one(GUEST_BY_EMAIL.bind(email="jumbo@savanna.org"))
    assert tr.rtts == 1
    print(f"ReadPool prepared hit: {guest.full_name} in {tr.rtts} RTT")
    # => ReadPool prepared hit: Jumbo Kalahari in 1 RTT
```
<!-- /dorm:code -->

---

## 4. Two layers of "prepared" — and why Rocco still loves `pg.prepare()`

A common misconception is that `pg.prepare()` stops working behind **Rocco the Bouncer** (PgBouncer, AWS RDS Proxy, or Supabase Supavisor in transaction-pooling mode). In reality, `pgdorm` separates preparation into **two independent layers**:

```mermaid
flowchart LR
    A["Module import (once)"] --> B["pg.prepare(stmt)"]
    B --> C["Compiled Rust template (SQL + ShapeHash)"]
    C --> D["Hot request: .bind(...)"]
    D --> E{"Pool mode"}
    E -- "Direct (prepared_statements=True)" --> F["Named PG Parse cache (0 AST compile, 0 PG parse)"]
    E -- "Rocco / PgBouncer (prepared_statements=False)" --> G["Unnamed statement (0 AST compile, pooler-safe)"]
```

| Layer | Controlled by | What it skips | Works with `prepared_statements=False`? |
| :--- | :--- | :--- | :--- |
| **Client template** | `pg.prepare(...)` | Python AST build + Rust IR/SQL compilation + `ShapeHash` | **Yes — always** |
| **Server `Parse` cache** | `Pool.connect(..., prepared_statements=True)` | PostgreSQL `Parse` + plan lookup on direct connections | Disabled intentionally to avoid proxy session pinning |

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#prepared_rocco_pooler -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · prepared_rocco_pooler"
GUEST_BY_EMAIL = pg.prepare(pg.select(Guest).where(Guest.email == pg.param("email", str)))


async def kiosk_behind_rocco(dsn: str, email: str) -> Guest:
    # Rocco (PgBouncer / RDS Proxy / Supavisor) disables server-side Parse caching,
    # yet pg.prepare() STILL skips Python AST + Rust SQL compilation on every request.
    pool = await pg.Pool.connect(
        dsn,
        pool_mode=pg.enums.PoolMode.TRANSACTION,
        prepared_statements=False,
    )
    try:
        return await pool.one(GUEST_BY_EMAIL.bind(email=email))
    finally:
        await pool.close()
```
<!-- /dorm:test-code -->

> [!TIP]
> **🦀 Ferris' basement: Multi-schema & `search_path` isolation**
>
> A single module-level `PreparedQuery` lazily caches one compiled Rust template per `search_path` (`_cache[search_path]`). You can safely share the same `GUEST_BY_EMAIL` constant across pools pointing at different tenant schemas without ever re-declaring it.

---

## 5. When to use `pg.prepare()` vs ad-hoc builders

Reach for `pg.prepare()` when the SQL shape is fixed and executed repeatedly; keep dynamic filter builders ad-hoc:

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#prepared_decision_dynamic -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · prepared_decision_dynamic"
def build_optional_guest_search(*, email: str | None = None, limit: int = 50) -> pg.Select[Guest]:
    # Optional filters change the SQL shape per request — keep dynamic queries ad-hoc.
    q = pg.select(Guest)
    if email is not None:
        q = q.where(Guest.email == email)
    return q.order_by(Guest.guest_id.asc()).limit(limit)
```
<!-- /dorm:test-code -->

| Workload | Best choice | Why |
| :--- | :--- | :--- |
| Hot single-row API lookups (`GET /guests/{id}`) | **`pg.prepare()`** | Cuts client CPU ~2×; zero AST build per request |
| Multi-step transactional workflows (`tx.pipeline(commit=True)`) | **`pg.prepare()`** | Cuts client CPU >3× alongside 1-RTT pipelining |
| Fixed batch lookups (`in_any(pg.param("ids", list[int]))`) | **`pg.prepare()`** | Constant `= ANY($1)` shape for any batch size |
| Dynamic search screens with optional `WHERE` / `ORDER BY` clauses | **Ad-hoc `pg.select()`** | SQL shape varies per request; `pgdorm` still caches server `Parse` per shape |
| Bulk reads/writes (5,000+ rows) or Arrow `COPY BINARY` | **Ad-hoc** | Wire decode / I/O dominates; per-call AST cost is negligible |

---

## Live wire transcript

Every query above ran against PostgreSQL; expand to inspect the exact SQL and `= ANY($1)` / `currval` wire statements captured from the live example:

<!-- dorm:wire prepared_queries -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 16 statements in 9 round trips (captured live on PostgreSQL)</summary>

```sql
-- ⚙ schema setup (create_all): 57 statements omitted · full transcript in examples/__wire__/prepared_queries.sql

-- ── round trip 1 · 2 statements pipelined ──
BEGIN;
INSERT INTO "dormitory" ("region_id", "code", "name", "city", "country", "timezone", "check_in", "check_out", "city_tax", "opened_on")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
RETURNING "dormitory_id", "region_id", "code", "name", "city", "country", "timezone", "check_in", "check_out", "city_tax", "opened_on";
-- → 1 row

-- ── round trip 2 ──
INSERT INTO "room" ("dormitory_id", "number", "floor", "room_category_type_id", "max_weight_kg", "max_guests", "amenities", "out_of_service")
VALUES
  ($1, $2, $3, $4, $5, $6, $7, $8),
  ($9, $10, $11, $12, $13, $14, $15, $16),
  ($17, $18, $19, $20, $21, $22, $23, $24),
  ($25, $26, $27, $28, $29, $30, $31, $32),
  ($33, $34, $35, $36, $37, $38, $39, $40),
  ($41, $42, $43, $44, $45, $46, $47, $48),
  ($49, $50, $51, $52, $53, $54, $55, $56),
  ($57, $58, $59, $60, $61, $62, $63, $64),
  ($65, $66, $67, $68, $69, $70, $71, $72),
  ($73, $74, $75, $76, $77, $78, $79, $80),
  ($81, $82, $83, $84, $85, $86, $87, $88),
  ($89, $90, $91, $92, $93, $94, $95, $96)
RETURNING "room_id", "dormitory_id", "number", "floor", "room_category_type_id", "max_weight_kg", "max_guests", "amenities", "out_of_service";
-- → 12 rows

-- ── round trip 3 ──
INSERT INTO "guest" ("email", "first_name", "last_name", "species_type_id", "phone", "country", "birth_date", "loyalty_tier_type_id", "peanut_points", "preferences", "marketing_opt_in")
SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5, u.c6, u.c7, u.c8, u.c9, u.c10
FROM unnest($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, c6, c7, c8, c9, c10, ord)
ORDER BY u.ord
RETURNING "guest_id", "public_id", "email", "first_name", "last_name", "full_name", "species_type_id", "phone", "country", "birth_date", "loyalty_tier_type_id", "peanut_points", "preferences", "marketing_opt_in", "created_at";
-- → 3 rows

-- ── round trip 4 ──
COMMIT;

-- ── round trip 5 ──
SELECT
  "guest_id",
  "public_id",
  "email",
  "first_name",
  "last_name",
  "full_name",
  "species_type_id",
  "phone",
  "country",
  "birth_date",
  "loyalty_tier_type_id",
  "peanut_points",
  "preferences",
  "marketing_opt_in",
  "created_at"
FROM "guest"
WHERE "email" = $1;
-- → 1 row

-- ── round trip 6 ──
SELECT
  "guest_id",
  "public_id",
  "email",
  "first_name",
  "last_name",
  "full_name",
  "species_type_id",
  "phone",
  "country",
  "birth_date",
  "loyalty_tier_type_id",
  "peanut_points",
  "preferences",
  "marketing_opt_in",
  "created_at"
FROM "guest"
WHERE "email" = $1;
-- → 1 row

-- ── round trip 7 ──
SELECT
  "guest_id",
  "public_id",
  "email",
  "first_name",
  "last_name",
  "full_name",
  "species_type_id",
  "phone",
  "country",
  "birth_date",
  "loyalty_tier_type_id",
  "peanut_points",
  "preferences",
  "marketing_opt_in",
  "created_at"
FROM "guest"
WHERE "email" = ANY($1)
ORDER BY "guest_id" ASC;
-- → 2 rows

-- ── round trip 8 · 5 statements pipelined ──
BEGIN;
INSERT INTO "booking" ("dormitory_id", "primary_guest_id", "booking_status_type_id", "booking_channel_type_id", "stay", "reference_code")
VALUES ($1, $2, $3, $4, $5, $6)
RETURNING "booking_id", "dormitory_id", "primary_guest_id", "booking_status_type_id", "booking_channel_type_id", "stay", "reference_code", "created_at";
-- → 1 row
INSERT INTO "charge" ("booking_id", "charge_kind_type_id", "description", "quantity", "unit_price")
VALUES (currval(pg_get_serial_sequence('"booking"', 'booking_id')), $1, $2, $3, $4)
RETURNING "charge_id", "booking_id", "charge_kind_type_id", "description", "quantity", "unit_price", "amount";
-- → 1 row
UPDATE "guest"
SET "peanut_points" = "peanut_points" + $1
WHERE "guest_id" = $2
RETURNING "guest_id", "public_id", "email", "first_name", "last_name", "full_name", "species_type_id", "phone", "country", "birth_date", "loyalty_tier_type_id", "peanut_points", "preferences", "marketing_opt_in", "created_at";
-- → 1 row
COMMIT;

-- ── round trip 9 · 3 statements pipelined ──
BEGIN READ ONLY;
SELECT
  "guest_id",
  "public_id",
  "email",
  "first_name",
  "last_name",
  "full_name",
  "species_type_id",
  "phone",
  "country",
  "birth_date",
  "loyalty_tier_type_id",
  "peanut_points",
  "preferences",
  "marketing_opt_in",
  "created_at"
FROM "guest"
WHERE "email" = $1;
-- → 1 row
COMMIT;
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - Hoist hot fixed-shape queries to module scope with `pg.prepare(...)`.
> - Prefer typed `pg.param("name", T)` for `SELECT` / `UPDATE` / `DELETE` / `in_any()`, and `lambda` placeholders for `pg.insert(Model).values(Model(...))`.
> - Combine prepared writes with `pg.currval(...)` inside `tx.pipeline(commit=True)` for 1-RTT, zero-compile workflows.
> - Rely on `ReadPreparedQuery` for static `ReadPool` safety, and keep using `pg.prepare()` even behind PgBouncer (`prepared_statements=False`).
> - See also: [Chapter 10 — Harbour Wi-Fi](../story/10_pipelining_prepared_stream.md), [Cloud & Managed Postgres](cloud-postgres.md), and the [Queries & DML Reference](../reference/queries-and-dml.md#prepare).

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Cloud & Managed Postgres](cloud-postgres.md) | [Production Apps & Wiring →](production-apps.md) |
<!-- /dorm:nav -->
