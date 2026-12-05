# Chapter 3 — The 01:00 Herd

<!-- dorm:hero -->
**Foundation · Chapter 3** · 🕛 Night 1 · 01:00 · ⏱ 8 min read · 🥜🥜◌◌◌

`insert_many()` · `UNNEST WITH ORDINALITY` · `in_any() → = ANY($1)` · `on_conflict_do_update()`

▶ Run it yourself: [`examples/160_bulk_insert_and_upsert.py`](../../examples/160_bulk_insert_and_upsert.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=lobby -->
> *01:00. The ferry is in. The hill is shaking.*
>
> **🐘 Jumbo (worried):** Maya, there are forty of them. They booked through a travel agency. The agency sent a list.
>
> **🐼 Panda (smug):** Simple! A `for` loop. Forty elephants, forty `INSERT`s. Then forty `SELECT`s to check who's already here.
>
> **🦀 Ferris (smug):** Or one statement that carries the whole list. Three elephants or three thousand: same SQL, same single trip.

## The mission

Two jobs before the herd reaches the door:

1. **Outfit the building.** Twelve rooms across three floors need to exist, all together or not at all.
2. **Import the herd.** Insert new guests, look up who's already registered, and refresh the agency's updated profiles without wiping loyalty tiers.

> [!WARNING]
> **🐼 The Panda's plan**
>
<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#story03_panda_loop quote=true -->
> ```python title="tests/unit/docs/test_doc_guide_snippets.py · story03_panda_loop"
> for guest in herd:
>     await pool.execute(pg.insert(Guest).values(guest))
> ```
<!-- /dorm:test-code -->
>
> Forty elephants means forty statements and forty round trips. The lookup is worse: building `WHERE email IN ($1, $2, …, $40)` creates a different SQL text for every list length, so client prepared statements can't be reused across sizes, query logs split across variants, and multi-row `VALUES` inserts still create distinct entries in `pg_stat_statements`.

<!-- dorm:comic scene=lobby -->
> **🦀 Ferris (happy):** Here's the trick. Instead of forty rows, send PostgreSQL a few *arrays*: every email, every name, every species. One per column.

![Forty single INSERTs versus one insert_many that ships one array per column through UNNEST](../assets/art/diagrams/bulk-unnest.svg)

## 1. Outfit twelve rooms in one transaction

<!-- dorm:code bulk_insert_and_upsert#outfit_dormitory -->
```python title="examples/160_bulk_insert_and_upsert.py · outfit_dormitory" hl_lines="31"
async def outfit_dormitory(pool: pg.Pool) -> Dormitory:
    async with pool.transaction() as tx:
        dorm = await tx.one(
            pg.insert(Dormitory)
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
        created = await tx.all(pg.insert_many(Room, rooms).returning(Room))
    print(f"outfitted {len(created)} rooms ({created[0].number}..{created[-1].number})")
    # => outfitted 12 rooms (101..304)
    return dorm
```
<!-- /dorm:code -->

**What just happened**

- `async with pool.transaction() as tx:` opens a transaction. Either the dormitory **and** all twelve rooms exist afterwards, or none of them do. If anything inside the block raises, everything is rolled back.
- `pg.insert_many(Room, rooms)` sends all twelve rooms in **one statement**, and `.returning(Room)` hands them back **in input order**, with their new `room_id`s.
- The list comprehension builds plain `Room` objects. There's no session to attach them to and nothing to flush. What you build is what gets sent.

## 2. Import, look up and sync the herd

<!-- dorm:code bulk_insert_and_upsert#import_and_sync_herd -->
```python title="examples/160_bulk_insert_and_upsert.py · import_and_sync_herd" hl_lines="34 45 78 79"
async def import_and_sync_herd(pool: pg.Pool) -> None:
    # insert_many binds one array per column via UNNEST WITH ORDINALITY, so 3 guests or 3,000
    # share one SQL text and one prepared-statement entry in pg_stat_statements.
    bulk_insert = pg.insert_many(
        Guest,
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
        pg.select(Guest)
        .where(Guest.email.in_any(["jumbo@savanna.org", "bram@tundra.org"]))
        .order_by(Guest.first_name.asc())
    )
    compiled_lookup = pool.compile(herd_lookup)
    guests = await pool.all(herd_lookup)
    print(f"matched {[g.first_name for g in guests]} via ANY={'ANY($1)' in compiled_lookup.sql}")
    # => matched ['Bram', 'Jumbo'] via ANY=True

    # Travel agency sends refreshed profiles: update changed fields, preserve loyalty state.
    synced = await pool.all(
        pg.insert_many(
            Guest,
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
```
<!-- /dorm:code -->

**What just happened**

- `insert_many` compiled to `INSERT … SELECT … FROM unnest($1, $2, …) WITH ORDINALITY … ORDER BY u.ord`. Each parameter is **one array per column**, and `WITH ORDINALITY` keeps the rows in your order. The example prints `UNNEST=True` because it checks the compiled SQL.
- `Guest.email.in_any([...])` always compiles to `= ANY($1)` with a single array parameter. Two emails or two hundred, the SQL text never changes.
- `.on_conflict_do_update(Guest.email, by_name=True, exclude=(Guest.loyalty_tier, Guest.peanut_points))` is an **upsert**: `by_name=True` updates every writable column present in the `INSERT` from `EXCLUDED`, automatically skipping omitted SQL defaults like `public_id` (`uuidv7()`), generated columns, and the excluded loyalty fields. Koko keeps her `SILVER` tier while her name and phone refresh; Pip is new, so she's inserted. (When you only want to touch one or two columns, pass `update_cols=(...)` for a tiny allowlist.)

Here's the upsert exactly as PostgreSQL received it, captured during the last test run:

<!-- dorm:sql bulk_insert_and_upsert match='ON CONFLICT (email)' -->
```sql
-- captured live from PostgreSQL · examples/__wire__/bulk_insert_and_upsert.sql
INSERT INTO front_desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5, u.c6, u.c7, u.c8, u.c9, u.c10
FROM unnest($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, c6, c7, c8, c9, c10, ord)
ORDER BY u.ord
ON CONFLICT (email) DO UPDATE SET
  first_name = EXCLUDED.first_name,
  last_name = EXCLUDED.last_name,
  species_type_id = EXCLUDED.species_type_id,
  phone = EXCLUDED.phone,
  country = EXCLUDED.country,
  birth_date = EXCLUDED.birth_date,
  preferences = EXCLUDED.preferences,
  marketing_opt_in = EXCLUDED.marketing_opt_in
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in, created_at;
```
<!-- /dorm:sql -->

> [!TIP]
> **🦀 Ferris' basement: one SQL text, forever**
>
> One SQL text means **one client-side prepared statement** and **one cached plan** per query, so PostgreSQL runs `Parse` once regardless of list or batch length. (modern PostgreSQL also squashes variable `IN` lists inside `pg_stat_statements`; `pgdorm` gives you the same shape stability at the wire protocol level, in query logs, and for bulk `UNNEST` inserts too — which `IN`-list squashing doesn't cover.) This is a house rule of pgdorm: no variable-length `IN (…)` lists, ever.

## What PostgreSQL actually received

<!-- dorm:wire bulk_insert_and_upsert -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 34 statements in 7 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 27 statements pipelined ──
BEGIN;
CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public;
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
COMMIT;

-- ── round trip 2 · 2 statements pipelined ──
BEGIN;
INSERT INTO core.dormitory (region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
RETURNING dormitory_id, region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on;
-- → 1 row

-- ── round trip 3 ──
INSERT INTO housekeeping.room (dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8), ($9, $10, $11, $12, $13, $14, $15, $16), ($17, $18, $19, $20, $21, $22, $23, $24), ($25, $26, $27, $28, $29, $30, $31, $32), ($33, $34, $35, $36, $37, $38, $39, $40), ($41, $42, $43, $44, $45, $46, $47, $48), ($49, $50, $51, $52, $53, $54, $55, $56), ($57, $58, $59, $60, $61, $62, $63, $64), ($65, $66, $67, $68, $69, $70, $71, $72), ($73, $74, $75, $76, $77, $78, $79, $80), ($81, $82, $83, $84, $85, $86, $87, $88), ($89, $90, $91, $92, $93, $94, $95, $96)
RETURNING room_id, dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service;
-- → 12 rows

-- ── round trip 4 ──
COMMIT;

-- ── round trip 5 ──
INSERT INTO front_desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5, u.c6, u.c7, u.c8, u.c9, u.c10
FROM unnest($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, c6, c7, c8, c9, c10, ord)
ORDER BY u.ord;
-- → 3 affected

-- ── round trip 6 ──
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in, created_at
FROM front_desk.guest
WHERE email = ANY($1)
ORDER BY first_name ASC;
-- → 2 rows

-- ── round trip 7 ──
INSERT INTO front_desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5, u.c6, u.c7, u.c8, u.c9, u.c10
FROM unnest($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, c6, c7, c8, c9, c10, ord)
ORDER BY u.ord
ON CONFLICT (email) DO UPDATE SET
  first_name = EXCLUDED.first_name,
  last_name = EXCLUDED.last_name,
  species_type_id = EXCLUDED.species_type_id,
  phone = EXCLUDED.phone,
  country = EXCLUDED.country,
  birth_date = EXCLUDED.birth_date,
  preferences = EXCLUDED.preferences,
  marketing_opt_in = EXCLUDED.marketing_opt_in
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in, created_at;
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
