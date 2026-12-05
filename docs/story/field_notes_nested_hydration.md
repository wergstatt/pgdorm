# Field Note 3 — One Trip Through Seven Tables

<!-- dorm:hero -->
**Field Notes · Design & Internals** · 🕛 Post-Launch · 15:40 · ⏱ 5 min read · 🥜🥜🥜🥜◌

`Select.into()` · `LEFT JOIN SubDto | None` · `split_load()` · `pool.json()` · `__slots__`

▶ Run it yourself: [`examples/234_nested_hydration_and_graphs.py`](../../examples/234_nested_hydration_and_graphs.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=basement -->
> *Post-Launch, 15:40. The lobby concierge wants a single Stay Board showing every booking's guest, dormitory, region, assigned room, folio charges, and payments.*
>
> **👩‍💻 Maya (neutral):** I can write a five-table `JOIN` for the scalar chain — `Booking -> Guest`, `Dormitory -> Region`, `RoomAssignment -> Room` — but I don't want to hand-slice a 12-column flat tuple in Python, and I definitely don't want a Cartesian blowup when I add `Charge[]` and `Payment[]`.
>
> **🦀 Ferris (smug):** Two tools, zero magic. Use explicit nested `Select.into(ConciergeStayCard)` to hydrate the 1:1 / N:1 chain directly into `__slots__` dataclasses in Rust in **1 RTT**, and pair it with `pool.split_load()` for the two independent 1:N lists in **2 RTTs** — or `pool.json()` when the client just wants JSON.

## Explicit nested graphs vs. hidden auto-joins

Many ORMs hide multi-table loading behind `selectinload()` / `joinedload()` metadata on the model class. That makes it easy to trigger N+1 queries or accidental 4-table joins far from the call site.

`pgdorm` keeps **every join explicit in the query**, and lets you project the result directly into a nested dataclass tree with `.into(ConciergeStayCard)`:

- **Multi-hop `JOIN ... USING` & `via=`**: `Booking -> Guest`, `Booking -> Dormitory -> Region`, and `Booking -> RoomAssignment -> Room` are written right in the `Select` pipeline (`JoinLintError` catches ambiguous FKs at build time).
- **NULL-safe `LEFT JOIN` sub-DTOs**: `room: RoomCard | None` and `region: RegionCard | None` automatically become `None` when the outer-joined side has no matching row.
- **Rust-side `__slots__` hydration**: `ConciergeStayCard` and all nested cards are `frozen=True, slots=True` dataclasses with zero `__dict__` overhead, hydrated in **1 RTT**.

---

## 1. Multi-hop `Select.into(NestedDto)` in 1 RTT

<!-- dorm:code nested_hydration_and_graphs#nested_into_multi_hop_board -->
```python title="examples/234_nested_hydration_and_graphs.py · nested_into_multi_hop_board" hl_lines="22"
async def nested_into_multi_hop_board(pool: pg.Pool) -> None:
    # Explicit multi-hop JOIN + LEFT JOIN hydrated into nested __slots__ dataclasses in 1 RTT.
    # Zero implicit auto-joins, zero global state, and NULL-safe SubDto | None handling.
    async with pool.trace() as tr:
        cards = await pool.all(
            pg.select(Booking)
            .join(Guest, via=Booking.primary_guest_id)
            .join(Dormitory)
            .join(Region, kind=pg.enums.JoinKind.LEFT)
            .join(RoomAssignment, kind=pg.enums.JoinKind.LEFT)
            .join(Room, via=RoomAssignment.room_id, kind=pg.enums.JoinKind.LEFT)
            .order_by(Booking.reference_code.asc())
            .into(ConciergeStayCard)
        )
    has_dict = any(hasattr(c, "__dict__") or hasattr(c.guest, "__dict__") for c in cards)
    summary = ", ".join(
        f"{c.reference_code}({c.guest.full_name.split()[0]}@{c.dormitory.code}/"
        f"rm={c.room.number if c.room else 'none'})"
        for c in cards
    )
    print(f"board ({tr.rtts} RTT, __dict__={has_dict}): {summary}")
    # => board (1 RTT, __dict__=False): FN-NH-001(Jumbo@LIS/rm=304), FN-NH-002(Pip@LIS/rm=none)
```
<!-- /dorm:code -->

**What just happened**

- One single `SELECT` fetched `Booking`, `Guest`, `Dormitory`, `Region` (`LEFT JOIN`), `RoomAssignment` (`LEFT JOIN`), and `Room` (`LEFT JOIN`) in **1 RTT**.
- `FN-NH-001` hydrated `room=RoomCard(number='304')`; `FN-NH-002` (not yet assigned a room) cleanly hydrated `room=None`.
- Every hydrated card is a bare `__slots__` value (`__dict__=False`) with zero global state or Identity Map tracking.

---

## 2. Avoiding the `M × N` Cartesian trap with `split_load()` and `pool.json()`

> [!WARNING]
> **🐼 The Panda's plan: Joining two 1:N child tables in one `SELECT`**
>
> Joining `Booking -> Charge` (3 rows) **and** `Booking -> Payment` (2 rows) in the same `SELECT` multiplies them into `3 × 2 = 6` rows for a single booking! At 50 charges and 20 payments, one booking explodes into 1,000 duplicate wire rows.

Instead, `pool.split_load()` fetches the parent bookings in RTT 1 and pipelines independent `= ANY($1)` child queries for `Charge` and `Payment` in RTT 2 (**2 RTTs total**, constant SQL shape, zero Cartesian duplication). And when an API endpoint only needs JSON, `pool.json()` serializes directly inside PostgreSQL in **1 RTT**:

<!-- dorm:code nested_hydration_and_graphs#split_load_vs_cartesian_trap -->
```python title="examples/234_nested_hydration_and_graphs.py · split_load_vs_cartesian_trap" hl_lines="11 39 49"
async def split_load_vs_cartesian_trap(pool: pg.Pool) -> None:
    # 1. Naive multi-1:N JOIN multiplies M charges x N payments (3 x 2 = 6 rows for 1 booking!).
    naive_rows = await pool.all(
        pg.select(Booking)
        .join(Charge)
        .join(Payment)
        .columns(Booking.reference_code, Charge.charge_id, Payment.payment_id)
        .where(Booking.reference_code == "FN-NH-001")
    )
    print(f"naive multi-1:N JOIN rows={len(naive_rows)} (3 charges x 2 payments Cartesian trap)")
    # => naive multi-1:N JOIN rows=6 (3 charges x 2 payments Cartesian trap)

    # 2. pool.split_load() fetches parents, then pipelines child = ANY($1) queries in 2 RTTs.
    charges_rel = pg.SplitRelation(
        name="charges",
        child_table=Charge,
        child_fk=Charge.booking_id,
        parent_key=Booking.booking_id,
        order_by=(Charge.charge_id.asc(),),
    )
    payments_rel = pg.SplitRelation(
        name="payments",
        child_table=Payment,
        child_fk=Payment.booking_id,
        parent_key=Booking.booking_id,
        order_by=(Payment.payment_id.asc(),),
    )
    async with pool.trace() as tr:
        bundle = await pool.split_load(
            pg.select(Booking).order_by(Booking.reference_code.asc()),
            relations=(charges_rel, payments_rel),
        )
    counts = ", ".join(
        f"{b.reference_code}(c={len(bundle.for_parent(charges_rel, b.booking_id))},"
        f"p={len(bundle.for_parent(payments_rel, b.booking_id))})"
        for b in bundle.parents
    )
    print(f"split_load ({tr.rtts} RTTs, {tr.statement_count} stmts): {counts}")
    # => split_load (2 RTTs, 5 stmts): FN-NH-001(c=3,p=2), FN-NH-002(c=1,p=0)

    # 3. For API endpoints returning JSON directly, pool.json() serializes in PostgreSQL (1 RTT).
    async with pool.trace() as tr_json:
        payload = await pool.json(
            pg.select(Booking)
            .columns(Booking.reference_code)
            .order_by(Booking.reference_code.asc())
        )
    print(f"pool.json ({tr_json.rtts} RTT): {payload.decode()}")
    # => pool.json (1 RTT): [{"reference_code":"FN-NH-001"},{"reference_code":"FN-NH-002"}]
```
<!-- /dorm:code -->

---

## What PostgreSQL actually received

<!-- dorm:wire nested_hydration_and_graphs -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 98 statements in 16 round trips (captured live on PostgreSQL)</summary>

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

-- … 19 more statements in examples/__wire__/nested_hydration_and_graphs.sql
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Hydrated a 6-table `JOIN` + `LEFT JOIN` chain into nested `__slots__` dataclasses via `Select.into(ConciergeStayCard)` in **1 RTT**
> - [x] Handled missing `LEFT JOIN` rows cleanly as `RoomCard | None`
> - [x] Demonstrated the `3 × 2 = 6` multi-1:N Cartesian trap and eliminated it with 2-RTT `= ANY($1)` `pool.split_load()`
> - [x] Streamed a pre-serialized JSON array directly from PostgreSQL with `pool.json()` in **1 RTT**

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/docs/test_field_notes_hydration.py`](../../tests/integration/docs/test_field_notes_hydration.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 2 · TypeTable vs. ENUM Evolution](field_notes_type_tables_and_enums.md) | [4 · Legacy Assimilation →](field_notes_legacy_assimilation.md) |
<!-- /dorm:nav -->
