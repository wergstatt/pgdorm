# Chapter 5 — Group Bookings & Folios

<!-- dorm:hero -->
**Act II · Chapter 5** · 🕛 Week 2 · Monday 21:00 · ⏱ 10 min read · 🥜🥜🥜◌◌

`JOIN … USING` · `JoinLintError` · `link tables` · `Select.include()`

▶ Run it yourself: [`examples/joins_and_folios.py`](../../examples/joins_and_folios.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=desk -->
> *Week 2, Monday 21:00. Jumbo is back at the desk, and this time he brought his niece Nala. Behind them, Bram is negotiating a mud-spa package for Pip.*
>
> **🐘 Jumbo (happy):** Two suites, four elephants, one shared bill per group, please!
>
> **🦒 Gerald (smug):** Easy! Fetch all bookings, then loop over each booking to fetch its guests and its charges. Or join all three tables at once and deduplicate in Python!
>
> **🦛 Otis (worried):** Both of those hurt. One is N+1 round trips; the other multiplies rows until your folio looks twice as expensive as it is.

## The mission

A single guest checking into a single room was Act I. Now Maya has to model real group stays without falling into either classic ORM trap:

1. link multiple guests to one booking via a clean junction table (`BookingGuest`),
2. record line-item charges whose totals PostgreSQL computes automatically,
3. join tables cleanly without ambiguous columns or silent bugs,
4. load bookings together with all their charges **and** co-travellers in **1 round trip**, with zero Cartesian row multiplication.

> [!WARNING]
> **🦒 Gerald's plan**
>
> Option A: fetch 50 bookings, then run `SELECT * FROM charge WHERE booking_id = $1` and `SELECT * FROM booking_guest WHERE booking_id = $1` inside a `for` loop — **101 round trips**.
>
> Option B: `SELECT * FROM booking JOIN charge ... JOIN booking_guest ...` — a booking with 4 charges and 5 co-travellers comes back as **20 duplicate rows** (a Cartesian product), and summing `charge.amount` over those rows bills the guest 5× too much.

## 1. Bookings, co-travellers and stored charges

Notice `BookingGuest` in [`examples/schema/__init__.py`](../../examples/schema/__init__.py): even a link table keeps its own `<table_name>_id` primary key (`booking_guest_id`) plus `pgd.Unique(booking_id, guest_id)`. And `Charge.amount` is a `stored` generated column (`quantity * unit_price`), so a line item's subtotal can never drift out of sync with its quantity or unit price.

<!-- dorm:code joins_and_folios#create_group_bookings -->
```python title="examples/joins_and_folios.py · create_group_bookings"
async def create_group_bookings(
    pool: pgd.Pool, dorm: Dormitory, guests: list[Guest]
) -> list[Booking]:
    jumbo, pip, bram = guests
    calf = await pool.one(
        pgd.insert(Guest)
        .values(
            Guest(
                email="nala@savanna.org",
                first_name="Nala",
                last_name="Kalahari",
                species_type_id=Species.SAVANNA,
                country="BW",
            )
        )
        .returning(Guest)
    )

    bookings = await pool.all(
        pgd.insert_many(
            Booking,
            [
                Booking(
                    dormitory_id=dorm.dormitory_id,
                    primary_guest_id=jumbo.guest_id,
                    stay=pgd.types.Range(lower=date(2026, 7, 10), upper=date(2026, 7, 13)),
                    reference_code="HERD-101",
                ),
                Booking(
                    dormitory_id=dorm.dormitory_id,
                    primary_guest_id=bram.guest_id,
                    stay=pgd.types.Range(lower=date(2026, 7, 11), upper=date(2026, 7, 14)),
                    reference_code="HERD-102",
                ),
            ],
        ).returning(Booking)
    )
    b_jumbo, b_bram = bookings

    # Link table (`booking_guest`) tracks co-travellers with its own PK + UNIQUE(booking, guest).
    await pool.execute(
        pgd.insert_many(
            BookingGuest,
            [
                BookingGuest(booking_id=b_jumbo.booking_id, guest_id=jumbo.guest_id),
                BookingGuest(booking_id=b_jumbo.booking_id, guest_id=calf.guest_id),
                BookingGuest(booking_id=b_bram.booking_id, guest_id=bram.guest_id),
                BookingGuest(booking_id=b_bram.booking_id, guest_id=pip.guest_id),
            ],
        )
    )

    # Stored generated column `Charge.amount = quantity * unit_price` is computed by PostgreSQL.
    await pool.execute(
        pgd.insert_many(
            Charge,
            [
                Charge(
                    booking_id=b_jumbo.booking_id,
                    charge_kind_type_id=ChargeKind.NIGHTLY_RATE,
                    description="Private suite (3 nights)",
                    quantity=3,
                    unit_price=Decimal("120.00"),
                ),
                Charge(
                    booking_id=b_jumbo.booking_id,
                    charge_kind_type_id=ChargeKind.PEANUT_BAR,
                    description="Roasted peanut bucket",
                    quantity=4,
                    unit_price=Decimal("7.50"),
                ),
                Charge(
                    booking_id=b_bram.booking_id,
                    charge_kind_type_id=ChargeKind.MUD_SPA,
                    description="Glacier mud soak",
                    quantity=1,
                    unit_price=Decimal("85.00"),
                ),
            ],
        )
    )
    return bookings
```
<!-- /dorm:code -->

**What just happened**

- `Booking` carries `primary_guest_id` (a role-named foreign key to `Guest.guest_id`) alongside `stay`, a PostgreSQL date range (`pgd.types.Range`).
- `BookingGuest` links each booking to every elephant in the party — Jumbo and Nala on `HERD-101`, Bram and Pip on `HERD-102`.
- `Charge` rows never pass `amount`: PostgreSQL calculates `quantity * unit_price` on insert (`3 × 120.00 = 360.00`, `4 × 7.50 = 30.00`, `1 × 85.00 = 85.00`).

## 2. Joins that write themselves, and `Select.include()`

![Cartesian join multiplication versus 1-RTT decorrelated Select.include()](../assets/art/diagrams/split-load.svg)

Because every table uses `<table_name>_id`, `BookingGuest.booking_id` and `Booking.booking_id` share the exact same name. pgdorm sees that symmetry and emits `JOIN … USING (booking_id)` automatically — and refuses to guess when a join is ambiguous or violates `require_using=True`:

<!-- dorm:code joins_and_folios#demonstrate_joins_and_include -->
```python title="examples/joins_and_folios.py · demonstrate_joins_and_include" hl_lines="21 24 25 26 27 35 38 50 59 60 69"
async def demonstrate_joins_and_include(pool: pgd.Pool) -> None:
    # Symmetric FKs auto-emit `JOIN ... USING`; `via=` disambiguates multiple FKs to Guest.
    using_q = (
        pgd.select(BookingGuest)
        .join(Booking, require_using=True)
        .join(Guest, via=BookingGuest.guest_id, require_using=True)
        .columns(Booking.reference_code, Guest.full_name)
        .order_by(Booking.reference_code.asc(), Guest.first_name.asc())
    )
    primary_q = (
        pgd.select(Booking)
        .join(Guest)
        .columns(Booking.reference_code, Guest.full_name)
        .order_by(Booking.reference_code.asc())
    )
    async with pool.pipeline() as pipe:
        h_roster = pipe.add(using_q)
        h_primary = pipe.add(primary_q)

    print(f"symmetric join uses USING: {'USING' in pool.compile(using_q).sql}")
    # => symmetric join uses USING: True
    for ref, full_name in h_roster.all():
        print(f"  {ref} -> {full_name}")
        # =>   HERD-101 -> Jumbo Kalahari
        # =>   HERD-101 -> Nala Kalahari
        # =>   HERD-102 -> Bram Pleistocene
        # =>   HERD-102 -> Pip Kinabatangan

    # Role-named FK (`primary_guest_id` != `guest_id`) falls back to `ON`; `require_using=True`
    # fails loudly via JoinLintError so asymmetric joins are always deliberate.
    try:
        pgd.compile(pgd.select(Booking).join(Guest, require_using=True))
    except pgd.errors.JoinLintError:
        print("role-named FK rejected by require_using=True (JoinLintError)")
        # => role-named FK rejected by require_using=True (JoinLintError)

    print("primary guests:", h_primary.all())
    # => primary guests: [('HERD-101', 'Jumbo Kalahari'), ('HERD-102', 'Bram Pleistocene')]

    # Load bookings + charges + co-travellers in 1 RTT via Select.include(), zero Cartesian bloat.
    async with pool.trace() as tr:
        folios = await pool.all(
            pgd.select(Booking)
            .include(pgd.include(Charge, alias="charges", order_by=(Charge.charge_id.asc(),)))
            .include(pgd.include(BookingGuest, alias="members"))
            .order_by(Booking.reference_code.asc())
            .into(BookingFolio)
        )
    print(f"include fetched {len(folios)} bookings in {tr.rtts} RTT")
    # => include fetched 2 bookings in 1 RTT

    # Join Charge -> ChargeKindType to inspect human-readable lookup codes alongside totals.
    for folio in folios:
        total = sum((c.amount for c in folio.charges), Decimal("0.00"))
        print(
            f"  {folio.reference_code}: {len(folio.members)} guest(s), "
            f"{len(folio.charges)} charge(s), folio EUR {total}"
        )
        # =>   HERD-101: 2 guest(s), 2 charge(s), folio EUR 390.00
        # =>   HERD-102: 2 guest(s), 1 charge(s), folio EUR 85.00

    charge_codes = await pool.all(
        pgd.select(Charge)
        .join(ChargeKindType)
        .columns(ChargeKindType.code, Charge.amount)
        .order_by(Charge.charge_id.asc())
    )
    print("charges:", [(code, str(amt)) for code, amt in charge_codes])
    # => charges: [('nightly_rate', '360.00'), ('peanut_bar', '30.00'), ('mud_spa', '85.00')]
```
<!-- /dorm:code -->

**What just happened**

- `.join(Booking, require_using=True)` emits `JOIN booking USING (booking_id)` with zero manual `ON` condition.
- Joining `Guest` after `Booking` and `BookingGuest` has two paths (`Booking.primary_guest_id` and `BookingGuest.guest_id`), so `via=BookingGuest.guest_id` picks the exact foreign key unambiguously.
- `Booking.primary_guest_id` does **not** share a column name with `Guest.guest_id`, so `.join(Guest, require_using=True)` fails immediately with `pgd.errors.JoinLintError`. Without `require_using=True`, pgdorm falls back cleanly to `ON "booking"."primary_guest_id" = "guest"."guest_id"`.
- `Select.include(...)` + `.into(BookingFolio)` decorrelates each 1:N child collection (`Charge` and `BookingGuest`) through a materialized base CTE and single-probe `= ANY (ARRAY (...))` `LEFT JOIN` with native binary columnar `array_agg(...)` — fetching bookings, charges, and co-travellers in **1 round trip** with zero Cartesian explosion and zero JSONB serialization overhead.

> [!TIP]
> **💡 Why `FkOptions(auto_index=True)` matters for joins**
>
> Every foreign key in `examples/schema/__init__.py` automatically gets a B-tree index unless it's already covered by the leftmost prefix of a primary key or `UNIQUE` constraint. If you ever join over an unindexed foreign key, pgdorm raises `JoinLintError` at compile time unless you explicitly opt in with `.allow_seq_scan(reason="...")`.

> [!TIP]
> **🦛 Otis's basement: how `Select.include()` fits N relations into 1 round trip**
>
> `Select.include(...)` materializes the parent query once (`WITH _pgd_inc_base AS MATERIALIZED (...)`) and `LEFT JOIN`s each child relation as a decorrelated grouped subquery (`WHERE fk = ANY (ARRAY (SELECT _k0 FROM _pgd_inc_base)) GROUP BY fk`) using native PostgreSQL binary columnar `array_agg(...)` (wrapping array columns in `ROW(...)` so ragged, empty, and `NULL` arrays keep exact binary types, and using `CROSS JOIN LATERAL` for bounded `limit=` or custom `on=` includes). PostgreSQL probes each child index **once** for the entire parent set instead of once per parent row, sibling includes never multiply rows, `pgdorm` hydrates every child list directly from binary wire arrays into typed `__slots__` objects or Pydantic models in **1 RTT**, and `pg_stat_statements` stays O(1).

## What PostgreSQL actually received

<!-- dorm:wire joins_and_folios -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 4 statements in 3 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 2 statements pipelined ──
SELECT booking.reference_code, guest.full_name
FROM desk.booking_guest
JOIN desk.booking USING (booking_id)
JOIN desk.guest USING (guest_id)
ORDER BY booking.reference_code ASC, guest.first_name ASC;
-- → 4 rows
SELECT booking.reference_code, guest.full_name
FROM desk.booking
JOIN desk.guest ON booking.primary_guest_id = guest.guest_id
ORDER BY booking.reference_code ASC;
-- → 2 rows

-- ── round trip 2 ──
WITH _pgd_inc_base AS MATERIALIZED (
  SELECT booking_id AS _c0, reference_code AS _c1
  FROM desk.booking
)
SELECT _pgd_inc_base._c0, _pgd_inc_base._c1, _inc_charges._a0, _inc_charges._a1, _inc_members._a0
FROM _pgd_inc_base
LEFT JOIN (
  SELECT charge.booking_id AS _k0, array_agg(charge.charge_id ORDER BY charge.charge_id ASC) AS _a0, array_agg(charge.amount ORDER BY charge.charge_id ASC) AS _a1
  FROM desk.charge AS charge
  WHERE charge.booking_id = ANY (ARRAY (
    SELECT _pgd_inc_base._c0
    FROM _pgd_inc_base
  ))
  GROUP BY charge.booking_id
) AS _inc_charges ON _inc_charges._k0 = _pgd_inc_base._c0
LEFT JOIN (
  SELECT booking_guest.booking_id AS _k0, array_agg(booking_guest.guest_id) AS _a0
  FROM desk.booking_guest AS booking_guest
  WHERE booking_guest.booking_id = ANY (ARRAY (
    SELECT _pgd_inc_base._c0
    FROM _pgd_inc_base
  ))
  GROUP BY booking_guest.booking_id
) AS _inc_members ON _inc_members._k0 = _pgd_inc_base._c0
ORDER BY _pgd_inc_base._c1 ASC;
-- → 2 rows

-- ── round trip 3 ──
SELECT charge_kind_type.code, charge.amount
FROM desk.charge
JOIN core.charge_kind_type USING (charge_kind_type_id)
ORDER BY charge.charge_id ASC;
-- → 3 rows
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Modeled many-to-many co-travellers with a strict-PK link table (`BookingGuest`)
> - [x] Let PostgreSQL compute `Charge.amount` as a stored generated column
> - [x] Used automatic `JOIN … USING`, `via=` disambiguation, and `JoinLintError` guardrails
> - [x] Loaded bookings, charges and members together in 1 round trip with `Select.include()`

> [!TIP]
> **🧪 Try it yourself**
>
> In `demonstrate_joins_and_include`, remove `via=BookingGuest.guest_id` from `using_q` and run the script. Notice how `pgdorm` stops you with `JoinLintError` before a single byte touches PostgreSQL.

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/relations/links/test_links.py`](../../tests/integration/relations/links/test_links.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

> [!NOTE]
> **📝 Sticky note from Management**
>
> *"EMERGENCY. Room 304 (the penthouse) is booked by Jumbo AND Bram for Saturday night. Neither of them will fit on the sofa. Make double bookings IMPOSSIBLE."*

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Act II · Relational Modeling, Concurrency & Queues](act2/index.md) | [Chapter 6 · No Double Bookings →](06_temporal_bookings.md) |
<!-- /dorm:nav -->
