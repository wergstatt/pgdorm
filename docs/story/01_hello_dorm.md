# Chapter 1 — First Check-In

<!-- dorm:hero -->
**Act I · Chapter 1** · 🕛 Night 1 · 00:05 · ⏱ 7 min read · 🥜◌◌◌◌

`create_all()` · `insert().returning()` · `one_or_none()` · `update().set()` · `delete()`

▶ Run it yourself: [`examples/hello_dorm.py`](../../examples/hello_dorm.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=lobby -->
> *00:05. The lobby door creaks open. Something very large is breathing very politely.*
>
> **🐘 Jumbo (happy):** Good evening! Jumbo Kalahari, from Botswana. I believe I have a reservation. Somewhere.
>
> **👩‍💻 Maya (worried):** You absolutely do. Give me ninety seconds to… invent the guest database.
>
> **🦛 Otis (smug):** Ninety seconds? Fine. But every question you ask PostgreSQL costs one round trip, so don't ask twice.

## The mission

Every database app starts with four verbs: **create, read, update and delete** (CRUD for short). Before Jumbo's brass suitcase touches the floor, Maya needs all four:

1. open the Lisbon dormitory,
2. check Jumbo in,
3. look him up (and confirm a ghost is *not* staying here),
4. upgrade his loyalty tier and, eventually, check him out.

The whole chapter is one runnable script. You'll walk through it step by step.

> [!WARNING]
> **🦒 Gerald's plan**
>
> "Easy! `INSERT` the guest, then `SELECT` him right back, so we learn which ID the database gave him. Oh, and his badge number. And his default tier. That's just two trips to the database per guest. What could go wrong at 01:00 when the herd arrives?"
>
> Two round trips per check-in, and a window in which another receptionist can change the row between your `INSERT` and your `SELECT`.

## 1. Open the dormitory

Tables first. `pgdorm` describes tables as Python classes (`Dormitory`, `Room`, `Guest`, … in the shared [`examples/schema/__init__.py`](../../examples/schema/__init__.py)), and `create_all()` turns them into real PostgreSQL tables:

<!-- dorm:code hello_dorm#open_dormitory -->
```python title="examples/hello_dorm.py · open_dormitory" hl_lines="19"
async def open_dormitory(pool: pgd.Pool) -> Dormitory:
    # Insert the flagship Lisbon dormitory and hydrate the created row via RETURNING.
    dorm = await pool.one(
        pgd.insert(Dormitory)
        .values(
            Dormitory(
                code="LIS",
                name="The Elephant Dormitory — Lisbon",
                city="Lisbon",
                country="PT",
                timezone="Europe/Lisbon",
                city_tax=Decimal("4.00"),
                opened_on=date(2024, 5, 1),
            )
        )
        .returning(Dormitory)
    )
    print(f"opened {dorm.name} (check-in {dorm.check_in:%H:%M})")
    # => opened The Elephant Dormitory — Lisbon (check-in 15:00)
    return dorm
```
<!-- /dorm:code -->

**What just happened**

- `create_all(*ACT1_TABLES)` created every Act I table **in dependency order** (dormitories before rooms, rooms before guests) and seeded the lookup tables such as `species_type` with their fixed values. Running it twice is harmless.
- `pgd.insert(Dormitory).values(Dormitory(...))` builds the `INSERT` from a typed object. Misspell a column and your editor complains before PostgreSQL ever sees it.
- We never set `check_in`, yet the output says `15:00`. That's the column default from the schema, handed back by `.returning(Dormitory)`.

## 2. Check Jumbo in

<!-- dorm:code hello_dorm#check_in -->
```python title="examples/hello_dorm.py · check_in" hl_lines="20"
async def check_in(pool: pgd.Pool) -> Guest:
    # Check in a savanna elephant guest; PostgreSQL populates defaults and VIRTUAL full_name.
    jumbo = await pool.one(
        pgd.insert(Guest)
        .values(
            Guest(
                email="jumbo@savanna.org",
                first_name="Jumbo",
                last_name="Kalahari",
                species_type_id=Species.SAVANNA,
                country="BW",
            )
        )
        .returning(Guest)
    )
    print(
        f"checked in {jumbo.full_name} [{jumbo.species_type_id.name}] "
        f"tier={jumbo.loyalty_tier_type_id.name}"
    )
    # => checked in Jumbo Kalahari [SAVANNA] tier=CALF
    return jumbo
```
<!-- /dorm:code -->

**What just happened**

- `.returning(Guest)` asks PostgreSQL to send back the **whole row it just stored**, including everything *it* generated: the identity `guest_id`, a time-ordered UUIDv7 `public_id` badge, the default `loyalty_tier_type_id` (`CALF`) and `full_name`, a PostgreSQL **virtual generated column** that is computed on read and never stored.
- All of that arrives **in the same round trip** as the insert. Gerald's second trip simply doesn't exist.
- `pool.one(...)` means "exactly one row, please", and you get a real `Guest` object back, not a dictionary.

## 3. Look him up, and look up a ghost

<!-- dorm:code hello_dorm#look_up -->
```python title="examples/hello_dorm.py · look_up" hl_lines="9"
async def look_up(pool: pgd.Pool, guest_id: int) -> None:
    # Pipeline two guest lookups (one hit, one miss) in a single round trip.
    async with pool.pipeline() as pipe:
        h_found = pipe.add(pgd.select(Guest).where(Guest.guest_id == guest_id))
        h_missing = pipe.add(pgd.select(Guest).where(Guest.email == "ghost@tundra.org"))
    found = h_found.one()
    missing = next(iter(h_missing.all()), None)
    print(f"lookup: found={found.first_name}, missing={missing}")
    # => lookup: found=Jumbo, missing=None
```
<!-- /dorm:code -->

**What just happened**

- `.where(Guest.guest_id == guest_id)` is ordinary Python comparison syntax that compiles into a parameterised `WHERE "guest_id" = $1`. Values travel separately from the SQL text, so there's no string concatenation and no SQL injection.
- `pool.pipeline()` batches both `SELECT` queries into one round trip; `h_found.one()` enforces "exactly one row" (raising `pgd.errors.NoResultError` when nothing matches), while `next(iter(h_missing.all()), None)` handles an expected miss. Outside a pipeline, `pool.one_or_none(...)` returns `Guest | None` directly.

## 4. Upgrade, then check out

<!-- dorm:code hello_dorm#upgrade_and_check_out -->
```python title="examples/hello_dorm.py · upgrade_and_check_out" hl_lines="13 17"
async def upgrade_and_check_out(pool: pgd.Pool, guest_id: int) -> None:
    # Upgrade loyalty tier and peanut points with RETURNING, then delete the checked-out guest.
    upgraded = await pool.one(
        pgd.update(Guest)
        .set(loyalty_tier_type_id=LoyaltyTier.SILVER, peanut_points=500)
        .where(Guest.guest_id == guest_id)
        .returning(Guest)
    )
    print(
        f"upgraded {upgraded.full_name}: {upgraded.loyalty_tier_type_id.name}, "
        f"{upgraded.peanut_points} pts"
    )
    # => upgraded Jumbo Kalahari: SILVER, 500 pts

    deleted = await pool.execute(pgd.delete(Guest).where(Guest.guest_id == guest_id))
    print(f"checked out {deleted} guest")
    # => checked out 1 guest
```
<!-- /dorm:code -->

**What just happened**

- `pgd.update(Guest).set(...)` names exactly the columns to change; everything else stays untouched.
- `pool.execute(...)` returns how many rows were affected, which is handy for "did that actually delete anything?" checks.
- Both statements carry a `.where(...)`. Try leaving it out in the next chapter and watch `pgdorm` refuse to run it.

> [!TIP]
> **🦛 Otis's basement: why one question costs one round trip**
>
> Each `pool.one(...)` above is a single exchange in PostgreSQL's extended query protocol: `Parse` (only the first time; after that the prepared statement is reused), `Bind` with the parameters, `Execute`, then `Sync`, and PostgreSQL answers. That's **one network round trip (RTT)**. `INSERT … RETURNING` is what lets the ID, the badge and the computed name ride back on the same trip, instead of costing a second `SELECT`.

## What PostgreSQL actually received

Every statement this chapter sent was captured live from PostgreSQL during the test suite:

<!-- dorm:wire hello_dorm -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 6 statements in 5 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 ──
INSERT INTO core.dormitory (region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
RETURNING dormitory_id, region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on;
-- → 1 row

-- ── round trip 2 ──
INSERT INTO desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at;
-- → 1 row

-- ── round trip 3 · 2 statements pipelined ──
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE guest_id = $1;
-- → 1 row
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE email = $1;

-- ── round trip 4 ──
UPDATE desk.guest
SET
  loyalty_tier_type_id = $1,
  peanut_points = $2
WHERE guest_id = $3
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at;
-- → 1 row

-- ── round trip 5 ──
DELETE FROM desk.guest
WHERE guest_id = $1;
-- → 1 affected
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Created tables and seeded lookup values with `create_all()`
> - [x] Inserted a typed row and received server-generated values with `.returning()`
> - [x] Handled both "exactly one row" (`one`) and expected misses (or `one_or_none()` outside a pipeline)
> - [x] Updated and deleted one row by primary key

> [!TIP]
> **🧪 Try it yourself**
>
> Run the script linked at the top of this page. Then change Jumbo's `country="BW"` to `country="BWA"` and run it again. Which error do you get, and which layer raised it? (Hint: look up `Country` in `examples/schema/__init__.py`.)

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/crud/test_quickstart.py`](../../tests/integration/crud/test_quickstart.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

> [!NOTE]
> **📝 Sticky note from Management**
>
> *"Guest in room 2B wants to change ONE thing on her profile. Do NOT erase the rest of it this time."*

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Act I · The First Night](act1/index.md) | [Chapter 2 · Partial Updates & Guardrails →](02_patch_and_returning.md) |
<!-- /dorm:nav -->
