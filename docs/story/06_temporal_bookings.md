# Chapter 6 — No Double Bookings

<!-- dorm:hero -->
**Act II · Chapter 6** · 🕛 Week 2 · Friday 22:10 · ⏱ 10 min read · 🥜🥜🥜◌◌

`TemporalUnique` · `WITHOUT OVERLAPS` · `Range[date]` · `ExclusionViolationError`

▶ Run it yourself: [`examples/temporal_bookings.py`](../../examples/temporal_bookings.py)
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

1. **No room double bookings:** back-to-back stays that share a checkout/check-in day (`[Jul 10, Jul 13)` and `[Jul 13, Jul 16)`) are allowed, while any overlapping stay (`[Jul 12, Jul 14)`) is rejected inside a temporal unique constraint.
2. **No overlapping seasonal rates:** Summer and Autumn rates can touch on September 1, but a rogue August–September promo rate cannot overlap either.

> [!WARNING]
> **🦒 Gerald's plan**
>
> "Before every `INSERT`, run `SELECT count(*) FROM room_assignment WHERE room_id = $1 AND start_date < $3 AND end_date > $2`. If it's zero, insert!"
>
> Under concurrent check-ins, both transactions run that `SELECT` at the exact same millisecond, both see `0`, and both `INSERT` succeed. You've now put five tons of Savanna elephant and eight tons of woolly mammoth into one penthouse.

## 1. PostgreSQL `WITHOUT OVERLAPS` temporal unique constraints

> [!NOTE]
> **The `btree_gist` extension, handled for you:** a `WITHOUT OVERLAPS` key that combines a scalar column (`room_id`) with a range (`stay`) needs PostgreSQL's `btree_gist` extension. `create_all()` and planned migrations install it automatically (`CREATE EXTENSION IF NOT EXISTS`, which needs no superuser for this extension). Ordinary tables need no extensions at all.

![Half-open date ranges allowing back-to-back stays while WITHOUT OVERLAPS rejects overlapping dates](../assets/art/diagrams/overlaps.svg)

Look at `RoomAssignment` and `Rate` in [`examples/schema/__init__.py`](../../examples/schema/__init__.py):

<!-- dorm:schema RoomAssignment, Rate -->
```python title="examples/schema/ · RoomAssignment, Rate"
class RoomAssignment(DeskTable):
    room_assignment_id: Col[int] = pgd.pk()
    room_id: Col[int] = pgd.fk(Room, on_delete=pgd.enums.OnDelete.CASCADE)
    stay: Col[Range[date]]
    booking_id: Col[int] = pgd.fk(Booking, on_delete=pgd.enums.OnDelete.CASCADE)

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (pgd.TemporalUnique(cls.room_id, cls.stay),)


class Rate(DeskTable):
    rate_id: Col[int] = pgd.pk()
    dormitory_id: Col[int] = pgd.fk(Dormitory, on_delete=pgd.enums.OnDelete.CASCADE)
    room_category_type_id: Col[RoomCategory]
    valid_during: Col[Range[date]]
    nightly_price: Col[Money]

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (pgd.TemporalUnique(cls.dormitory_id, cls.room_category_type_id, cls.valid_during),)
```
<!-- /dorm:schema -->

`pgd.TemporalUnique(cls.room_id, cls.stay)` compiles to PostgreSQL's native `UNIQUE (room_id, stay WITHOUT OVERLAPS)`, backed automatically by a GiST index while keeping `room_assignment_id` as a standard surrogate `BIGINT` primary key. `Rate` uses the exact same `pgd.TemporalUnique(...)` constraint on `(dormitory_id, room_category_type_id, valid_during)`.

<!-- dorm:code temporal_bookings#guard_room_assignments -->
```python title="examples/temporal_bookings.py · guard_room_assignments" hl_lines="53 68 80 95 102"
async def guard_room_assignments(
    pool: pgd.Pool, dorm: Dormitory, penthouse: Room, guests: list[Guest]
) -> None:
    jumbo, pip, bram = guests
    # Half-open [check_in, check_out) date ranges let back-to-back guests share a turnover day.
    july_10_to_13 = pgd.Range(lower=date(2026, 7, 10), upper=date(2026, 7, 13))
    july_13_to_16 = pgd.Range(lower=date(2026, 7, 13), upper=date(2026, 7, 16))
    july_12_to_14 = pgd.Range(lower=date(2026, 7, 12), upper=date(2026, 7, 14))

    b1, b2, b3 = await pool.all(
        pgd.insert_many(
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

    # Adjacent stay starting on July 13 succeeds because [10, 13) and [13, 16) do not overlap.
    async with pool.pipeline() as pipe:
        pipe.add(
            pgd.insert(RoomAssignment).values(
                RoomAssignment(
                    room_id=penthouse.room_id, stay=july_10_to_13, booking_id=b1.booking_id
                )
            )
        )
        pipe.add(
            pgd.insert(RoomAssignment).values(
                RoomAssignment(
                    room_id=penthouse.room_id, stay=july_13_to_16, booking_id=b2.booking_id
                )
            )
        )
    print(f"room {penthouse.number} booked back-to-back: [Jul 10, Jul 13) and [Jul 13, Jul 16)")
    # => room 304 booked back-to-back: [Jul 10, Jul 13) and [Jul 13, Jul 16)

    # Bram tries to book [Jul 12, Jul 14) on the same room — rejected by WITHOUT OVERLAPS.
    try:
        await pool.execute(
            pgd.insert(RoomAssignment).values(
                RoomAssignment(
                    room_id=penthouse.room_id,
                    stay=july_12_to_14,
                    booking_id=b3.booking_id,
                )
            )
        )
    except pgd.ExclusionViolationError as err:
        print(f"blocked: sqlstate={err.sqlstate} constraint={err.constraint_name}")
        # => blocked: sqlstate=23P01 constraint=tu__room_assignment__room_id__stay__mdbeyd

    # The front desk moves Bram to [Jul 16, Jul 18): pgdorm re-stamps the opt-in `updated_at`
    # (`SET ..., updated_at = now()`) while the server-set `created_at` never changes.
    moved = await pool.one(
        pgd.update(Booking)
        .set(stay=pgd.Range(lower=date(2026, 7, 16), upper=date(2026, 7, 18)))
        .where(Booking.booking_id == b3.booking_id)
        .returning(Booking)
    )
    kept, restamped = moved.created_at == b3.created_at, moved.updated_at > b3.updated_at
    print(f"amended {moved.reference_code}: created_at kept={kept}, updated_at moved={restamped}")
    # => amended TMP-003: created_at kept=True, updated_at moved=True

    # Overlap search (`&&`) hits the GiST temporal unique index directly.
    conflicts_q = (
        pgd.select(RoomAssignment)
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

    tuq_name = RoomAssignment.__pg_resolved_temporal__[0].name
    assert tuq_name is not None
    plan = await pool.explain(conflicts_q, pgd.ExplainOptions(disable_seqscan=True))
    plan.assert_uses_index(tuq_name)
    print(f"overlap query used temporal unique index: {tuq_name in plan.summary()}")
    # => overlap query used temporal unique index: True
```
<!-- /dorm:code -->

**What just happened**

- `pgd.Range(lower=date(2026, 7, 10), upper=date(2026, 7, 13))` defaults to half-open `[lower, upper)` bounds, the exact mathematical match for hotel nights: Jumbo checks out on July 13 morning, Pip checks in on July 13 afternoon, and `[10, 13)` does **not** overlap `[13, 16)`.
- When Bram tries `[Jul 12, Jul 14)`, PostgreSQL rejects the `INSERT` with SQLSTATE `23P01`, which pgdorm surfaces as `pgd.ExclusionViolationError`. No Python lock, no race window.
- Searching for conflicting stays uses `RoomAssignment.stay.overlaps(...)` (`&&`), and `pool.explain(..., pgd.ExplainOptions(disable_seqscan=True))` proves the query hits the very same GiST index backing the temporal unique constraint.
- Moving Bram to `[Jul 16, Jul 18)` is an ordinary `pgd.update(Booking)`. `Booking` opts into both stamps: `created_at: Col[datetime] = pgd.created_at()` and `updated_at: Col[datetime] = pgd.updated_at()`. PostgreSQL fills both on `INSERT`. pgdorm then appends `updated_at = now()` to every `UPDATE`, upsert and `MERGE` it compiles, and refuses any attempt to write either stamp by hand. Only `Booking` carries `updated_at`, because front-desk amendments are what the dormitory audits. `Guest` keeps just `created_at`, and rooms carry no stamps at all. `now()` is the transaction start time, and writes from outside pgdorm don't re-stamp, so reach for change data capture when you need a full history ([reference](../reference/models-and-types.md#updated_at)).

## 2. Non-overlapping seasonal rates

The same temporal engine guards pricing tables so a room category can never have two active prices on the same night:

<!-- dorm:code temporal_bookings#guard_seasonal_rates -->
```python title="examples/temporal_bookings.py · guard_seasonal_rates" hl_lines="27 43"
async def guard_seasonal_rates(pool: pgd.Pool, dorm: Dormitory) -> None:
    # Publish adjacent Summer and Autumn rates without overlap under PG 18 TemporalUnique.
    summer = pgd.Range(lower=date(2026, 6, 1), upper=date(2026, 9, 1))
    autumn = pgd.Range(lower=date(2026, 9, 1), upper=date(2026, 12, 1))
    overlapping_august = pgd.Range(lower=date(2026, 8, 15), upper=date(2026, 9, 15))

    await pool.execute(
        pgd.insert_many(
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

    # Confirm PostgreSQL rejects an overlapping August-September rate with SQLSTATE 23P01.
    try:
        await pool.execute(
            pgd.insert(Rate).values(
                Rate(
                    dormitory_id=dorm.dormitory_id,
                    room_category_type_id=RoomCategory.PENTHOUSE,
                    valid_during=overlapping_august,
                    nightly_price=Decimal("299.00"),
                )
            )
        )
    except pgd.ExclusionViolationError as err:
        print(f"overlapping seasonal rate blocked: {err.sqlstate}")
        # => overlapping seasonal rate blocked: 23P01
```
<!-- /dorm:code -->

**What just happened**

- Summer (`[Jun 1, Sep 1)`) and Autumn (`[Sep 1, Dec 1)`) meet seamlessly at September 1 with zero gap and zero overlap.
- Inserting an overlapping August 15 – September 15 rate trips `pgd.TemporalUnique` and raises `pgd.ExclusionViolationError` (`23P01`).

> [!TIP]
> **🦛 Otis's basement: why PostgreSQL temporal keys are a big deal**
>
> Earlier PostgreSQL releases required `EXCLUDE USING gist (room_id WITH =, stay WITH &&)`, which couldn't act as a real `PRIMARY KEY` or `UNIQUE` constraint. Modern PostgreSQL implements SQL:2011 `PRIMARY KEY / UNIQUE (..., range WITHOUT OVERLAPS)` natively (requiring the built-in `btree_gist` extension shown above for the scalar `room_id` key column). The same GiST index enforces uniqueness **and** accelerates `&&` overlap queries in one structure.

## What PostgreSQL actually received

<!-- dorm:wire temporal_bookings -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 8 statements in 7 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 ──
INSERT INTO desk.booking (dormitory_id, primary_guest_id, booking_status_type_id, booking_channel_type_id, stay, reference_code)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5
FROM unnest($1, $2, $3, $4, $5, $6) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, ord)
ORDER BY u.ord
RETURNING booking_id, dormitory_id, primary_guest_id, booking_status_type_id, booking_channel_type_id, stay, reference_code, created_at, updated_at;
-- → 3 rows

-- ── round trip 2 · 2 statements pipelined ──
INSERT INTO desk.room_assignment (room_id, stay, booking_id)
VALUES ($1, $2, $3);
-- → 1 affected
INSERT INTO desk.room_assignment (room_id, stay, booking_id)
VALUES ($1, $2, $3);
-- → 1 affected

-- ── round trip 3 ──
INSERT INTO desk.room_assignment (room_id, stay, booking_id)
VALUES ($1, $2, $3);
-- ✗ PostgreSQL rejected this round trip: SQLSTATE 23P01

-- ── round trip 4 ──
UPDATE desk.booking
SET
  stay = $1,
  updated_at = now()
WHERE booking_id = $2
RETURNING booking_id, dormitory_id, primary_guest_id, booking_status_type_id, booking_channel_type_id, stay, reference_code, created_at, updated_at;
-- → 1 row

-- ── round trip 5 ──
SELECT booking.reference_code, room_assignment.stay
FROM desk.room_assignment
JOIN desk.booking USING (booking_id)
WHERE room_assignment.room_id = $1 AND room_assignment.stay && $2
ORDER BY booking.reference_code ASC;
-- → 2 rows

-- ── round trip 6 ──
INSERT INTO desk.rate (dormitory_id, room_category_type_id, valid_during, nightly_price)
SELECT u.c0, u.c1, u.c2, u.c3
FROM unnest($1, $2, $3, $4) WITH ORDINALITY AS u(c0, c1, c2, c3, ord)
ORDER BY u.ord;
-- → 2 affected

-- ── round trip 7 ──
INSERT INTO desk.rate (dormitory_id, room_category_type_id, valid_during, nightly_price)
VALUES ($1, $2, $3, $4);
-- ✗ PostgreSQL rejected this round trip: SQLSTATE 23P01
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Represented stays and rate windows with half-open `pgd.Range[date]` values
> - [x] Enforced non-overlapping room assignments inside `UNIQUE (… WITHOUT OVERLAPS)`
> - [x] Caught overlap conflicts cleanly as `pgd.ExclusionViolationError` (`23P01`)
> - [x] Verified that `.overlaps(...)` queries hit the temporal unique constraint's GiST index
> - [x] Protected seasonal pricing with `pgd.TemporalUnique`

> [!TIP]
> **🧪 Try it yourself**
>
> Change `july_13_to_16` in `guard_room_assignments` to `pgd.Range(lower=date(2026, 7, 13), upper=date(2026, 7, 16), lower_inc=True)` and `july_10_to_13` to `upper_inc=True` (closed `[Jul 10, Jul 13]`). Run the script — why does Pip's back-to-back check-in now get rejected?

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
