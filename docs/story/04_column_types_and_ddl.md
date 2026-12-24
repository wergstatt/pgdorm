# Chapter 4 — A Mammoth at the Kiosk

<!-- dorm:hero -->
**Act I · Chapter 4** · 🕛 Night 1 · 02:30 · ⏱ 10 min read · 🥜🥜◌◌◌

`TypeTable` · `TypeDecorator` · `public_id()` · `VIRTUAL columns` · `partial indexes`

▶ Run it yourself: [`examples/column_types_and_ddl.py`](../../examples/column_types_and_ddl.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=lobby -->
> *02:30. The kiosk screen has a trunk print on it.*
>
> **🦣 Bram (happy):** Email: `  Bram.Tundra@Pleistocene.ORG `. Species: mammoth. Pillow: glacier foam. Diet: hay, and apples on Sundays!
>
> **🦒 Gerald (smug):** Store it all as text. Species `"mamoth"`, a JSON string for the pillow, and we'll `.lower()` the email… somewhere.
>
> **👩‍💻 Maya (worried):** "Somewhere" is how we got three spellings of "savanna" last week.

## The mission

Make the **schema** do the boring work, so no service, script or intern can store nonsense:

- species must be one of four real values, and SQL users should see names, not mystery integers;
- emails are always lowercase, however they're typed;
- every guest gets a public badge ID that's safe to put in URLs;
- preferences (pillow, diet, reinforced floor) are structured, typed data;
- "available penthouses with a mud spa" is a fast query, even with a broken room on the floor.

> [!WARNING]
> **🦒 Gerald's plan**
>
> Free-text `species`, `email.strip().lower()` sprinkled across twelve files, and `json.loads(guest["preferences"])` wherever someone remembers. The first missed `.lower()` creates a duplicate account. The first `"Savannah"` breaks every report grouped by species.

## 1. Lookup tables the database enforces

![A Python IntEnum, the seeded species_type lookup table and the guest foreign key that references it](../assets/art/diagrams/type-table.svg)

A **TypeTable** is a small lookup table generated from a Python `IntEnum`. `create_all()` seeds it with the enum's values, and every column that uses the enum becomes a foreign key to it:

<!-- dorm:schema LowerEmail -->
```python title="examples/schema/ · LowerEmail"
class LowerEmail(pgd.TypeDecorator[str, str]):
    """Normalize guest email addresses to lowercase before binding and on hydration."""

    impl = "text"

    def process_bind_param(self, value: str) -> str:
        return value.strip().lower()

    def process_result_value(self, value: str) -> str:
        return value.lower()
```
<!-- /dorm:schema -->

`LowerEmail` is a **TypeDecorator**: a tiny class that transforms values on their way into and out of PostgreSQL. Guest stay preferences (`reinforced_floor`, `extra_peanuts`, `mud_bath_access`, `pillow`) are modeled directly as typed columns on `Guest`.

## 2. Check Bram in, messy input and all

<!-- dorm:code column_types_and_ddl#inspect_type_table_and_codecs -->
```python title="examples/column_types_and_ddl.py · inspect_type_table_and_codecs" hl_lines="24 26 31 38"
async def inspect_type_table_and_codecs(pool: pgd.Pool) -> None:
    # create_all seeds every TypeTable idempotently; LowerEmail normalizes addresses on bind & read.
    async with pool.pipeline() as pipe:
        h_species = pipe.add(pgd.select(SpeciesType).order_by(SpeciesType.pk.asc()))
        h_bram = pipe.add(
            pgd.insert(Guest)
            .values(
                Guest(
                    email="  Bram.Tundra@Pleistocene.ORG ",
                    first_name="Bram",
                    last_name="Pleistocene",
                    species_type_id=Species.MAMMOTH,
                    birth_date=date(1998, 12, 1),
                    reinforced_floor=True,
                    mud_bath_access=True,
                    pillow="glacier-foam",
                )
            )
            .returning(Guest)
        )
    species_rows = h_species.all()
    bram = h_bram.one()
    print("seeded species:", [row.code for row in species_rows])
    # => seeded species: ['savanna', 'forest', 'pygmy', 'mammoth']
    print(f"guest {bram.full_name}: email={bram.email} badge={bram.public_id}")
    # => guest Bram Pleistocene: email=bram.tundra@pleistocene.org badge=<UUIDv7>
    print(
        f"prefs: reinforced={bram.reinforced_floor}, "
        f"mud_bath={bram.mud_bath_access}, pillow={bram.pillow}"
    )
    # => prefs: reinforced=True, mud_bath=True, pillow=glacier-foam

    # Lookup works with any casing because LowerEmail transforms filter parameters too.
    looked_up = await pool.one(
        pgd.select(Guest).where(Guest.email == "BRAM.TUNDRA@PLEISTOCENE.ORG")
    )
    print(f"case-insensitive email hit: {looked_up.guest_id == bram.guest_id}")
    # => case-insensitive email hit: True
```
<!-- /dorm:code -->

**What just happened**

- `select(SpeciesType)` shows the seeded rows: `savanna`, `forest`, `pygmy`, `mammoth`. Analysts writing SQL see readable codes, and `species = 7` would be rejected by a real foreign key.
- `"  Bram.Tundra@Pleistocene.ORG "` was stored as `bram.tundra@pleistocene.org`. `LowerEmail` ran before binding.
- The same decorator runs on **query parameters** too: searching for `"BRAM.TUNDRA@PLEISTOCENE.ORG"` finds him.
- `public_id` came from PostgreSQL's built-in `uuidv7()`: time-ordered, so it's index-friendly, and safe to show publicly (the test suite masks it as `<UUIDv7>` because it changes on every run).
- `full_name` is a **virtual generated column** (native in PostgreSQL): computed on read, zero bytes on disk.
- `bram.reinforced_floor`, `bram.mud_bath_access`, and `bram.pillow` are real typed columns on `Guest` — queryable, constrainable, and indexable without unpacking JSON blobs.

## 3. Arrays and a partial index for the mud-spa search

Room 302 is closed for floor reinforcement. The `Room` table declares an unnamed **partial index** (`pgd.Index(cls.dormitory_id, cls.room_category_type_id, where=cls.out_of_service.is_false())`) that only covers rooms in service, plus a `TEXT[]` column of amenities:

<!-- dorm:schema Room -->
```python title="examples/schema/ · Room"
class Room(OpsTable):
    room_id: Col[int] = pgd.pk()
    dormitory_id: Col[int] = pgd.fk(Dormitory, on_delete=pgd.enums.OnDelete.CASCADE)
    number: Col[Code]
    floor: Col[pgd.Int2]
    room_category_type_id: Col[RoomCategory]
    max_weight_kg: Col[pgd.Int4] = pgd.col(default=6_000)
    max_guests: Col[pgd.Int2]
    amenities: Col[list[str]] = pgd.col(default_factory=list)
    out_of_service: Col[bool] = pgd.col(default=False)

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (
            pgd.Check(cls.max_weight_kg >= 500),
            pgd.Check(cls.max_guests.between(1, 8)),
            pgd.Unique(cls.dormitory_id, cls.number),
            pgd.Index(
                cls.dormitory_id, cls.room_category_type_id, where=cls.out_of_service.is_false()
            ),
        )
```
<!-- /dorm:schema -->

<!-- dorm:code column_types_and_ddl#query_arrays_and_partial_index -->
```python title="examples/column_types_and_ddl.py · query_arrays_and_partial_index" hl_lines="66 72 90"
async def query_arrays_and_partial_index(pool: pgd.Pool) -> None:
    dorm = await pool.one(
        pgd.insert(Dormitory)
        .values(
            Dormitory(
                code="LIS",
                name="The Elephant Dormitory — Lisbon",
                city="Lisbon",
                country="PT",
                timezone="Europe/Lisbon",
                city_tax=Decimal("4.50"),
                opened_on=date(2024, 5, 1),
            )
        )
        .returning(Dormitory)
    )
    rooms = await pool.all(
        pgd.insert_many(
            Room,
            [
                Room(
                    dormitory_id=dorm.dormitory_id,
                    number="301",
                    floor=3,
                    room_category_type_id=RoomCategory.PENTHOUSE,
                    max_weight_kg=9_500,
                    max_guests=4,
                    amenities=["reinforced_floor", "mud_spa", "river_view"],
                ),
                Room(
                    dormitory_id=dorm.dormitory_id,
                    number="302",
                    floor=3,
                    room_category_type_id=RoomCategory.PENTHOUSE,
                    max_weight_kg=9_500,
                    max_guests=4,
                    amenities=["reinforced_floor", "mud_spa"],
                    out_of_service=True,
                ),
                Room(
                    dormitory_id=dorm.dormitory_id,
                    number="101",
                    floor=1,
                    room_category_type_id=RoomCategory.BUNK,
                    max_weight_kg=2_000,
                    max_guests=2,
                    amenities=["peanut_bin"],
                ),
            ],
        ).returning(Room)
    )

    # Filter matches the partial index (`out_of_service IS FALSE`) + array containment (@>).
    open_penthouses = (
        pgd.select(Room)
        .where(
            (Room.dormitory_id == dorm.dormitory_id)
            & (Room.room_category_type_id == RoomCategory.PENTHOUSE)
            & Room.out_of_service.is_false()
            & Room.amenities.contains(["mud_spa"])
        )
        .order_by(Room.number.asc())
    )
    matches = await pool.all(open_penthouses)
    print("available mud-spa penthouses:", [r.number for r in matches])
    # => available mud-spa penthouses: ['301']

    partial_idx = next(i.name for i in Room.__pg_resolved_indexes__ if i.where_sql is not None)
    plan = await pool.explain(open_penthouses, pgd.ExplainOptions(disable_seqscan=True))
    plan.assert_uses_index(partial_idx)
    print(f"planner used partial index: {partial_idx in plan.summary()}")
    # => planner used partial index: True

    # Ephemeral UNLOGGED cache table skips WAL overhead for rebuildable availability lookups.
    async with pool.pipeline() as pipe:
        pipe.add(
            pgd.insert(RoomAvailability).values(
                RoomAvailability(
                    room_id=rooms[0].room_id,
                    available_on=date(2026, 7, 1),
                    is_available=True,
                )
            )
        )
        h_cached = pipe.add(
            pgd.select(RoomAvailability).where(RoomAvailability.room_id == rooms[0].room_id)
        )
    cached = h_cached.one()
    print(f"unlogged cache hit: available={cached.is_available}")
    # => unlogged cache hit: available=True
```
<!-- /dorm:code -->

**What just happened**

- `Room.amenities.contains(["mud_spa"])` compiles to PostgreSQL's array containment operator `@>`.
- `Room.out_of_service.is_false()` matches the partial index's `WHERE` clause, so the planner can use the small index that skips broken rooms.
- `pool.explain(..., pgd.ExplainOptions(disable_seqscan=True))` asks PostgreSQL for its plan, and `plan.assert_uses_index(...)` turns "is my index used?" into an assertion your tests can run.

> [!TIP]
> **🦛 Otis's basement: why integer lookup keys instead of PostgreSQL enums?**
>
> PostgreSQL has native `ENUM` types, but adding or renaming a value is a schema migration, and other tables can't hold extra columns about each value. A TypeTable is a plain table: it can carry descriptions or sort orders, it's joined like any other table, and pgdorm keeps it in sync with your `IntEnum` every time `create_all()` runs. TypeTable keys default to `INTEGER`; regular entity keys default to `BIGINT` identities.

## 4. Extension & custom PostgreSQL types (`pgd.CustomType`)

When your schema uses a PostgreSQL extension type (`citext`, `ltree`, `vector(384)`, or a custom `DOMAIN`), wrap the Python carrier type in `Annotated[..., pgd.CustomType(pg_type="<pg_type>")]`:

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#story04_custom_type -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · story04_custom_type"
type CaseInsensitiveEmail = Annotated[str, pgd.CustomType(pg_type="citext")]
type WingPath = Annotated[str, pgd.CustomType(pg_type="ltree")]


class DirectoryEntry(pgd.Table, schema="public"):
    directory_entry_id: pgd.Col[int] = pgd.pk()
    email: pgd.Col[CaseInsensitiveEmail] = pgd.col(unique=True)
    wing_path: pgd.Col[WingPath] = pgd.col()
```
<!-- /dorm:test-code -->

Pair custom extension types with `pgdm.CreateExtension(name="citext")` / `pgdm.CreateExtension(name="ltree")` in your migration so fresh databases install the extension before creating the table (see [Renovations Chapter 6 — Extensions](../migrations/06_advanced_pg_evolution.md)).

## What PostgreSQL actually received

<!-- dorm:wire column_types_and_ddl -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 37 statements in 7 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 29 statements pipelined ──
BEGIN;
SELECT pg_advisory_xact_lock(hashtext($1));
-- → 1 row
CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public;
CREATE SCHEMA IF NOT EXISTS core;
CREATE SCHEMA IF NOT EXISTS ops;
CREATE SCHEMA IF NOT EXISTS desk;
CREATE TABLE IF NOT EXISTS core.species_type (
  species_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk__species_type__vjlybv PRIMARY KEY (species_type_id),
  CONSTRAINT uq__species_type__code__gctsly UNIQUE (code)
);
INSERT INTO core.species_type (species_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (species_type_id) DO NOTHING;
-- → 4 affected
CREATE TABLE IF NOT EXISTS core.room_category_type (
  room_category_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk__room_category_type__isqnmx PRIMARY KEY (room_category_type_id),
  CONSTRAINT uq__room_category_type__code__wzwrdd UNIQUE (code)
);
INSERT INTO core.room_category_type (room_category_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (room_category_type_id) DO NOTHING;
-- → 4 affected
CREATE TABLE IF NOT EXISTS core.loyalty_tier_type (
  loyalty_tier_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk__loyalty_tier_type__moaweh PRIMARY KEY (loyalty_tier_type_id),
  CONSTRAINT uq__loyalty_tier_type__code__jharcz UNIQUE (code)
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

  CONSTRAINT pk__region__rjsydu PRIMARY KEY (region_id),
  CONSTRAINT uq__region__code__mkysho UNIQUE (code),
  CONSTRAINT fk__region__parent_region_id__region__czwvpl FOREIGN KEY (parent_region_id)
    REFERENCES core.region (region_id) ON DELETE SET NULL DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX IF NOT EXISTS ix__region__parent_region_id__oplurk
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

  CONSTRAINT pk__dormitory__urpuwo PRIMARY KEY (dormitory_id),
  CONSTRAINT uq__dormitory__code__ivjxbp UNIQUE (code),
  CONSTRAINT fk__dormitory__region_id__region__hemmic FOREIGN KEY (region_id)
    REFERENCES core.region (region_id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix__dormitory__region_id__injmsx
  ON core.dormitory (region_id)
  WHERE region_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS ops.room (
  room_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  number VARCHAR(8) NOT NULL,
  floor SMALLINT NOT NULL,
  room_category_type_id INTEGER NOT NULL,
  max_weight_kg INTEGER NOT NULL DEFAULT 6000,
  max_guests SMALLINT NOT NULL,
  amenities TEXT[] NOT NULL,
  out_of_service BOOLEAN NOT NULL DEFAULT false,

  CONSTRAINT pk__room__firfkj PRIMARY KEY (room_id),
  CONSTRAINT uq__room__dormitory_id__number__shlxfd UNIQUE (dormitory_id, number),
  CONSTRAINT fk__room__dormitory_id__dormitory__jwckua FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT fk__room__room_category_type_id__room_category_type__bychcy FOREIGN KEY (room_category_type_id)
    REFERENCES core.room_category_type (room_category_type_id) ON DELETE RESTRICT,
  CONSTRAINT ck__room__max_weight_kg_500__zbetsi CHECK (max_weight_kg >= 500),
  CONSTRAINT ck__room__max_guests_between_1_and_8__pudrvr CHECK (max_guests BETWEEN 1 AND 8)
);
CREATE INDEX IF NOT EXISTS ix__room__dormitory_id__room_category_type_id__cgjpzw
  ON ops.room (dormitory_id, room_category_type_id)
  WHERE out_of_service IS FALSE;
CREATE INDEX IF NOT EXISTS ix__room__room_category_type_id__hmmgga
  ON ops.room (room_category_type_id);
CREATE TABLE IF NOT EXISTS desk.guest (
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
  reinforced_floor BOOLEAN NOT NULL DEFAULT false,
  extra_peanuts BOOLEAN NOT NULL DEFAULT false,
  mud_bath_access BOOLEAN NOT NULL DEFAULT false,
  pillow TEXT,
  marketing_opt_in BOOLEAN NOT NULL DEFAULT false,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),

  CONSTRAINT pk__guest__wseerm PRIMARY KEY (guest_id),
  CONSTRAINT uq__guest__public_id__nrhxil UNIQUE (public_id),
  CONSTRAINT uq__guest__email__euqhjq UNIQUE (email),
  CONSTRAINT fk__guest__species_type_id__species_type__tfsdyn FOREIGN KEY (species_type_id)
    REFERENCES core.species_type (species_type_id) ON DELETE RESTRICT,
  CONSTRAINT fk__guest__loyalty_tier_type_id__loyalty_tier_type__gxlavu FOREIGN KEY (loyalty_tier_type_id)
    REFERENCES core.loyalty_tier_type (loyalty_tier_type_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS ix__guest__last_name__guest_id__hlopfa
  ON desk.guest (last_name, guest_id);
CREATE INDEX IF NOT EXISTS ix__guest__expr_c6518059__qfsnvx
  ON desk.guest USING gin ((lower(last_name)) gin_trgm_ops);
CREATE INDEX IF NOT EXISTS ix__guest__species_type_id__ebqgez
  ON desk.guest (species_type_id);
CREATE INDEX IF NOT EXISTS ix__guest__loyalty_tier_type_id__zklspg
  ON desk.guest (loyalty_tier_type_id);
COMMENT ON TABLE desk.guest IS 'Registered elephant guests across all dormitories.';
COMMENT ON COLUMN desk.guest.email IS 'Primary contact email for booking confirmations.';
CREATE UNLOGGED TABLE IF NOT EXISTS ops.room_availability (
  room_availability_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  room_id BIGINT NOT NULL,
  available_on DATE NOT NULL,
  is_available BOOLEAN NOT NULL DEFAULT true,

  CONSTRAINT pk__room_availability__puwgqy PRIMARY KEY (room_availability_id),
  CONSTRAINT fk__room_availability__room_id__room__bfprya FOREIGN KEY (room_id)
    REFERENCES ops.room (room_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix__room_availability__room_id__pehiqx
  ON ops.room_availability (room_id);
COMMIT;

-- ── round trip 2 · 2 statements pipelined ──
SELECT species_type_id, code
FROM core.species_type
ORDER BY species_type_id ASC;
-- → 4 rows
INSERT INTO desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at;
-- → 1 row

-- ── round trip 3 ──
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE email = $1;
-- → 1 row

-- ── round trip 4 ──
INSERT INTO core.dormitory (region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
RETURNING dormitory_id, region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on;
-- → 1 row

-- ── round trip 5 ──
INSERT INTO ops.room (dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8), ($9, $10, $11, $12, $13, $14, $15, $16), ($17, $18, $19, $20, $21, $22, $23, $24)
RETURNING room_id, dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service;
-- → 3 rows

-- ── round trip 6 ──
SELECT room_id, dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service
FROM ops.room
WHERE dormitory_id = $1 AND room_category_type_id = $2 AND out_of_service IS FALSE AND amenities @> $3
ORDER BY number ASC;
-- → 1 row

-- ── round trip 7 · 2 statements pipelined ──
INSERT INTO ops.room_availability (room_id, available_on, is_available)
VALUES ($1, $2, $3);
-- → 1 affected
SELECT room_availability_id, room_id, available_on, is_available
FROM ops.room_availability
WHERE room_id = $1;
-- → 1 row
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Generated and seeded lookup tables from Python enums
> - [x] Normalised values on the way in and out with a `TypeDecorator`
> - [x] Let PostgreSQL generate UUIDv7 badges and virtual columns
> - [x] Modeled guest preferences as typed, directly queryable columns on `Guest`
> - [x] Queried arrays and proved a partial index is used

> [!TIP]
> **🧪 Try it yourself**
>
> Change `Guest.email` lookup in `inspect_type_table_and_codecs` to `"  bram.tundra@pleistocene.org  "` with extra spaces and check how `LowerEmail.process_bind_param` trims and lowercases the bind parameter before PostgreSQL ever sees it.

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/codecs/test_codecs.py`](../../tests/integration/codecs/test_codecs.py) · [`tests/integration/features/pg18/test_pg18.py`](../../tests/integration/features/pg18/test_pg18.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

> [!NOTE]
> **Also in `pgdorm`:** Declare `ForeignKey(..., defer=pgd.enums.DeferMode.DEFERRED)` for cyclic/deferred constraints and typed `TsVector` columns for full-text search — see the [Models & Types Reference](../reference/models-and-types.md).

> [!NOTE]
> **📝 Sticky note from Management**
>
> *"Good night's work. Next week: GROUP bookings. Some families travel with eleven calves."*

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 3 · The 01:00 Herd](03_bulk_insert_and_upsert.md) | [Act II · Relational Modeling, Concurrency & Queues →](act2/index.md) |
<!-- /dorm:nav -->
