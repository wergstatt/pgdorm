# Chapter 1 — First Check-In

<!-- dorm:hero -->
**Foundation · Chapter 1** · 🕛 Night 1 · 00:05 · ⏱ 6 min read · 🥜◌◌◌◌

`create_all()` · `insert().returning()` · `one_or_none()` · `update().set()` · `delete()`

▶ Run it yourself: [`examples/101_hello_dorm.py`](../../examples/101_hello_dorm.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=lobby -->
> *00:05. The lobby door creaks open. Something very large is breathing very politely.*
>
> **🐘 Jumbo (happy):** Good evening! Jumbo Kalahari, from Botswana. I believe I have a reservation. Somewhere.
>
> **👩‍💻 Maya (worried):** You absolutely do. Give me ninety seconds to… invent the guest database.
>
> **🦀 Ferris (smug):** Ninety seconds? Fine. But every question you ask PostgreSQL costs one round trip, so don't ask twice.

## The mission

Every database app starts with four verbs: **create, read, update and delete** (CRUD for short). Before Jumbo's brass suitcase touches the floor, Maya needs all four:

1. open the Lisbon dormitory,
2. check Jumbo in,
3. look him up (and confirm a ghost is *not* staying here),
4. upgrade his loyalty tier and, eventually, check him out.

The whole chapter is one runnable script. You'll walk through it step by step.

> [!WARNING]
> **🐼 The Panda's plan**
>
> "Easy! `INSERT` the guest, then `SELECT` him right back, so we learn which ID the database gave him. Oh, and his badge number. And his default tier. That's just two trips to the database per guest. What could go wrong at 01:00 when the herd arrives?"
>
> Two round trips per check-in, and a window in which another receptionist can change the row between your `INSERT` and your `SELECT`.

## 1. Open the dormitory

Tables first. `pgdorm` describes tables as Python classes (`Dormitory`, `Room`, `Guest`, … in the shared [`examples/schema/__init__.py`](../../examples/schema/__init__.py)), and `create_all()` turns them into real PostgreSQL tables:

<!-- dorm:code hello_dorm#open_dormitory -->
```python title="examples/101_hello_dorm.py · open_dormitory" hl_lines="20"
async def open_dormitory(pool: pg.Pool) -> Dormitory:
    # create_all() creates tables in dependency order and seeds every TypeTable.
    await pool.create_all(*ACT1_TABLES)
    dorm = await pool.one(
        pg.insert(Dormitory)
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
- `pg.insert(Dormitory).values(Dormitory(...))` builds the `INSERT` from a typed object. Misspell a column and your editor complains before PostgreSQL ever sees it.
- We never set `check_in`, yet the output says `15:00`. That's the column default from the schema, handed back by `.returning(Dormitory)`.

## 2. Check Jumbo in

<!-- dorm:code hello_dorm#check_in -->
```python title="examples/101_hello_dorm.py · check_in" hl_lines="19"
async def check_in(pool: pg.Pool) -> Guest:
    jumbo = await pool.one(
        pg.insert(Guest)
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

- `.returning(Guest)` asks PostgreSQL to send back the **whole row it just stored**, including everything *it* generated: the identity `guest_id`, a time-ordered UUIDv7 `public_id` badge, the default `loyalty_tier` (`CALF`) and `full_name`, a PostgreSQL **virtual generated column** that is computed on read and never stored.
- All of that arrives **in the same round trip** as the insert. The Panda's second trip simply doesn't exist.
- `pool.one(...)` means "exactly one row, please", and you get a real `Guest` object back, not a dictionary.

## 3. Look him up, and look up a ghost

<!-- dorm:code hello_dorm#look_up -->
```python title="examples/101_hello_dorm.py · look_up" hl_lines="5"
async def look_up(pool: pg.Pool, guest_id: int) -> None:
    found = await pool.one(pg.select(Guest).where(Guest.guest_id == guest_id))
    missing = await pool.one_or_none(pg.select(Guest).where(Guest.email == "ghost@tundra.org"))
    print(f"lookup: found={found.first_name}, missing={missing}")
    # => lookup: found=Jumbo, missing=None
```
<!-- /dorm:code -->

**What just happened**

- `.where(Guest.guest_id == guest_id)` is ordinary Python comparison syntax that compiles into a parameterised `WHERE "guest_id" = $1`. Values travel separately from the SQL text, so there's no string concatenation and no SQL injection.
- `pool.one(...)` raises `pg.NoResultError` if nothing matches. Use it when "not found" is a bug.
- `pool.one_or_none(...)` returns `Guest | None`. Use it when "not found" is a perfectly normal answer, like a ghost who never checked in.

## 4. Upgrade, then check out

<!-- dorm:code hello_dorm#upgrade_and_check_out -->
```python title="examples/101_hello_dorm.py · upgrade_and_check_out" hl_lines="12 16"
async def upgrade_and_check_out(pool: pg.Pool, guest_id: int) -> None:
    upgraded = await pool.one(
        pg.update(Guest)
        .set(loyalty_tier_type_id=LoyaltyTier.SILVER, peanut_points=500)
        .where(Guest.guest_id == guest_id)
        .returning(Guest)
    )
    print(
        f"upgraded {upgraded.full_name}: {upgraded.loyalty_tier_type_id.name}, "
        f"{upgraded.peanut_points} pts"
    )
    # => upgraded Jumbo Kalahari: SILVER, 500 pts

    deleted = await pool.execute(pg.delete(Guest).where(Guest.guest_id == guest_id))
    print(f"checked out {deleted} guest")
    # => checked out 1 guest
```
<!-- /dorm:code -->

**What just happened**

- `pg.update(Guest).set(...)` names exactly the columns to change; everything else stays untouched.
- `pool.execute(...)` returns how many rows were affected, which is handy for "did that actually delete anything?" checks.
- Both statements carry a `.where(...)`. Try leaving it out in the next chapter and watch `pgdorm` refuse to run it.

> [!TIP]
> **🦀 Ferris' basement: why one question costs one round trip**
>
> Each `pool.one(...)` above is a single exchange in PostgreSQL's extended query protocol: `Parse` (only the first time; after that the prepared statement is reused), `Bind` with the parameters, `Execute`, then `Sync`, and PostgreSQL answers. That's **one network round trip (RTT)**. `INSERT … RETURNING` is what lets the ID, the badge and the computed name ride back on the same trip, instead of costing a second `SELECT`.

## What PostgreSQL actually received

Every statement this chapter sent was captured from a live PostgreSQL while the test suite ran. Open it up. This is the real SQL, not a hand-written approximation:

<!-- dorm:wire hello_dorm -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 33 statements in 7 round trips (captured live on PostgreSQL)</summary>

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

-- ── round trip 2 ──
INSERT INTO core.dormitory (region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
RETURNING dormitory_id, region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on;
-- → 1 row

-- ── round trip 3 ──
INSERT INTO front_desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in, created_at;
-- → 1 row

-- ── round trip 4 ──
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in, created_at
FROM front_desk.guest
WHERE guest_id = $1;
-- → 1 row

-- ── round trip 5 ──
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in, created_at
FROM front_desk.guest
WHERE email = $1;

-- ── round trip 6 ──
UPDATE front_desk.guest
SET
  loyalty_tier_type_id = $1,
  peanut_points = $2
WHERE guest_id = $3
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in, created_at;
-- → 1 row

-- ── round trip 7 ──
DELETE FROM front_desk.guest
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
> - [x] Told "exactly one" (`one`) apart from "maybe none" (`one_or_none`)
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
| [← Foundation · The First Night](act1/index.md) | [Chapter 2 · Partial Updates & Guardrails →](02_patch_and_returning.md) |
<!-- /dorm:nav -->
