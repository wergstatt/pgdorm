# Chapter 10 — Harbour Wi-Fi

<!-- dorm:hero -->
**Path 4 · Chapter 10** · 🕛 Month 2 · 07:45 · ⏱ 7 min read · 🥜🥜🥜🥜◌

`pipeline()` · `currval()` · `pg.prepare()` · `read_only()` · `stream()`

▶ Run it yourself: [`examples/124_pipelining_prepared_stream.py`](../../examples/124_pipelining_prepared_stream.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=cafe -->
> *Month 2, 07:45. The harbour café serves great espresso and 15-millisecond Wi-Fi.*
>
> **👩‍💻 Maya (worried):** Loading the desk sends three `SELECT`s. Creating a booking with an opening charge sends `BEGIN`, `INSERT booking`, `INSERT charge`, `COMMIT` — four round trips! Over this link that's 60 ms just waiting on air.
>
> **🐼 Panda (smug):** Just buy faster Wi-Fi! Or cache everything in a second database!
>
> **🦀 Ferris (happy):** Hold my claws. PostgreSQL's wire protocol lets us pack **all** of those into a single `Sync`. One round trip total.

## The mission

Network latency multiplies every sequential `await`. Over a 15 ms link, four round trips cost 60 ms even if PostgreSQL finishes in 0.4 ms. Maya applies four wire-level superpowers:

1. **Read pipelining (`pool.pipeline()`):** load the dormitory, its 12 rooms, and all guests in **1 RTT**.
2. **Write pipelining (`tx.pipeline(commit=True)` + `pg.currval()`):** send `BEGIN`, `INSERT booking`, `INSERT charge`, and `COMMIT` in **1 RTT** — without waiting for the booking ID to come back first!
3. **Compile-once prepared queries & `ReadPool`:** compile a hot query once at import time (`pg.prepare()`) and route reads through `pool.read_only()`.
4. **Server-side portal streaming (`ro.stream()`):** iterate large results in fixed chunks without buffering the entire table in Python memory.

> [!WARNING]
> **🐼 The Panda's plan**
>
<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#story10_panda_tx quote=true -->
> ```python title="tests/unit/docs/test_doc_guide_snippets.py · story10_panda_tx"
> async with pool.transaction() as tx:  # RTT 1: BEGIN
>     b = await tx.one(insert_booking)  # RTT 2: INSERT booking
>     c = await tx.one(insert_charge)  # RTT 3: INSERT charge
>     # RTT 4: COMMIT
> ```
<!-- /dorm:test-code -->
>
> Four sequential network round trips for two tiny inserts — and on a busy API server, holding a pooled connection idle across four network waits ties up pool capacity for ~4× as long per request when network latency dominates.

## 1. Three queries, one network trip

![Four sequential round trips versus one pipelined Sync containing BEGIN, two INSERTs with currval, and COMMIT](../assets/art/diagrams/rtt-ladder.svg)

`pool.pipeline()` queues every query into one wire buffer and sends a single `Sync` when the `async with` block exits:

<!-- dorm:code pipelining_prepared_stream#load_desk_in_one_rtt -->
```python title="examples/124_pipelining_prepared_stream.py · load_desk_in_one_rtt" hl_lines="15"
async def load_desk_in_one_rtt(pool: pg.Pool, dorm_id: int) -> None:
    # Pipeline three independent queries into one TCP flush / Sync = 1 single round trip.
    async with pool.trace() as tr, pool.pipeline() as pipe:
        h_dorm = pipe.add(pg.select(Dormitory).where(Dormitory.dormitory_id == dorm_id))
        h_rooms = pipe.add(
            pg.select(Room).where(Room.dormitory_id == dorm_id).order_by(Room.number.asc())
        )
        h_guests = pipe.add(pg.select(Guest).order_by(Guest.guest_id.asc()))

    dorm = h_dorm.one()
    print(
        f"desk loaded {dorm.code}: {len(h_rooms.all())} rooms, "
        f"{len(h_guests.all())} guests in {tr.rtts} RTT"
    )
    # => desk loaded LIS: 12 rooms, 3 guests in 1 RTT
```
<!-- /dorm:code -->

**What just happened**

- `pipe.add(...)` registers each query and hands back a typed handle (`h_dorm`, `h_rooms`, `h_guests`). Nothing hits the network until the `with` block exits.
- On exit, Ferris flushes all three statements under **one** `Sync` (`tr.rtts == 1`), then populates every handle with its hydrated results.

## 2. `BEGIN` + parent + child + `COMMIT` in 1 RTT

Normally you can't pipeline a child insert behind a parent insert because you don't know the parent's auto-generated primary key yet. `pg.currval(Booking.booking_id)` solves that inside PostgreSQL itself:

<!-- dorm:code pipelining_prepared_stream#book_and_bill_in_one_rtt -->
```python title="examples/124_pipelining_prepared_stream.py · book_and_bill_in_one_rtt" hl_lines="36"
async def book_and_bill_in_one_rtt(pool: pg.Pool, dorm_id: int, guest_id: int) -> None:
    # BEGIN + INSERT booking + INSERT charge referencing currval(booking_id) + COMMIT = 1 RTT!
    async with pool.trace() as tr, pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        h_booking = pipe.add(
            pg.insert(Booking)
            .values(
                Booking(
                    dormitory_id=dorm_id,
                    primary_guest_id=guest_id,
                    stay=pg.Range(lower=date(2026, 9, 1), upper=date(2026, 9, 4)),
                    reference_code="PIPE-901",
                )
            )
            .returning(Booking)
        )
        h_charge = pipe.add(
            pg.insert(Charge)
            .values(
                Charge(
                    booking_id=pg.currval(Booking.booking_id),
                    charge_kind_type_id=ChargeKind.NIGHTLY_RATE,
                    description="3-night savanna stay",
                    quantity=3,
                    unit_price=Decimal("110.00"),
                )
            )
            .returning(Charge)
        )

    booking = h_booking.one()
    charge = h_charge.one()
    print(
        f"booked {booking.reference_code} + charged EUR {charge.amount} "
        f"({tr.statement_count} stmts in {tr.rtts} RTT)"
    )
    # => booked PIPE-901 + charged EUR 330.00 (4 stmts in 1 RTT)
```
<!-- /dorm:code -->

**What just happened**

- `tx.pipeline(commit=True)` fuses lazy `BEGIN`, the `Booking` insert, the `Charge` insert, and `COMMIT` into **one** TCP flush: **4 statements in 1 RTT**.
- `pg.currval(Booking.booking_id)` resolves the exact identity sequence value PostgreSQL just allocated for `Booking` on the same session — no extra round trip to fetch `booking_id` back to Python first.
- Both `.returning(...)` payloads ride back in the same response.

## 3. Compile-once queries, `ReadPool`, and portal streaming

For hot endpoints, `pg.prepare(...)` compiles the AST and Rust SQL **once** at module import time:

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#story10_prepare -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · story10_prepare"
FIND_GUEST_BY_EMAIL = pg.prepare(lambda email: pg.select(Guest).where(Guest.email == email))
```
<!-- /dorm:test-code -->

Pair it with `pool.read_only()` and chunked server-side portal streaming:

<!-- dorm:code pipelining_prepared_stream#prepared_readonly_and_streaming -->
```python title="examples/124_pipelining_prepared_stream.py · prepared_readonly_and_streaming" hl_lines="7 14 22"
async def prepared_readonly_and_streaming(pool: pg.Pool) -> None:
    # ReadPool enforces BEGIN READ ONLY at the type & wire layer in 1 RTT.
    ro = pool.read_only()
    async with ro.trace() as tr:
        jumbo = await ro.one(FIND_GUEST_BY_EMAIL.bind("jumbo@savanna.org"))
    print(f"prepared ReadPool hit: {jumbo.full_name} in {tr.rtts} RTT")
    # => prepared ReadPool hit: Jumbo Kalahari in 1 RTT

    # E6: stream rooms incrementally in fixed server-side portal chunks without buffering all rows.
    batch_sizes: list[int] = []
    async for batch in ro.stream(pg.select(Room).order_by(Room.number.asc()), batch_size=5):
        batch_sizes.append(len(batch))
    print(f"streamed 12 rooms in batches: {batch_sizes}")
    # => streamed 12 rooms in batches: [5, 5, 2]

    # Early break cleanly closes the server portal without poisoning the pool.
    first_chunk: list[str] = []
    async for batch in ro.stream(pg.select(Room).order_by(Room.number.asc()), batch_size=3):
        first_chunk = [r.number for r in batch]
        break
    print(f"early-break stream peeked: {first_chunk}")
    # => early-break stream peeked: ['101', '102', '103']
```
<!-- /dorm:code -->

**What just happened**

- `FIND_GUEST_BY_EMAIL.bind("jumbo@savanna.org")` skips Python AST construction and Rust SQL compilation completely — only the bound parameter changes. For typed `pg.param()` placeholders, prepared DML pipelines, and PgBouncer transaction-pooler hygiene, see the dedicated [Prepared Queries Guide](../guide/prepared-queries.md).
- `pool.read_only()` returns a `ReadPool` that enforces `BEGIN READ ONLY` at both the type level (write queries won't typecheck) and the wire layer, fused into **1 RTT**.
- `ro.stream(..., batch_size=5)` fetches 5 rows at a time from a server-side PostgreSQL portal (`[5, 5, 2]` for 12 rooms). Breaking out early cleanly closes the portal without leaving the connection dirty.

> [!TIP]
> **🦀 Ferris' basement: lazy `BEGIN` and eager `Close(Portal)`**
>
> In pgdorm, entering `async with pool.transaction()` does **not** immediately send a `BEGIN` packet. It waits for your first statement (or pipeline) and prefixes `BEGIN` onto the same TCP write! Likewise, pgdorm sends `Execute { max_rows: 0 }` (which keeps PostgreSQL parallel query workers eligible) and an eager `Close(Portal)` before `Sync` so server-side memory frees immediately.

## What PostgreSQL actually received

Open the transcript and notice `round trip 6 · 4 statements pipelined` — `BEGIN`, both `INSERT`s, and `COMMIT` riding inside a single flush:

<!-- dorm:wire pipelining_prepared_stream -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 98 statements in 12 round trips (captured live on PostgreSQL)</summary>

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

-- … 19 more statements in examples/__wire__/pipelining_prepared_stream.sql
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Loaded 3 independent queries in 1 RTT with `pool.pipeline()`
> - [x] Fused `BEGIN` + parent insert + `currval()` child insert + `COMMIT` into 1 RTT
> - [x] Compiled a hot query once at import time with `pg.prepare()`
> - [x] Enforced read-only access with `pool.read_only()`
> - [x] Streamed rows in fixed chunks with `ro.stream()`, including clean early `break`

> [!TIP]
> **🧪 Try it yourself**
>
> In `book_and_bill_in_one_rtt`, try removing `commit=True` from `tx.pipeline()`. How many RTTs does `tr.rtts` report now, and which statement moved into the extra round trip?

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/runtime/pipelining/test_pipelining.py`](../../tests/integration/runtime/pipelining/test_pipelining.py) · [`tests/integration/crud/test_readonly.py`](../../tests/integration/crud/test_readonly.py) · [`tests/integration/runtime/wire/test_wire.py`](../../tests/integration/runtime/wire/test_wire.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

> [!NOTE]
> **📝 Sticky note from Management**
>
> *"Porto is open! Every morning at 06:00 I want a revenue digest: city subtotals, peanut-bar split, grand total, AND the biggest charge per city. Do NOT download every row into Python!"*

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 9 · The Endless Guest List](09_keyset_pagination_plans.md) | [Chapter 11 · The Morning Revenue Digest →](11_analytics_revenue_report.md) |
<!-- /dorm:nav -->
