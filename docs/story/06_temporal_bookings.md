# Chapter 6 — No Double Bookings

<!-- dorm:hero -->
**Path 3 · Chapter 6** · 🕛 Week 2 · Friday 22:10 · ⏱ 10 min read · 🥜🥜🥜◌◌

`TemporalPrimaryKey` · `WITHOUT OVERLAPS` · `Range[date]` · `ExclusionViolationError`

▶ Run it yourself: [`examples/185_temporal_bookings.py`](../../examples/185_temporal_bookings.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=desk -->
> *Week 2, Friday 22:10. Two elephants stand outside Room 304 holding identical brass keys.*
>
> **🐘 Jumbo (worried):** I booked the penthouse from July 10 to July 13.
>
> **🦣 Bram (happy):** And I booked July 12 to July 14! That's only one night of overlap — I'll take the top bunk!
>
> **👩‍💻 Maya (worried):** There IS no top bunk! How did both bookings pass our availability check?

## The mission

Checking "is this room free?" in Python before inserting a booking is a classic race condition: two receptionists both check at 22:10, both see an empty room, and both insert. Maya needs PostgreSQL itself to enforce two temporal invariants:

1. **No room double bookings:** back-to-back stays that share a checkout/check-in day (`[Jul 10, Jul 13)` and `[Jul 13, Jul 16)`) are allowed, while any overlapping stay (`[Jul 12, Jul 14)`) is rejected inside the primary key.
2. **No overlapping seasonal rates:** Summer and Autumn rates can touch on September 1, but a rogue August–September promo rate cannot overlap either.

> [!WARNING]
> **🐼 The Panda's plan**
>
> "Before every `INSERT`, run `SELECT count(*) FROM room_assignment WHERE room_id = $1 AND start_date < $3 AND end_date > $2`. If it's zero, insert!"
>
> Under concurrent check-ins, both transactions run that `SELECT` at the exact same millisecond, both see `0`, and both `INSERT` succeed. You've now put five tons of Savanna elephant and eight tons of woolly mammoth into one penthouse.

## 1. PostgreSQL `WITHOUT OVERLAPS` primary keys

> [!NOTE]
> **The `btree_gist` extension, handled for you:** a `WITHOUT OVERLAPS` key that combines a scalar column (`room_id`) with a range (`stay`) needs PostgreSQL's `btree_gist` extension. `create_all()` and planned migrations install it automatically (`CREATE EXTENSION IF NOT EXISTS`, which needs no superuser for this extension). Ordinary tables need no extensions at all.

![Half-open date ranges allowing back-to-back stays while WITHOUT OVERLAPS rejects overlapping dates](../assets/art/diagrams/overlaps.svg)

Look at `RoomAssignment` and `Rate` in [`examples/schema/__init__.py`](../../examples/schema/__init__.py):

<!-- dorm:schema RoomAssignment, Rate -->
```python title="examples/schema/ · RoomAssignment, Rate"
class RoomAssignment(FrontDeskTable):
    room_id: Col[int] = pg.fk(Room, on_delete=pg.enums.OnDelete.CASCADE)
    stay: Col[Range[date]]
    booking_id: Col[int] = pg.fk(Booking, on_delete=pg.enums.OnDelete.CASCADE)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.TemporalPrimaryKey(cls.room_id, cls.stay),)


class Rate(FrontDeskTable):
    rate_id: Col[int] = pg.pk(default=pg.identity())
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    room_category_type_id: Col[RoomCategory]
    valid_during: Col[Range[date]]
    nightly_price: Col[Money]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.TemporalUnique(cls.dormitory_id, cls.room_category_type_id, cls.valid_during),)
```
<!-- /dorm:schema -->

`pg.TemporalPrimaryKey(room_id, stay)` compiles to PostgreSQL's native `PRIMARY KEY ("room_id", "stay" WITHOUT OVERLAPS)`, backed automatically by a GiST index. `pg.TemporalUnique(...)` does the same for `UNIQUE (... WITHOUT OVERLAPS)` on `Rate`.

<!-- dorm:code temporal_bookings#guard_room_assignments -->
```python title="examples/185_temporal_bookings.py · guard_room_assignments" hl_lines="48 63 75 90 97"
async def guard_room_assignments(
    pool: pg.Pool, dorm: Dormitory, penthouse: Room, guests: list[Guest]
) -> None:
    jumbo, pip, bram = guests
    # Half-open [check_in, check_out) date ranges let back-to-back guests share a turnover day.
    july_10_to_13 = pg.Range(lower=date(2026, 7, 10), upper=date(2026, 7, 13))
    july_13_to_16 = pg.Range(lower=date(2026, 7, 13), upper=date(2026, 7, 16))
    july_12_to_14 = pg.Range(lower=date(2026, 7, 12), upper=date(2026, 7, 14))

    b1, b2, b3 = await pool.all(
        pg.insert_many(
            Booking,
            [
                Booking(
                    dormitory_id=dorm.dormitory_id,
                    primary_guest_id=jumbo.guest_id,
                    stay=july_10_to_13,
                    reference_code="TMP-001",
                ),
                Booking(
                    dormitory_id=dorm.dormitory_id,
                    primary_guest_id=pip.guest_id,
                    stay=july_13_to_16,
                    reference_code="TMP-002",
                ),
                Booking(
                    dormitory_id=dorm.dormitory_id,
                    primary_guest_id=bram.guest_id,
                    stay=july_12_to_14,
                    reference_code="TMP-003",
                ),
            ],
        ).returning(Booking)
    )

    await pool.execute(
        pg.insert(RoomAssignment).values(
            RoomAssignment(room_id=penthouse.room_id, stay=july_10_to_13, booking_id=b1.booking_id)
        )
    )
    # Adjacent stay starting on July 13 succeeds because [10, 13) and [13, 16) do not overlap.
    await pool.execute(
        pg.insert(RoomAssignment).values(
            RoomAssignment(room_id=penthouse.room_id, stay=july_13_to_16, booking_id=b2.booking_id)
        )
    )
    print(f"room {penthouse.number} booked back-to-back: [Jul 10, Jul 13) and [Jul 13, Jul 16)")
    # => room 304 booked back-to-back: [Jul 10, Jul 13) and [Jul 13, Jul 16)

    # Bram tries to book [Jul 12, Jul 14) on the same room — rejected by WITHOUT OVERLAPS.
    try:
        await pool.execute(
            pg.insert(RoomAssignment).values(
                RoomAssignment(
                    room_id=penthouse.room_id,
                    stay=july_12_to_14,
                    booking_id=b3.booking_id,
                )
            )
        )
    except pg.ExclusionViolationError as err:
        print(f"double booking blocked: sqlstate={err.sqlstate} constraint={err.constraint}")
        # => double booking blocked: sqlstate=23P01 constraint=tp_wzmntgpa

    # The front desk moves Bram to [Jul 16, Jul 18): pgdorm re-stamps the opt-in `updated_at`
    # (`SET ..., updated_at = now()`) while the server-set `created_at` never changes.
    moved = await pool.one(
        pg.update(Booking)
        .set(stay=pg.Range(lower=date(2026, 7, 16), upper=date(2026, 7, 18)))
        .where(Booking.booking_id == b3.booking_id)
        .returning(Booking)
    )
    kept, restamped = moved.created_at == b3.created_at, moved.updated_at > b3.updated_at
    print(f"amended {moved.reference_code}: created_at kept={kept}, updated_at moved={restamped}")
    # => amended TMP-003: created_at kept=True, updated_at moved=True

    # Overlap search (`&&`) hits the GiST temporal PK index directly.
    conflicts_q = (
        pg.select(RoomAssignment)
        .join(Booking, require_using=True)
        .columns(Booking.reference_code, RoomAssignment.stay)
        .where(
            (RoomAssignment.room_id == penthouse.room_id)
            & RoomAssignment.stay.overlaps(july_12_to_14)
        )
        .order_by(Booking.reference_code.asc())
    )
    conflicts = await pool.all(conflicts_q)
    print("conflicting bookings:", [ref for ref, _ in conflicts])
    # => conflicting bookings: ['TMP-001', 'TMP-002']

    tpk_name = RoomAssignment.__pg_resolved_temporal__[0].name
    assert tpk_name is not None
    plan = await pool.explain(conflicts_q, disable_seqscan=True)
    plan.assert_uses_index(tpk_name)
    print(f"overlap query used temporal PK index: {tpk_name in plan.summary()}")
    # => overlap query used temporal PK index: True
```
<!-- /dorm:code -->

**What just happened**

- `pg.Range(lower=date(2026, 7, 10), upper=date(2026, 7, 13))` defaults to half-open `[lower, upper)` bounds, the exact mathematical match for hotel nights: Jumbo checks out on July 13 morning, Pip checks in on July 13 afternoon, and `[10, 13)` does **not** overlap `[13, 16)`.
- When Bram tries `[Jul 12, Jul 14)`, PostgreSQL rejects the `INSERT` with SQLSTATE `23P01` on `room_assignment_pkey`, which pgdorm surfaces as `pg.ExclusionViolationError`. No Python lock, no race window.
- Searching for conflicting stays uses `RoomAssignment.stay.overlaps(...)` (`&&`), and `pool.explain(..., disable_seqscan=True)` proves the query hits the very same GiST index backing the temporal primary key.
- Moving Bram to `[Jul 16, Jul 18)` is an ordinary `pg.update(Booking)`. `Booking` opts into both stamps: `created_at: Col[datetime] = pg.created_at()` and `updated_at: Col[datetime] = pg.updated_at()`. PostgreSQL fills both on `INSERT`. pgdorm then appends `updated_at = now()` to every `UPDATE`, upsert and `MERGE` it compiles, and refuses any attempt to write either stamp by hand. Only `Booking` carries `updated_at`, because front-desk amendments are what the dormitory audits. `Guest` keeps just `created_at`, and rooms carry no stamps at all. `now()` is the transaction start time, and writes from outside pgdorm don't re-stamp, so reach for change data capture when you need a full history ([reference](../reference/models-and-types.md#updated_at)).

## 2. Non-overlapping seasonal rates

The same temporal engine guards pricing tables so a room category can never have two active prices on the same night:

<!-- dorm:code temporal_bookings#guard_seasonal_rates -->
```python title="examples/185_temporal_bookings.py · guard_seasonal_rates" hl_lines="26 41"
async def guard_seasonal_rates(pool: pg.Pool, dorm: Dormitory) -> None:
    summer = pg.Range(lower=date(2026, 6, 1), upper=date(2026, 9, 1))
    autumn = pg.Range(lower=date(2026, 9, 1), upper=date(2026, 12, 1))
    overlapping_august = pg.Range(lower=date(2026, 8, 15), upper=date(2026, 9, 15))

    await pool.execute(
        pg.insert_many(
            Rate,
            [
                Rate(
                    dormitory_id=dorm.dormitory_id,
                    room_category_type_id=RoomCategory.PENTHOUSE,
                    valid_during=summer,
                    nightly_price=Decimal("240.00"),
                ),
                Rate(
                    dormitory_id=dorm.dormitory_id,
                    room_category_type_id=RoomCategory.PENTHOUSE,
                    valid_during=autumn,
                    nightly_price=Decimal("180.00"),
                ),
            ],
        )
    )
    print("published non-overlapping Summer (240.00) and Autumn (180.00) rates")
    # => published non-overlapping Summer (240.00) and Autumn (180.00) rates

    try:
        await pool.execute(
            pg.insert(Rate).values(
                Rate(
                    dormitory_id=dorm.dormitory_id,
                    room_category_type_id=RoomCategory.PENTHOUSE,
                    valid_during=overlapping_august,
                    nightly_price=Decimal("299.00"),
                )
            )
        )
    except pg.ExclusionViolationError as err:
        print(f"overlapping seasonal rate blocked: {err.sqlstate}")
        # => overlapping seasonal rate blocked: 23P01
```
<!-- /dorm:code -->

**What just happened**

- Summer (`[Jun 1, Sep 1)`) and Autumn (`[Sep 1, Dec 1)`) meet seamlessly at September 1 with zero gap and zero overlap.
- Inserting an overlapping August 15 – September 15 rate trips `pg.TemporalUnique` and raises `pg.ExclusionViolationError` (`23P01`).

> [!TIP]
> **🦀 Ferris' basement: why PostgreSQL temporal keys are a big deal**
>
> In older PostgreSQL releases, preventing overlapping ranges meant writing `EXCLUDE USING gist (room_id WITH =, stay WITH &&)` — and you still couldn't make it a real `PRIMARY KEY` or `UNIQUE` constraint. PostgreSQL implements SQL:2011 `PRIMARY KEY (..., range WITHOUT OVERLAPS)` natively (requiring the built-in `btree_gist` extension shown above for the scalar `room_id` key column). Better still, the GiST index enforces uniqueness **and** accelerates `&&` overlap queries in one structure.

## What PostgreSQL actually received

<!-- dorm:wire temporal_bookings -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 92 statements in 13 round trips (captured live on PostgreSQL)</summary>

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

-- … 13 more statements in examples/__wire__/temporal_bookings.sql
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Represented stays and rate windows with half-open `pg.Range[date]` values
> - [x] Enforced non-overlapping room assignments inside `PRIMARY KEY (… WITHOUT OVERLAPS)`
> - [x] Caught overlap conflicts cleanly as `pg.ExclusionViolationError` (`23P01`)
> - [x] Verified that `.overlaps(...)` queries hit the temporal primary key's GiST index
> - [x] Protected seasonal pricing with `pg.TemporalUnique`

> [!TIP]
> **🧪 Try it yourself**
>
> Change `july_13_to_16` in `guard_room_assignments` to `pg.Range(lower=date(2026, 7, 13), upper=date(2026, 7, 16), lower_inc=True)` and `july_10_to_13` to `upper_inc=True` (closed `[Jul 10, Jul 13]`). Run the script — why does Pip's back-to-back check-in now get rejected?

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/features/pg18/test_pg18.py`](../../tests/integration/features/pg18/test_pg18.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

> [!NOTE]
> **📝 Sticky note from Management**
>
> *"Guests are paying by card, bank transfer AND peanut vouchers. Also, Bram broke a bunk ladder and Room 101 needs bamboo pillows. Track payments AND chores — NO magic string types!"*

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 5 · Group Bookings & Folios](05_joins_and_folios.md) | [Chapter 7 · Payments & Chores →](07_inheritance_payments_tasks.md) |
<!-- /dorm:nav -->
