# Chapter 3 — The 01:00 Herd

<!-- dorm:hero -->
**Act I · Chapter 3** · 🕛 Night 1 · 01:00 · ⏱ 9 min read · 🥜🥜◌◌◌

`insert_many()` · `UNNEST WITH ORDINALITY` · `in_any() → = ANY($1)` · `on_conflict_do_update()`

▶ Run it yourself: [`examples/bulk_insert_and_upsert.py`](../../examples/bulk_insert_and_upsert.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=lobby -->
> *01:00. The ferry is in. The hill is shaking.*
>
> **🐘 Jumbo (worried):** Maya, there are forty of them. They booked through a travel agency. The agency sent a list.
>
> **🦒 Gerald (smug):** Simple! A `for` loop. Forty elephants, forty `INSERT`s. Then forty `SELECT`s to check who's already here.
>
> **🦛 Otis (smug):** Or one statement that carries the whole list. Three elephants or three thousand: same SQL, same single trip.

## The mission

Two jobs before the herd reaches the door:

1. **Outfit the building.** Twelve rooms across three floors need to exist, all together or not at all.
2. **Import the herd.** Insert new guests, look up who's already registered, and refresh the agency's updated profiles without wiping loyalty tiers.

> [!WARNING]
> **🦒 Gerald's plan**
>
<!-- dorm:test-code tests/unit/docs/test_doc_guide_recipes.py#story03_gerald_loop quote=true -->
> ```python title="tests/unit/docs/test_doc_guide_recipes.py · story03_gerald_loop"
> for guest in herd:
>     await pool.execute(pgd.insert(Guest).values(guest))
> ```
<!-- /dorm:test-code -->
>
> Forty elephants means forty statements and forty round trips. The lookup is worse: building `WHERE email IN ($1, $2, …, $40)` creates a different SQL text for every list length, so client prepared statements can't be reused across sizes, query logs split across variants, and multi-row `VALUES` inserts still create distinct entries in `pg_stat_statements`.

<!-- dorm:comic scene=lobby -->
> **🦛 Otis (happy):** Here's the trick. Instead of forty rows, send PostgreSQL a few *arrays*: every email, every name, every species. One per column.

![Forty single INSERTs versus one bulk insert that ships one array per column through UNNEST](../assets/art/diagrams/bulk-unnest.svg)

## 1. Outfit twelve rooms in one transaction

<!-- dorm:code bulk_insert_and_upsert#outfit_dormitory -->
```python title="examples/bulk_insert_and_upsert.py · outfit_dormitory" hl_lines="32"
async def outfit_dormitory(pool: pgd.Pool) -> Dormitory:
    # Create the Lisbon dormitory and insert all 12 rooms in one transaction (multi-row VALUES).
    async with pool.transaction() as tx:
        dorm = await tx.one(
            pgd.insert(Dormitory)
            .values(
                Dormitory(
                    code="LIS",
                    name="The Elephant Dormitory — Lisbon",
                    city="Lisbon",
                    country="PT",
                    timezone="Europe/Lisbon",
                    opened_on=date(2024, 5, 1),
                )
            )
            .returning(Dormitory)
        )
        rooms = [
            Room(
                dormitory_id=dorm.dormitory_id,
                number=f"{floor}{suffix}",
                floor=floor,
                room_category_type_id=category,
                max_weight_kg=max_weight,
                max_guests=max_guests,
            )
            for floor in (1, 2, 3)
            for suffix, category, max_weight, max_guests in FLOOR_LAYOUT
        ]
        created = await tx.all(pgd.insert(Room).values(rooms).returning(Room))
    print(f"outfitted {len(created)} rooms ({created[0].number}..{created[-1].number})")
    # => outfitted 12 rooms (101..304)
    return dorm
```
<!-- /dorm:code -->

**What just happened**

- `async with pool.transaction() as tx:` opens a transaction. Either the dormitory **and** all twelve rooms exist afterwards, or none of them do. If anything inside the block raises, everything is rolled back.
- `pgd.insert(Room).values(rooms)` sends all twelve rooms in **one statement** (multi-row `VALUES` for this small batch with `RETURNING`, switching to `UNNEST` for larger or non-`VALUES` batches like `Guest` below), and `.returning(Room)` hands them back **in input order**, with their new `room_id`s.
- The list comprehension builds plain `Room` objects. There's no session to attach them to and nothing to flush. What you build is what gets sent.

## 2. Import, look up and sync the herd

<!-- dorm:code bulk_insert_and_upsert#import_and_sync_herd -->
```python title="examples/bulk_insert_and_upsert.py · import_and_sync_herd" hl_lines="33 44 78 79 101"
async def import_and_sync_herd(pool: pgd.Pool) -> None:
    # insert(Guest).values(...) binds one array per column via UNNEST WITH ORDINALITY, so 3 or 3,000
    # share one SQL text and one prepared-statement entry in pg_stat_statements.
    bulk_insert = pgd.insert(Guest).values(
        [
            Guest(
                email="jumbo@savanna.org",
                first_name="Jumbo",
                last_name="Kalahari",
                species_type_id=Species.SAVANNA,
                country="BW",
            ),
            Guest(
                email="koko@congo.org",
                first_name="Koko",
                last_name="Odzala",
                species_type_id=Species.FOREST,
                country="CG",
                loyalty_tier_type_id=LoyaltyTier.SILVER,
            ),
            Guest(
                email="bram@tundra.org",
                first_name="Bram",
                last_name="Pleistocene",
                species_type_id=Species.MAMMOTH,
                country="IS",
            ),
        ],
    )
    compiled_bulk = pool.compile(bulk_insert)
    inserted = await pool.execute(bulk_insert)
    print(f"imported {inserted} guests via UNNEST={'unnest(' in compiled_bulk.sql}")
    # => imported 3 guests via UNNEST=True

    # = ANY($1) keeps lookup SQL shape constant regardless of list length.
    herd_lookup = (
        pgd.select(Guest)
        .where(Guest.email.in_any(["jumbo@savanna.org", "bram@tundra.org"]))
        .order_by(Guest.first_name.asc())
    )
    compiled_lookup = pool.compile(herd_lookup)
    guests = await pool.all(herd_lookup)
    print(f"matched {[g.first_name for g in guests]} via ANY={'ANY($1)' in compiled_lookup.sql}")
    # => matched ['Bram', 'Jumbo'] via ANY=True

    # Travel agency sends refreshed profiles: update changed fields, preserve loyalty state.
    synced = await pool.all(
        pgd.insert(Guest)
        .values(
            [
                Guest(
                    email="koko@congo.org",
                    first_name="Koko",
                    last_name="Odzala-Mbomo",
                    species_type_id=Species.FOREST,
                    country="CG",
                    phone="+242 06 555 010",
                ),
                Guest(
                    email="pip@borneo.org",
                    first_name="Pip",
                    last_name="Kinabatangan",
                    species_type_id=Species.PYGMY,
                    country="MY",
                    phone=None,
                ),
            ],
        )
        .on_conflict_do_update(
            Guest.email,
            by_name=True,
            exclude=(Guest.loyalty_tier_type_id, Guest.peanut_points),
        )
        .returning(Guest)
    )
    for g in synced:
        print(f"synced {g.full_name} [{g.loyalty_tier_type_id.name}] phone={g.phone}")
        # => synced Koko Odzala-Mbomo [SILVER] phone=+242 06 555 010
        # => synced Pip Kinabatangan [CALF] phone=None

    # Inline pgd.unnest(...) + auto-hoisted Update.from_(cte) applies batch bonuses in 1 RTT.
    bonus_src = pgd.unnest(
        email=["jumbo@savanna.org", "koko@congo.org"],
        bonus=[500, 750],
    ).as_("b")
    email_col = bonus_src.col("email", str)
    bonus_col = bonus_src.col("bonus", int)
    bonus_cte = pgd.cte(
        "bonus_batch",
        pgd.select(bonus_src).columns(email_col, bonus_col),
    )
    credited = await pool.all(
        pgd.update(Guest)
        .from_(bonus_cte)
        .set(peanut_points=Guest.peanut_points + bonus_cte[bonus_col])
        .where(Guest.email == bonus_cte[email_col])
        .returning(Guest.first_name, Guest.peanut_points)
    )
    credited_sorted = sorted(credited, key=lambda r: str(r[0]))
    print(f"credited via unnest+from_(cte): {[(r[0], r[1]) for r in credited_sorted]}")
    # => credited via unnest+from_(cte): [('Jumbo', 500), ('Koko', 750)]

    # Constant-shape bulk UPDATE ... FROM UNNEST via pgd.update_many().
    updated_batch = await pool.all(
        pgd.update_many(
            Guest,
            [
                {"email": "jumbo@savanna.org", "peanut_points": 550},
                {"email": "koko@congo.org", "peanut_points": 800},
            ],
            fields=(Guest.peanut_points,),
            key=Guest.email,
            by_name=True,
        ).returning(Guest.email, Guest.peanut_points)
    )
    assert sorted(updated_batch) == [("jumbo@savanna.org", 550), ("koko@congo.org", 800)]
```
<!-- /dorm:code -->

**What just happened**

- `pgd.insert(Guest).values(...)` compiled to `INSERT … SELECT … FROM unnest($1, $2, …) WITH ORDINALITY … ORDER BY u.ord`. Each parameter is **one array per column**, and `WITH ORDINALITY` keeps the rows in your order. The example prints `UNNEST=True` because it checks the compiled SQL.
- `Guest.email.in_any([...])` always compiles to `= ANY($1)` with a single array parameter. Two emails or two hundred, the SQL text never changes.
- `.on_conflict_do_update(Guest.email, by_name=True, exclude=(Guest.loyalty_tier_type_id, Guest.peanut_points))` is an **upsert**: `by_name=True` updates only writable columns **explicitly supplied** on the input rows from `EXCLUDED`, preserving existing values for omitted column/server defaults (and rejecting heterogeneous batches with mismatched supplied column sets), generated columns, and excluded fields. Koko keeps her `SILVER` tier while her name and phone refresh; Pip is new, so she's inserted. (When you only want to touch one or two columns, pass `update_cols=(...)` for a tiny allowlist.)

Here's the upsert exactly as PostgreSQL received it, captured during the last test run:

<!-- dorm:sql bulk_insert_and_upsert match='ON CONFLICT (email)' -->
```sql
-- captured live from PostgreSQL · examples/__wire__/bulk_insert_and_upsert.sql
INSERT INTO desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5, u.c6, u.c7, u.c8, u.c9, u.c10, u.c11, u.c12, u.c13
FROM unnest($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, c6, c7, c8, c9, c10, c11, c12, c13, ord)
ORDER BY u.ord
ON CONFLICT (email) DO UPDATE SET
  first_name = EXCLUDED.first_name,
  last_name = EXCLUDED.last_name,
  species_type_id = EXCLUDED.species_type_id,
  phone = EXCLUDED.phone,
  country = EXCLUDED.country
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at;
```
<!-- /dorm:sql -->

> [!TIP]
> **🦛 Otis's basement: one SQL text, forever**
>
> One SQL text means **one client-side prepared statement** and **one cached plan** per query, so PostgreSQL runs `Parse` once regardless of list or batch length, keeping query logs and `pg_stat_statements` entries stable across both `= ANY($1)` lookups and bulk `UNNEST` inserts.

## What PostgreSQL actually received

<!-- dorm:wire bulk_insert_and_upsert -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 9 statements in 8 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 2 statements pipelined ──
BEGIN;
INSERT INTO core.dormitory (region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
RETURNING dormitory_id, region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on;
-- → 1 row

-- ── round trip 2 ──
INSERT INTO ops.room (dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8), ($9, $10, $11, $12, $13, $14, $15, $16), ($17, $18, $19, $20, $21, $22, $23, $24), ($25, $26, $27, $28, $29, $30, $31, $32), ($33, $34, $35, $36, $37, $38, $39, $40), ($41, $42, $43, $44, $45, $46, $47, $48), ($49, $50, $51, $52, $53, $54, $55, $56), ($57, $58, $59, $60, $61, $62, $63, $64), ($65, $66, $67, $68, $69, $70, $71, $72), ($73, $74, $75, $76, $77, $78, $79, $80), ($81, $82, $83, $84, $85, $86, $87, $88), ($89, $90, $91, $92, $93, $94, $95, $96)
RETURNING room_id, dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service;
-- → 12 rows

-- ── round trip 3 ──
COMMIT;

-- ── round trip 4 ──
INSERT INTO desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5, u.c6, u.c7, u.c8, u.c9, u.c10, u.c11, u.c12, u.c13
FROM unnest($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, c6, c7, c8, c9, c10, c11, c12, c13, ord)
ORDER BY u.ord;
-- → 3 affected

-- ── round trip 5 ──
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE email = ANY($1)
ORDER BY first_name ASC;
-- → 2 rows

-- ── round trip 6 ──
INSERT INTO desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5, u.c6, u.c7, u.c8, u.c9, u.c10, u.c11, u.c12, u.c13
FROM unnest($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, c6, c7, c8, c9, c10, c11, c12, c13, ord)
ORDER BY u.ord
ON CONFLICT (email) DO UPDATE SET
  first_name = EXCLUDED.first_name,
  last_name = EXCLUDED.last_name,
  species_type_id = EXCLUDED.species_type_id,
  phone = EXCLUDED.phone,
  country = EXCLUDED.country
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at;
-- → 2 rows

-- ── round trip 7 ──
WITH bonus_batch AS (
  SELECT b.email, b.bonus
  FROM unnest($1, $2) WITH ORDINALITY AS b(email, bonus, ord)
)
UPDATE desk.guest
SET peanut_points = guest.peanut_points + bonus_batch.bonus
FROM bonus_batch
WHERE guest.email = bonus_batch.email
RETURNING guest.first_name, guest.peanut_points;
-- → 2 rows

-- ── round trip 8 ──
UPDATE desk.guest
SET peanut_points = _u.peanut_points
FROM unnest($1, $2) WITH ORDINALITY AS _u(email, peanut_points, ord)
WHERE guest.email = _u.email
RETURNING guest.email, guest.peanut_points;
-- → 2 rows
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Grouped writes in a transaction that's all-or-nothing
> - [x] Inserted many rows with one statement and got them back in order
> - [x] Looked up a list with `= ANY($1)` instead of `IN (…)`
> - [x] Upserted with `ON CONFLICT DO UPDATE`, choosing exactly which columns change

> [!TIP]
> **🧪 Try it yourself**
>
> Double the herd: copy the three `Guest(...)` entries in `import_and_sync_herd` with new emails and run the script again. Compare the SQL in the wire transcript before and after. What changed?

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/crud/test_quickstart.py`](../../tests/integration/crud/test_quickstart.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

> [!NOTE]
> **Also in `pgdorm`:** Need to insert rows directly from another query (`INSERT INTO ... SELECT ...`)? Use `Insert.from_select(...)` — see the [Queries & DML Reference](../reference/queries-and-dml.md).

> [!NOTE]
> **📝 Sticky note from Management**
>
> *"The mammoth typed his email in CAPITALS with spaces. Twice. Also he wants a glacier-foam pillow. FIX THE KIOSK."*

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 2 · Partial Updates & Guardrails](02_patch_and_returning.md) | [Chapter 4 · A Mammoth at the Kiosk →](04_column_types_and_ddl.md) |
<!-- /dorm:nav -->
