# Chapter 6 — No Double Bookings

<!-- dorm:hero -->
**Act II · Chapter 6** · 🕛 Week 2 · Friday 22:10 · ⏱ 10 min read · 🥜🥜🥜◌◌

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

Look at `RoomAssignment` and `Rate` in [`examples/schema.py`](../../examples/schema.py):

<!-- dorm:schema RoomAssignment, Rate -->
```python title="examples/schema.py · RoomAssignment, Rate"
class RoomAssignment(pg.Table):
    room_id: Col[int] = pg.fk(Room, on_delete=pg.enums.OnDelete.CASCADE)
    stay: Col[Range[date]]
    booking_id: Col[int] = pg.fk(Booking, on_delete=pg.enums.OnDelete.CASCADE)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.TemporalPrimaryKey(cls.room_id, cls.stay),)


class Rate(pg.Table):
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
<summary>🔭 What PostgreSQL received: 13 statements in 12 round trips (captured live on PostgreSQL)</summary>

```sql
-- ⚙ schema setup (create_all): 57 statements omitted · full transcript in examples/__wire__/temporal_bookings.sql

-- ── round trip 1 · 2 statements pipelined ──
BEGIN;
INSERT INTO dormitory (
  region_id,
  code,
  name,
  city,
  country,
  timezone,
  check_in,
  check_out,
  city_tax,
  opened_on
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
RETURNING
  dormitory_id,
  region_id,
  code,
  name,
  city,
  country,
  timezone,
  check_in,
  check_out,
  city_tax,
  opened_on;
-- → 1 row

-- ── round trip 2 ──
INSERT INTO room (
  dormitory_id,
  number,
  floor,
  room_category_type_id,
  max_weight_kg,
  max_guests,
  amenities,
  out_of_service
)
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
RETURNING
  room_id,
  dormitory_id,
  number,
  floor,
  room_category_type_id,
  max_weight_kg,
  max_guests,
  amenities,
  out_of_service;
-- → 12 rows

-- ── round trip 3 ──
INSERT INTO guest (
  email,
  first_name,
  last_name,
  species_type_id,
  phone,
  country,
  birth_date,
  loyalty_tier_type_id,
  peanut_points,
  preferences,
  marketing_opt_in
)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5, u.c6, u.c7, u.c8, u.c9, u.c10
FROM unnest($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, c6, c7, c8, c9, c10, ord)
ORDER BY u.ord
RETURNING
  guest_id,
  public_id,
  email,
  first_name,
  last_name,
  full_name,
  species_type_id,
  phone,
  country,
  birth_date,
  loyalty_tier_type_id,
  peanut_points,
  preferences,
  marketing_opt_in,
  created_at;
-- → 3 rows

-- ── round trip 4 ──
COMMIT;

-- ── round trip 5 ──
INSERT INTO booking (
  dormitory_id,
  primary_guest_id,
  booking_status_type_id,
  booking_channel_type_id,
  stay,
  reference_code
)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5
FROM unnest($1, $2, $3, $4, $5, $6) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, ord)
ORDER BY u.ord
RETURNING
  booking_id,
  dormitory_id,
  primary_guest_id,
  booking_status_type_id,
  booking_channel_type_id,
  stay,
  reference_code,
  created_at,
  updated_at;
-- → 3 rows

-- ── round trip 6 ──
INSERT INTO room_assignment (room_id, stay, booking_id)
VALUES ($1, $2, $3);
-- → 1 affected

-- ── round trip 7 ──
INSERT INTO room_assignment (room_id, stay, booking_id)
VALUES ($1, $2, $3);
-- → 1 affected

-- ── round trip 8 ──
INSERT INTO room_assignment (room_id, stay, booking_id)
VALUES ($1, $2, $3);
-- ✗ PostgreSQL rejected this round trip: SQLSTATE 23P01

-- ── round trip 9 ──
UPDATE booking
SET
  stay = $1,
  updated_at = now()
WHERE booking_id = $2
RETURNING
  booking_id,
  dormitory_id,
  primary_guest_id,
  booking_status_type_id,
  booking_channel_type_id,
  stay,
  reference_code,
  created_at,
  updated_at;
-- → 1 row

-- ── round trip 10 ──
SELECT booking.reference_code, room_assignment.stay
FROM room_assignment
JOIN booking USING (booking_id)
WHERE room_assignment.room_id = $1 AND room_assignment.stay && $2
ORDER BY booking.reference_code ASC;
-- → 2 rows

-- ── round trip 11 ──
INSERT INTO rate (
  dormitory_id,
  room_category_type_id,
  valid_during,
  nightly_price
)
SELECT u.c0, u.c1, u.c2, u.c3
FROM unnest($1, $2, $3, $4) WITH ORDINALITY AS u(c0, c1, c2, c3, ord)
ORDER BY u.ord;
-- → 2 affected

-- ── round trip 12 ──
INSERT INTO rate (
  dormitory_id,
  room_category_type_id,
  valid_during,
  nightly_price
)
VALUES ($1, $2, $3, $4);
-- ✗ PostgreSQL rejected this round trip: SQLSTATE 23P01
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
