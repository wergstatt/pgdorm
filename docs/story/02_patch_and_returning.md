# Chapter 2 — Partial Updates & Guardrails

<!-- dorm:hero -->
**Act I · Chapter 2** · 🕛 Night 1 · 00:40 · ⏱ 8 min read · 🥜🥜◌◌◌

`pgd.UNSET` · `RETURNING OLD/NEW` · `UnsafeDmlError` · `UniqueViolationError`

▶ Run it yourself: [`examples/patch_and_returning.py`](../../examples/patch_and_returning.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=lobby -->
> *00:40. Pip, a Bornean pygmy elephant, has been at the kiosk for eleven minutes.*
>
> **🐘 Pip (happy):** I'd like the newsletter, please! Just the newsletter. Don't touch anything else, I like my phone number.
>
> **🦒 Gerald (smug):** Easy. Take the whole form, `UPDATE` every column. Empty fields become `NULL`. Clean!
>
> **🐘 Pip (worried):** …why did I stop getting text messages?

## The mission

The front desk receives **partial** changes all night: one guest opts into marketing, another removes a phone number, a third earns loyalty points at two desks at once. Maya needs updates that:

1. change only the fields that were actually sent,
2. can deliberately set a field to "nothing" (`NULL`) when that's the intent,
3. never lose points when two desks write at the same time,
4. never let a tired intern delete every room in the building.

> [!WARNING]
> **🦒 Gerald's plan**
>
> "Read the guest, change the fields in Python, write the whole row back. For points: read the balance, add 1,250, write it back."
>
> Three bugs in one plan. Omitted form fields overwrite real data with `NULL`. Two desks crediting points at the same moment both read `0` and both write `1250`, so one credit vanishes. And nothing stops `DELETE FROM room` from running without a `WHERE`.

## 1. Updates that only touch what you sent

pgdorm gives every field **three states**, which is exactly what an HTTP `PATCH` needs:

| You pass | pgdorm does |
| :--- | :--- |
| `pgd.UNSET` (the default) | Leaves the column out of the `UPDATE` entirely. |
| `None` | Writes SQL `NULL` on purpose. |
| A value | Overwrites the column. |

<!-- dorm:code patch_and_returning#patch_guest -->
```python title="examples/patch_and_returning.py · patch_guest"
async def patch_guest(
    pool: pgd.Pool,
    guest_id: int,
    *,
    phone: str | pgt.UnsetType | None = pgd.UNSET,
    country: str | pgt.UnsetType | None = pgd.UNSET,
    marketing_opt_in: bool | pgt.UnsetType = pgd.UNSET,
) -> Guest:
    # UNSET skips the column, None writes SQL NULL, and a concrete value overwrites it.
    return await pool.one(
        pgd.update(Guest)
        .set(phone=phone, country=country, marketing_opt_in=marketing_opt_in)
        .where(Guest.guest_id == guest_id)
        .returning(Guest)
    )
```
<!-- /dorm:code -->

Here it is in action. Pip opts in, and her phone number survives. Later she asks to remove the phone number, and only that changes:

<!-- dorm:code patch_and_returning#run -->
```python title="examples/patch_and_returning.py · run" hl_lines="6 10"
async def run(pool: pgd.Pool, ctx: tuple[Dormitory, Guest]) -> None:
    dorm, pip = ctx

    pip = await patch_guest(pool, pip.guest_id, marketing_opt_in=True)
    print(f"opted in: phone={pip.phone}, country={pip.country}, opt_in={pip.marketing_opt_in}")
    # => opted in: phone=+60 88 555 019, country=MY, opt_in=True

    pip = await patch_guest(pool, pip.guest_id, phone=None)
    print(f"cleared phone: phone={pip.phone}, country={pip.country}")
    # => cleared phone: phone=None, country=MY

    await credit_points(pool, pip.guest_id)
    await reject_bad_writes(pool, dorm)
```
<!-- /dorm:code -->

**What just happened**

- `patch_guest(pool, pip.guest_id, marketing_opt_in=True)` left `phone` and `country` as `pgd.UNSET`, so the generated `UPDATE` only contains `"marketing_opt_in" = $1`. Check the SQL at the end of the chapter.
- `phone=None` is not the same as "not sent". It produced `"phone" = $1` with `NULL` as the value, exactly as intended.
- The type hints (`str | pgt.UnsetType | None`) make the three states visible in your editor, and type checkers enforce them.

## 2. Arithmetic on the server, old and new values in one trip

Loyalty points are where lost updates hide. Instead of reading the balance into Python, Maya lets PostgreSQL do the addition, and asks for the value **before and after** in the same statement:

<!-- dorm:code patch_and_returning#credit_points -->
```python title="examples/patch_and_returning.py · credit_points" hl_lines="15"
async def credit_points(pool: pgd.Pool, guest_id: int) -> None:
    # Server-side arithmetic prevents lost updates; RETURNING OLD/NEW + expr reports all in 1 RTT.
    async with pool.trace() as tr:
        before, after, doubled = await pool.one(
            pgd.update(Guest)
            .set(peanut_points=Guest.peanut_points + 1_250)
            .where(Guest.guest_id == guest_id)
            .returning(
                pgd.old(Guest.peanut_points),
                pgd.new(Guest.peanut_points),
                (Guest.peanut_points * 2).alias("doubled"),
            )
        )
    print(f"peanut points: {before} -> {after} (2x={doubled}, {tr.rtts} RTT)")
    # => peanut points: 0 -> 1250 (2x=2500, 1 RTT)
```
<!-- /dorm:code -->

**What just happened**

- `Guest.peanut_points + 1_250` is an expression, not a Python number. It compiles to `SET "peanut_points" = "peanut_points" + $1`, so PostgreSQL applies it atomically under the row lock. Two desks can run this at once and both credits land. For strict static type checking of column-to-expression assignments, pass typed `Col.to(...)` pairs to `.set(Guest.peanut_points.to(Guest.peanut_points + 1_250))`.
- `pgd.old(...)` and `pgd.new(...)` use **`RETURNING OLD/NEW` in PostgreSQL**. You get the before and after values of the same row, in the same round trip (`1 RTT`, measured by `pool.trace()`).

## 3. Typed errors and a refusal to delete everything

Constraints are the database's way of saying no. pgdorm turns each "no" into a specific Python exception that carries the constraint's name, so you never parse error strings:

<!-- dorm:code patch_and_returning#reject_bad_writes -->
```python title="examples/patch_and_returning.py · reject_bad_writes" hl_lines="16 32 48 55"
async def reject_bad_writes(pool: pgd.Pool, dorm: Dormitory) -> None:
    room_101 = Room(
        dormitory_id=dorm.dormitory_id,
        number="101",
        floor=1,
        room_category_type_id=RoomCategory.BUNK,
        max_guests=2,
    )
    await pool.execute(pgd.insert(Room).values(room_101))

    # Constraint violations surface as typed exceptions carrying the exact constraint name.
    try:
        await pool.execute(pgd.insert(Room).values(room_101))
    except pgd.errors.UniqueViolationError as err:
        print(f"duplicate room blocked: {err.constraint_name}")
        # => duplicate room blocked: uq__room__dormitory_id__number__zpapyc

    try:
        await pool.execute(
            pgd.insert(Room).values(
                Room(
                    dormitory_id=dorm.dormitory_id,
                    number="999",
                    floor=9,
                    room_category_type_id=RoomCategory.PENTHOUSE,
                    max_guests=20,
                )
            )
        )
    except pgd.errors.CheckViolationError as err:
        print(f"overcrowded room blocked: {err.constraint_name}")
        # => overcrowded room blocked: ck__room__max_guests_between_1_and_8__rklvfl

    try:
        await pool.execute(
            pgd.insert(Room).values(
                Room(
                    dormitory_id=-1,
                    number="404",
                    floor=4,
                    room_category_type_id=RoomCategory.POD,
                    max_guests=2,
                )
            )
        )
    except pgd.errors.ForeignKeyViolationError as err:
        print(f"orphan room blocked: {err.constraint_name}")
        # => orphan room blocked: fk__room__dormitory_id__dormitory__mwnhzk

    # Bare DELETE / UPDATE without WHERE is refused at compile time unless explicitly justified.
    try:
        pgd.compile(pgd.delete(Room))
    except pgd.errors.UnsafeDmlError:
        print("full-table delete refused by UnsafeDmlError")
        # => full-table delete refused by UnsafeDmlError
```
<!-- /dorm:code -->

**What just happened**

- Room `101` already exists in Lisbon, so `UNIQUE (dormitory_id, number)` fires and you catch `pgd.errors.UniqueViolationError` with `err.constraint_name == "uq__room__dormitory_id__number__shlxfd"`.
- Twenty guests in one room breaks `CHECK (max_guests BETWEEN 1 AND 8)`, raised as `pgd.errors.CheckViolationError`.
- A room in dormitory `-1` has no parent, so the foreign key raises `pgd.errors.ForeignKeyViolationError`.
- `pgd.delete(Room)` with **no `.where(...)`** never reaches the network: `pgd.compile(...)` raises `pgd.errors.UnsafeDmlError` immediately.

> [!TIP]
> **💡 When you really do mean every row**
>
> Say so, with a reason: `pgd.delete(Room).allow_full_table(reason="nightly reset of the demo database")`. The reason string ends up in code review, where it belongs.

> [!TIP]
> **🦛 Otis's basement: why RETURNING OLD/NEW matters**
>
> Earlier PostgreSQL releases required either a second `SELECT … FOR UPDATE` round trip before the update or a self-joining CTE to read the previous row value. Modern PostgreSQL supports `RETURNING old.col, new.col` natively, and pgdorm capability-gates newer server features before anything hits the wire.

## What PostgreSQL actually received

<!-- dorm:wire patch_and_returning -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 7 statements in 7 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 ──
UPDATE desk.guest
SET marketing_opt_in = $1
WHERE guest_id = $2
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at;
-- → 1 row

-- ── round trip 2 ──
UPDATE desk.guest
SET phone = $1
WHERE guest_id = $2
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at;
-- → 1 row

-- ── round trip 3 ──
UPDATE desk.guest
SET peanut_points = peanut_points + $1
WHERE guest_id = $2
RETURNING OLD.peanut_points, NEW.peanut_points, peanut_points * $3 AS doubled;
-- → 1 row

-- ── round trip 4 ──
INSERT INTO ops.room (dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8);
-- → 1 affected

-- ── round trip 5 ──
INSERT INTO ops.room (dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8);
-- ✗ PostgreSQL rejected this round trip: SQLSTATE 23505

-- ── round trip 6 ──
INSERT INTO ops.room (dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8);
-- ✗ PostgreSQL rejected this round trip: SQLSTATE 23514

-- ── round trip 7 ──
INSERT INTO ops.room (dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8);
-- ✗ PostgreSQL rejected this round trip: SQLSTATE 23503
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Sent partial updates with `pgd.UNSET`, and deliberate `NULL`s with `None`
> - [x] Did arithmetic on the server instead of read-modify-write in Python
> - [x] Read before and after values with PostgreSQL `RETURNING OLD/NEW`
> - [x] Caught constraint violations as typed exceptions
> - [x] Watched pgdorm refuse a `DELETE` without `WHERE`

> [!TIP]
> **🧪 Try it yourself**
>
> In `reject_bad_writes`, swap `pgd.delete(Room)` for `pgd.update(Room).set(out_of_service=True)`. Does pgdorm treat a full-table `UPDATE` like a full-table `DELETE`?

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/crud/test_quickstart.py`](../../tests/integration/crud/test_quickstart.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

> [!NOTE]
> **📝 Sticky note from Management**
>
> *"FERRY DOCKED. Herd of forty walking up the hill. Twelve rooms still not in the system. 01:00 SHARP."*

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 1 · First Check-In](01_hello_dorm.md) | [Chapter 3 · The 01:00 Herd →](03_bulk_insert_and_upsert.md) |
<!-- /dorm:nav -->
