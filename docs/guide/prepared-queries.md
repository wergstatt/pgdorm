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
<summary>🔭 What PostgreSQL received: 95 statements in 10 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 79 statements pipelined ──
BEGIN;
CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public;
CREATE EXTENSION IF NOT EXISTS btree_gist WITH SCHEMA public;
CREATE EXTENSION IF NOT EXISTS unaccent WITH SCHEMA public;
CREATE SCHEMA IF NOT EXISTS core;
CREATE SCHEMA IF NOT EXISTS housekeeping;
CREATE SCHEMA IF NOT EXISTS front_desk;
CREATE OR REPLACE FUNCTION front_desk.immutable_unaccent(value TEXT)
RETURNS TEXT
LANGUAGE sql
IMMUTABLE
PARALLEL SAFE
STRICT
RETURN public.unaccent('public.unaccent', value);
COMMENT ON FUNCTION front_desk.immutable_unaccent(TEXT) IS 'unaccent dictionary is pinned to public.unaccent';
CREATE TABLE IF NOT EXISTS core.species_type (
  species_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_vjlybvfa PRIMARY KEY (species_type_id),
  CONSTRAINT uq_gctslywg UNIQUE (code)
);
INSERT INTO core.species_type (species_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (species_type_id) DO NOTHING;
-- → 4 affected
CREATE TABLE IF NOT EXISTS core.room_category_type (
  room_category_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_isqnmxfy PRIMARY KEY (room_category_type_id),
  CONSTRAINT uq_wzwrddnw UNIQUE (code)
);
INSERT INTO core.room_category_type (room_category_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (room_category_type_id) DO NOTHING;
-- → 4 affected
CREATE TABLE IF NOT EXISTS core.loyalty_tier_type (
  loyalty_tier_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_moawehkq PRIMARY KEY (loyalty_tier_type_id),
  CONSTRAINT uq_jharczyy UNIQUE (code)
);
INSERT INTO core.loyalty_tier_type (loyalty_tier_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (loyalty_tier_type_id) DO NOTHING;
-- → 4 affected
CREATE TABLE IF NOT EXISTS core.region (
  region_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  code VARCHAR(8) NOT NULL,
  name TEXT NOT NULL,
  parent_region_id BIGINT,

  CONSTRAINT pk_rjsydubt PRIMARY KEY (region_id),
  CONSTRAINT uq_mkyshoqo UNIQUE (code),
  CONSTRAINT fk_czwvplpn FOREIGN KEY (parent_region_id)
    REFERENCES core.region (region_id) ON DELETE SET NULL DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX IF NOT EXISTS ix_oplurktf
  ON core.region (parent_region_id)
  WHERE parent_region_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS core.dormitory (
  dormitory_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  region_id BIGINT,
  code VARCHAR(8) NOT NULL,
  name TEXT NOT NULL,
  city TEXT NOT NULL,
  country VARCHAR(2) NOT NULL,
  timezone TEXT NOT NULL,
  check_in TIME NOT NULL,
  check_out TIME NOT NULL,
  city_tax NUMERIC(10, 2) NOT NULL DEFAULT 2.50,
  opened_on DATE NOT NULL,

  CONSTRAINT pk_urpuwojh PRIMARY KEY (dormitory_id),
  CONSTRAINT uq_ivjxbpoj UNIQUE (code),
  CONSTRAINT fk_hemmicsd FOREIGN KEY (region_id)
    REFERENCES core.region (region_id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix_injmsxfq
  ON core.dormitory (region_id)
  WHERE region_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS housekeeping.room (
  room_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  number VARCHAR(8) NOT NULL,
  floor SMALLINT NOT NULL,
  room_category_type_id INTEGER NOT NULL,
  max_weight_kg INTEGER NOT NULL DEFAULT 6000,
  max_guests SMALLINT NOT NULL,
  amenities TEXT[] NOT NULL,
  out_of_service BOOLEAN NOT NULL DEFAULT false,

  CONSTRAINT pk_firfkjph PRIMARY KEY (room_id),
  CONSTRAINT uq_shlxfdur UNIQUE (dormitory_id, number),
  CONSTRAINT fk_jwckuaya FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT fk_bychcyoy FOREIGN KEY (room_category_type_id)
    REFERENCES core.room_category_type (room_category_type_id) ON DELETE RESTRICT,
  CONSTRAINT ck_zbetsifn CHECK (max_weight_kg >= 500),
  CONSTRAINT ck_pudrvrvh CHECK (max_guests BETWEEN 1 AND 8)
);
CREATE INDEX IF NOT EXISTS ix_cgjpzwul
  ON housekeeping.room (dormitory_id, room_category_type_id)
  WHERE out_of_service IS FALSE;
CREATE INDEX IF NOT EXISTS ix_hmmggazq
  ON housekeeping.room (room_category_type_id);
CREATE TABLE IF NOT EXISTS front_desk.guest (
  guest_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  public_id UUID NOT NULL DEFAULT uuidv7(),
  email TEXT NOT NULL,
  first_name TEXT NOT NULL,
  last_name TEXT NOT NULL,
  full_name TEXT GENERATED ALWAYS AS (first_name || ' ' || last_name) VIRTUAL NOT NULL,
  species_type_id INTEGER NOT NULL DEFAULT 1,
  phone TEXT,
  country VARCHAR(2),
  birth_date DATE,
  loyalty_tier_type_id INTEGER NOT NULL DEFAULT 1,
  peanut_points BIGINT NOT NULL DEFAULT 0,
  preferences JSONB NOT NULL,
  marketing_opt_in BOOLEAN NOT NULL DEFAULT false,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),

  CONSTRAINT pk_wseermiz PRIMARY KEY (guest_id),
  CONSTRAINT uq_nrhxillz UNIQUE (public_id),
  CONSTRAINT uq_euqhjqyj UNIQUE (email),
  CONSTRAINT fk_tfsdyncw FOREIGN KEY (species_type_id)
    REFERENCES core.species_type (species_type_id) ON DELETE RESTRICT,
  CONSTRAINT fk_gxlavurt FOREIGN KEY (loyalty_tier_type_id)
    REFERENCES core.loyalty_tier_type (loyalty_tier_type_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS ix_hlopfaiy
  ON front_desk.guest (last_name, guest_id);
CREATE INDEX IF NOT EXISTS ix_guelbjgz
  ON front_desk.guest USING gin ((front_desk.immutable_unaccent(last_name)) gin_trgm_ops);
CREATE INDEX IF NOT EXISTS ix_ebqgezgc
  ON front_desk.guest (species_type_id);
CREATE INDEX IF NOT EXISTS ix_zklspgrt
  ON front_desk.guest (loyalty_tier_type_id);
CREATE TABLE IF NOT EXISTS core.booking_status_type (
  booking_status_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_tvoondlt PRIMARY KEY (booking_status_type_id),
  CONSTRAINT uq_dqtlqyuy UNIQUE (code)
);
INSERT INTO core.booking_status_type (booking_status_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8), ($9, $10)
ON CONFLICT (booking_status_type_id) DO NOTHING;
-- → 5 affected
CREATE TABLE IF NOT EXISTS core.booking_channel_type (
  booking_channel_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_syomxykx PRIMARY KEY (booking_channel_type_id),
  CONSTRAINT uq_ejhlwkrw UNIQUE (code)
);
INSERT INTO core.booking_channel_type (booking_channel_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6)
ON CONFLICT (booking_channel_type_id) DO NOTHING;
-- → 3 affected
CREATE TABLE IF NOT EXISTS core.charge_kind_type (
  charge_kind_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_wumoiojt PRIMARY KEY (charge_kind_type_id),
  CONSTRAINT uq_goztnivt UNIQUE (code)
);
INSERT INTO core.charge_kind_type (charge_kind_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (charge_kind_type_id) DO NOTHING;
-- → 4 affected
CREATE TABLE IF NOT EXISTS core.payment_method_type (
  payment_method_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_glwwving PRIMARY KEY (payment_method_type_id),
  CONSTRAINT uq_wvevhspk UNIQUE (code)
);
INSERT INTO core.payment_method_type (payment_method_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6)
ON CONFLICT (payment_method_type_id) DO NOTHING;
-- → 3 affected
CREATE TABLE IF NOT EXISTS core.task_kind_type (
  task_kind_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_umkvyitr PRIMARY KEY (task_kind_type_id),
  CONSTRAINT uq_saqyhgcl UNIQUE (code)
);
INSERT INTO core.task_kind_type (task_kind_type_id, code)
VALUES ($1, $2), ($3, $4)
ON CONFLICT (task_kind_type_id) DO NOTHING;
-- → 2 affected
CREATE TABLE IF NOT EXISTS front_desk.booking (
  booking_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  primary_guest_id BIGINT NOT NULL,
  booking_status_type_id INTEGER NOT NULL DEFAULT 2,
  booking_channel_type_id INTEGER NOT NULL DEFAULT 1,
  stay DATERANGE NOT NULL,
  reference_code TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),

  CONSTRAINT pk_pqoixbdn PRIMARY KEY (booking_id),
  CONSTRAINT uq_jdwdrdoy UNIQUE (reference_code),
  CONSTRAINT fk_kmdrxfhm FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT fk_txdzmfwe FOREIGN KEY (primary_guest_id)
    REFERENCES front_desk.guest (guest_id) ON DELETE RESTRICT,
  CONSTRAINT fk_ehvcwbxj FOREIGN KEY (booking_status_type_id)
    REFERENCES core.booking_status_type (booking_status_type_id) ON DELETE RESTRICT,
  CONSTRAINT fk_yvntgxmo FOREIGN KEY (booking_channel_type_id)
    REFERENCES core.booking_channel_type (booking_channel_type_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS ix_ypybwupj
  ON front_desk.booking (dormitory_id);
CREATE INDEX IF NOT EXISTS ix_anoydxhl
  ON front_desk.booking (primary_guest_id);
CREATE INDEX IF NOT EXISTS ix_mlojkudg
  ON front_desk.booking (booking_status_type_id);
CREATE INDEX IF NOT EXISTS ix_tzapozhe
  ON front_desk.booking (booking_channel_type_id);
CREATE TABLE IF NOT EXISTS front_desk.booking_guest (
  booking_guest_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  booking_id BIGINT NOT NULL,
  guest_id BIGINT NOT NULL,

  CONSTRAINT pk_hpkocowq PRIMARY KEY (booking_guest_id),
  CONSTRAINT uq_shpxujmv UNIQUE (booking_id, guest_id),
  CONSTRAINT fk_owzaamxo FOREIGN KEY (booking_id)
    REFERENCES front_desk.booking (booking_id) ON DELETE CASCADE,
  CONSTRAINT fk_kmscejts FOREIGN KEY (guest_id)
    REFERENCES front_desk.guest (guest_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS ix_tkafqkqu
  ON front_desk.booking_guest (guest_id);
CREATE TABLE IF NOT EXISTS front_desk.charge (
  charge_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  booking_id BIGINT NOT NULL,
  charge_kind_type_id INTEGER NOT NULL,
  description TEXT NOT NULL,
  quantity SMALLINT NOT NULL DEFAULT 1,
  unit_price NUMERIC(10, 2) NOT NULL,
  amount NUMERIC(10, 2) GENERATED ALWAYS AS (quantity * unit_price) STORED NOT NULL,

  CONSTRAINT pk_supbyifk PRIMARY KEY (charge_id),
  CONSTRAINT fk_jlslsoah FOREIGN KEY (booking_id)
    REFERENCES front_desk.booking (booking_id) ON DELETE CASCADE,
  CONSTRAINT fk_jfqpchoa FOREIGN KEY (charge_kind_type_id)
    REFERENCES core.charge_kind_type (charge_kind_type_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS ix_ncwhvopn
  ON front_desk.charge (booking_id);
CREATE INDEX IF NOT EXISTS ix_mbrvrehx
  ON front_desk.charge (charge_kind_type_id);
CREATE TABLE IF NOT EXISTS front_desk.room_assignment (
  room_id BIGINT NOT NULL,
  stay DATERANGE NOT NULL,
  booking_id BIGINT NOT NULL,

  CONSTRAINT tp_wzmntgpa PRIMARY KEY (room_id, stay WITHOUT OVERLAPS),
  CONSTRAINT fk_dqbvthyd FOREIGN KEY (room_id)
    REFERENCES housekeeping.room (room_id) ON DELETE CASCADE,
  CONSTRAINT fk_ihznyawr FOREIGN KEY (booking_id)
    REFERENCES front_desk.booking (booking_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_xenndxug
  ON front_desk.room_assignment (room_id);
CREATE INDEX IF NOT EXISTS ix_jlmokwcq
  ON front_desk.room_assignment (booking_id);
CREATE TABLE IF NOT EXISTS front_desk.rate (
  rate_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  room_category_type_id INTEGER NOT NULL,
  valid_during DATERANGE NOT NULL,
  nightly_price NUMERIC(10, 2) NOT NULL,

  CONSTRAINT pk_kxdoprrl PRIMARY KEY (rate_id),
  CONSTRAINT tu_wvgwespn UNIQUE (dormitory_id, room_category_type_id, valid_during WITHOUT OVERLAPS),
  CONSTRAINT fk_btvqvwgh FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT fk_etpolqpn FOREIGN KEY (room_category_type_id)
    REFERENCES core.room_category_type (room_category_type_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS ix_peqsrvxp
  ON front_desk.rate (dormitory_id);
CREATE INDEX IF NOT EXISTS ix_miunbiwb
  ON front_desk.rate (room_category_type_id);
CREATE TABLE IF NOT EXISTS front_desk.payment (
  payment_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  payment_method_type_id INTEGER NOT NULL,
  booking_id BIGINT NOT NULL,
  amount NUMERIC(10, 2) NOT NULL,
  paid_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  card_last4 TEXT,
  iban TEXT,
  voucher_code TEXT,

  CONSTRAINT pk_xhzdjgew PRIMARY KEY (payment_id),
  CONSTRAINT fk_ecitomuj FOREIGN KEY (payment_method_type_id)
    REFERENCES core.payment_method_type (payment_method_type_id) ON DELETE RESTRICT,
  CONSTRAINT fk_glkhjuul FOREIGN KEY (booking_id)
    REFERENCES front_desk.booking (booking_id) ON DELETE CASCADE,
  CONSTRAINT ck_yyagstqt CHECK ("payment_method_type_id" <> 1 OR ("card_last4" IS NOT NULL AND "iban" IS NULL AND "voucher_code" IS NULL)),
  CONSTRAINT ck_ryntgacf CHECK ("payment_method_type_id" <> 2 OR ("iban" IS NOT NULL AND "card_last4" IS NULL AND "voucher_code" IS NULL)),
  CONSTRAINT ck_lzbeeoik CHECK ("payment_method_type_id" <> 3 OR ("voucher_code" IS NOT NULL AND "card_last4" IS NULL AND "iban" IS NULL)),
  CONSTRAINT ck_atygaxke CHECK ("payment_method_type_id" IN (1, 2, 3))
);
CREATE INDEX IF NOT EXISTS ix_wiytzcyc
  ON front_desk.payment (payment_method_type_id);
CREATE INDEX IF NOT EXISTS ix_jxncxkqt
  ON front_desk.payment (booking_id);
CREATE TABLE IF NOT EXISTS housekeeping.task (
  task_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  task_kind_type_id INTEGER NOT NULL,
  room_id BIGINT NOT NULL,
  summary TEXT NOT NULL,
  claimed_by TEXT,
  done BOOLEAN NOT NULL DEFAULT false,

  CONSTRAINT pk_gjebsfgw PRIMARY KEY (task_id),
  CONSTRAINT uq_zeycthav UNIQUE (task_id, task_kind_type_id),
  CONSTRAINT fk_mkqjrtgu FOREIGN KEY (task_kind_type_id)
    REFERENCES core.task_kind_type (task_kind_type_id) ON DELETE RESTRICT,
  CONSTRAINT fk_fhiwczny FOREIGN KEY (room_id)
    REFERENCES housekeeping.room (room_id) ON DELETE CASCADE,
  CONSTRAINT ck_uriyjvsi CHECK ("task_kind_type_id" IN (1, 2))
);
CREATE INDEX IF NOT EXISTS ix_htrdtxsl
  ON housekeeping.task (task_kind_type_id);
CREATE INDEX IF NOT EXISTS ix_aedcgeqy
  ON housekeeping.task (room_id);
CREATE TABLE IF NOT EXISTS housekeeping.cleaning_task (
  task_id BIGINT NOT NULL,
  task_kind_type_id INTEGER NOT NULL DEFAULT 1,
  extra_towels SMALLINT NOT NULL DEFAULT 2,
  peanut_refill_kg SMALLINT NOT NULL DEFAULT 5,

  CONSTRAINT pk_hbyqsjbo PRIMARY KEY (task_id),
  CONSTRAINT fk_raxruhzq FOREIGN KEY (task_id, task_kind_type_id)
    REFERENCES housekeeping.task (task_id, task_kind_type_id) ON DELETE CASCADE,
  CONSTRAINT ck_diblexrr CHECK ("task_kind_type_id" = 1)
);
CREATE TABLE IF NOT EXISTS housekeeping.maintenance_task (
  task_id BIGINT NOT NULL,
  task_kind_type_id INTEGER NOT NULL DEFAULT 2,
  requires_welder BOOLEAN NOT NULL DEFAULT false,
  parts_cost NUMERIC(10, 2) NOT NULL DEFAULT 0.00,

  CONSTRAINT pk_slfxspyd PRIMARY KEY (task_id),
  CONSTRAINT fk_hdzbrrqh FOREIGN KEY (task_id, task_kind_type_id)
    REFERENCES housekeeping.task (task_id, task_kind_type_id) ON DELETE CASCADE,
  CONSTRAINT ck_zfbkqsie CHECK ("task_kind_type_id" = 2)
);
CREATE TABLE IF NOT EXISTS housekeeping.front_desk_note (
  front_desk_note_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  room_id BIGINT,
  message TEXT NOT NULL,

  CONSTRAINT pk_tqjhzfev PRIMARY KEY (front_desk_note_id),
  CONSTRAINT fk_nxfxutbe FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT fk_vaarujcd FOREIGN KEY (room_id)
    REFERENCES housekeeping.room (room_id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix_bjarnyne
  ON housekeeping.front_desk_note (dormitory_id, room_id);
CREATE INDEX IF NOT EXISTS ix_mapetmqh
  ON housekeeping.front_desk_note (room_id)
  WHERE room_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS front_desk.rate_plan (
  rate_plan_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  name TEXT NOT NULL,

  CONSTRAINT pk_abnjqshx PRIMARY KEY (rate_plan_id),
  CONSTRAINT uq_awnvhyfg UNIQUE (dormitory_id, rate_plan_id),
  CONSTRAINT fk_elvzrytw FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS front_desk.stay_quote (
  stay_quote_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  guest_id BIGINT NOT NULL,
  rate_plan_id BIGINT,
  nightly_price NUMERIC(10, 2) NOT NULL,

  CONSTRAINT pk_bmyvcygw PRIMARY KEY (stay_quote_id),
  CONSTRAINT fk_jqmecpex FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT fk_xoroudcc FOREIGN KEY (guest_id)
    REFERENCES front_desk.guest (guest_id) ON DELETE CASCADE,
  CONSTRAINT fk_hrktuvvc FOREIGN KEY (dormitory_id, rate_plan_id)
    REFERENCES front_desk.rate_plan (dormitory_id, rate_plan_id) ON DELETE SET NULL (rate_plan_id)
);
CREATE INDEX IF NOT EXISTS ix_ydtaiehl
  ON front_desk.stay_quote (dormitory_id);
CREATE INDEX IF NOT EXISTS ix_tfcotxaw
  ON front_desk.stay_quote (guest_id);
CREATE INDEX IF NOT EXISTS ix_lokjjkid
  ON front_desk.stay_quote (dormitory_id, rate_plan_id);
CREATE TABLE IF NOT EXISTS housekeeping.room_fixture (
  room_fixture_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  room_id BIGINT NOT NULL,
  installed_on DATE NOT NULL,

  CONSTRAINT pk_hzkuvfiz PRIMARY KEY (room_fixture_id),
  CONSTRAINT fk_nklxioli FOREIGN KEY (room_id)
    REFERENCES housekeeping.room (room_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_hdookahg
  ON housekeeping.room_fixture (room_id);
CREATE TABLE IF NOT EXISTS housekeeping.bath (
  room_fixture_id BIGINT NOT NULL,
  capacity_liters INTEGER NOT NULL,

  CONSTRAINT pk_bmipkvya PRIMARY KEY (room_fixture_id),
  CONSTRAINT fk_aqeeuzqz FOREIGN KEY (room_fixture_id)
    REFERENCES housekeeping.room_fixture (room_fixture_id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS housekeeping.mud_bath (
  room_fixture_id BIGINT NOT NULL,
  mud_temp_c SMALLINT NOT NULL,

  CONSTRAINT pk_cwvjowwn PRIMARY KEY (room_fixture_id),
  CONSTRAINT fk_mgvrgcea FOREIGN KEY (room_fixture_id)
    REFERENCES housekeeping.bath (room_fixture_id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS housekeeping.trunk_shower (
  room_fixture_id BIGINT NOT NULL,
  nozzle_count SMALLINT NOT NULL,

  CONSTRAINT pk_yxcwxdua PRIMARY KEY (room_fixture_id),
  CONSTRAINT fk_wsbjlsvk FOREIGN KEY (room_fixture_id)
    REFERENCES housekeeping.room_fixture (room_fixture_id) ON DELETE CASCADE
);
CREATE OR REPLACE FUNCTION front_desk.immutable_reference_code_created_at_booking()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  IF NEW.reference_code IS DISTINCT FROM OLD.reference_code THEN
    RAISE EXCEPTION 'column ''reference_code'' is immutable' USING ERRCODE = 'restrict_violation';
  END IF;
  IF NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'column ''created_at'' is immutable' USING ERRCODE = 'restrict_violation';
  END IF;
  RETURN NEW;
END;
$$;
CREATE OR REPLACE TRIGGER tr_immutable_reference_code_created_at
  BEFORE UPDATE ON front_desk.booking
  FOR EACH ROW
  EXECUTE FUNCTION front_desk.immutable_reference_code_created_at_booking();
CREATE OR REPLACE FUNCTION front_desk.stamp_updated_at_booking()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  NEW.updated_at := now();
  RETURN NEW;
END;
$$;
CREATE OR REPLACE TRIGGER tr_stamp_updated_at
  BEFORE INSERT OR UPDATE ON front_desk.booking
  FOR EACH ROW
  EXECUTE FUNCTION front_desk.stamp_updated_at_booking();
COMMIT;

-- … 16 more statements in examples/__wire__/prepared_queries.sql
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
| [← Cloud & Managed Postgres](cloud-postgres.md) | [Building Libraries on pgdorm →](library-authors.md) |
<!-- /dorm:nav -->
