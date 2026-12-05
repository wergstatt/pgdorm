# Chapter 4 — A Mammoth at the Kiosk

<!-- dorm:hero -->
**Foundation · Chapter 4** · 🕛 Night 1 · 02:30 · ⏱ 10 min read · 🥜🥜◌◌◌

`TypeTable` · `TypeDecorator` · `uuidv7()` · `VIRTUAL columns` · `Jsonb[T]` · `partial indexes`

▶ Run it yourself: [`examples/155_column_types_and_ddl.py`](../../examples/155_column_types_and_ddl.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=lobby -->
> *02:30. The kiosk screen has a trunk print on it.*
>
> **🦣 Bram (happy):** Email: `  Bram.Tundra@Pleistocene.ORG `. Species: mammoth. Pillow: glacier foam. Diet: hay, and apples on Sundays!
>
> **🐼 Panda (smug):** Store it all as text. Species `"mamoth"`, a JSON string for the pillow, and we'll `.lower()` the email… somewhere.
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
> **🐼 The Panda's plan**
>
> Free-text `species`, `email.strip().lower()` sprinkled across twelve files, and `json.loads(guest["preferences"])` wherever someone remembers. The first missed `.lower()` creates a duplicate account. The first `"Savannah"` breaks every report grouped by species.

## 1. Lookup tables the database enforces

![A Python IntEnum, the seeded species_type lookup table and the guest foreign key that references it](../assets/art/diagrams/type-table.svg)

A **TypeTable** is a small lookup table generated from a Python `IntEnum`. `create_all()` seeds it with the enum's values, and every column that uses the enum becomes a foreign key to it:

<!-- dorm:schema LowerEmail, StayPreferences -->
```python title="examples/schema/ · LowerEmail, StayPreferences"
class LowerEmail(pg.TypeDecorator[str, str]):
    """Normalize guest email addresses to lowercase before binding and on hydration."""

    impl = "text"

    def process_bind_param(self, value: str) -> str:
        return value.strip().lower()

    def process_result_value(self, value: str) -> str:
        return value.lower()


@dataclass(frozen=True, kw_only=True, slots=True)
class StayPreferences:
    reinforced_floor: bool = False
    extra_peanuts: bool = False
    mud_bath_access: bool = False
    pillow: str | None = None
    dietary: tuple[str, ...] = ()
```
<!-- /dorm:schema -->

`LowerEmail` is a **TypeDecorator**: a tiny class that transforms values on their way into and out of PostgreSQL. `StayPreferences` is a frozen dataclass that pgdorm stores as typed `JSONB`.

## 2. Check Bram in, messy input and all

<!-- dorm:code column_types_and_ddl#inspect_type_table_and_codecs -->
```python title="examples/155_column_types_and_ddl.py · inspect_type_table_and_codecs" hl_lines="5 29 34 39"
async def inspect_type_table_and_codecs(pool: pg.Pool) -> None:
    # create_all seeds every TypeTable idempotently so SQL users see codes, not bare ints.
    species_rows = await pool.all(pg.select(SpeciesType).order_by(SpeciesType.pk.asc()))
    print("seeded species:", [row.code for row in species_rows])
    # => seeded species: ['savanna', 'forest', 'pygmy', 'mammoth']

    # LowerEmail TypeDecorator normalizes mixed-case addresses on bind & read; PostgreSQL fills
    # in UUIDv7 public_id, virtual full_name, and stores typed StayPreferences in JSONB.
    bram = await pool.one(
        pg.insert(Guest)
        .values(
            Guest(
                email="  Bram.Tundra@Pleistocene.ORG ",
                first_name="Bram",
                last_name="Pleistocene",
                species_type_id=Species.MAMMOTH,
                birth_date=date(1998, 12, 1),
                preferences=StayPreferences(
                    reinforced_floor=True,
                    mud_bath_access=True,
                    pillow="glacier-foam",
                    dietary=("hay", "apples"),
                ),
            )
        )
        .returning(Guest)
    )
    print(f"guest {bram.full_name}: email={bram.email} badge={bram.public_id}")
    # => guest Bram Pleistocene: email=bram.tundra@pleistocene.org badge=<UUIDv7>
    print(
        f"prefs: reinforced={bram.preferences.reinforced_floor}, "
        f"pillow={bram.preferences.pillow}, dietary={bram.preferences.dietary}"
    )
    # => prefs: reinforced=True, pillow=glacier-foam, dietary=('hay', 'apples')

    # Lookup works with any casing because LowerEmail transforms filter parameters too.
    looked_up = await pool.one(pg.select(Guest).where(Guest.email == "BRAM.TUNDRA@PLEISTOCENE.ORG"))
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
- `bram.preferences` is a real `StayPreferences` object, so `bram.preferences.dietary` is a tuple, not a JSON string.

## 3. Arrays and a partial index for the mud-spa search

Room 302 is closed for floor reinforcement. The `Room` table declares a **partial index**, `idx_room_available_by_category`, that only covers rooms in service, plus a `TEXT[]` column of amenities:

<!-- dorm:schema Room -->
```python title="examples/schema/ · Room"
class Room(HousekeepingTable):
    room_id: Col[int] = pg.pk(default=pg.identity())
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    number: Col[Code]
    floor: Col[pg.Int2]
    room_category_type_id: Col[RoomCategory]
    max_weight_kg: Col[pg.Int4] = pg.col(default=6_000)
    max_guests: Col[pg.Int2]
    amenities: Col[list[str]] = pg.col(default_factory=list)
    out_of_service: Col[bool] = pg.col(default=False)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.Check(cls.max_weight_kg >= 500),
            pg.Check(cls.max_guests.between(1, 8)),
            pg.Unique(cls.dormitory_id, cls.number),
            pg.Index(
                cls.dormitory_id, cls.room_category_type_id, where=cls.out_of_service.is_false()
            ),
        )
```
<!-- /dorm:schema -->

<!-- dorm:code column_types_and_ddl#query_arrays_and_partial_index -->
```python title="examples/155_column_types_and_ddl.py · query_arrays_and_partial_index" hl_lines="66 72"
async def query_arrays_and_partial_index(pool: pg.Pool) -> None:
    dorm = await pool.one(
        pg.insert(Dormitory)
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
    await pool.execute(
        pg.insert_many(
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
        )
    )

    # Filter matches the partial index (`out_of_service IS FALSE`) + array containment (@>).
    open_penthouses = (
        pg.select(Room)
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
    plan = await pool.explain(open_penthouses, disable_seqscan=True)
    plan.assert_uses_index(partial_idx)
    print(f"planner used partial index: {partial_idx in plan.summary()}")
    # => planner used partial index: True
```
<!-- /dorm:code -->

**What just happened**

- `Room.amenities.contains(["mud_spa"])` compiles to PostgreSQL's array containment operator `@>`.
- `Room.out_of_service.is_false()` matches the partial index's `WHERE` clause, so the planner can use the small index that skips broken rooms.
- `pool.explain(..., disable_seqscan=True)` asks PostgreSQL for its plan, and `plan.assert_uses_index(...)` turns "is my index used?" into an assertion your tests can run.

> [!TIP]
> **🦀 Ferris' basement: why integer lookup keys instead of PostgreSQL enums?**
>
> PostgreSQL has native `ENUM` types, but adding or renaming a value is a schema migration, and other tables can't hold extra columns about each value. A TypeTable is a plain table: it can carry descriptions or sort orders, it's joined like any other table, and pgdorm keeps it in sync with your `IntEnum` every time `create_all()` runs. TypeTable keys default to `INTEGER`; regular entity keys default to `BIGINT` identities.

## 3. Extension & custom PostgreSQL types (`pg.CustomType`)

When your schema uses a PostgreSQL extension type (`citext`, `ltree`, `vector(384)`, or a custom `DOMAIN`), wrap the Python carrier type in `Annotated[..., pg.CustomType(pg_type="<pg_type>")]`. Here `DirectoryEntry` is a standalone custom-type side example (not part of the core Dormitory schema):

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#story04_custom_type -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · story04_custom_type"
type CaseInsensitiveEmail = Annotated[str, pg.CustomType(pg_type="citext")]
type WingPath = Annotated[str, pg.CustomType(pg_type="ltree")]


class DirectoryEntry(pg.Table, schema="public"):
    directory_entry_id: pg.Col[int] = pg.pk(default=pg.identity())
    email: pg.Col[CaseInsensitiveEmail] = pg.col(unique=True)
    wing_path: pg.Col[WingPath] = pg.col()
```
<!-- /dorm:test-code -->

Pair custom extension types with `pgm.CreateExtension(name="citext")` / `pgm.CreateExtension(name="ltree")` in your migration so fresh databases install the extension before creating the table (see [Renovations Chapter 6 — Extensions](../migrations/06_advanced_pg_evolution.md)).

## What PostgreSQL actually received

<!-- dorm:wire column_types_and_ddl -->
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
SELECT species_type_id, code
FROM core.species_type
ORDER BY species_type_id ASC;
-- → 4 rows

-- ── round trip 3 ──
INSERT INTO front_desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in, created_at;
-- → 1 row

-- ── round trip 4 ──
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in, created_at
FROM front_desk.guest
WHERE email = $1;
-- → 1 row

-- ── round trip 5 ──
INSERT INTO core.dormitory (region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
RETURNING dormitory_id, region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on;
-- → 1 row

-- ── round trip 6 ──
INSERT INTO housekeeping.room (dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8), ($9, $10, $11, $12, $13, $14, $15, $16), ($17, $18, $19, $20, $21, $22, $23, $24);
-- → 3 affected

-- ── round trip 7 ──
SELECT room_id, dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service
FROM housekeeping.room
WHERE dormitory_id = $1 AND room_category_type_id = $2 AND out_of_service IS FALSE AND amenities @> $3
ORDER BY number ASC;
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
> - [x] Stored typed preferences in `JSONB` and read them back as dataclasses
> - [x] Queried arrays and proved a partial index is used

> [!TIP]
> **🧪 Try it yourself**
>
> Add `pillow="cloud"` to Bram's `StayPreferences` and a new boolean field `snores: bool = False` to the dataclass in `examples/schema/__init__.py`. Does the stored JSON change for guests created before the field existed?

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/codecs/test_codecs.py`](../../tests/integration/codecs/test_codecs.py) · [`tests/integration/features/pg18/test_pg18.py`](../../tests/integration/features/pg18/test_pg18.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

> [!NOTE]
> **Also in `pgdorm`:** Declare `ForeignKey(deferrable=True, initially_deferred=True)` for cyclic/deferred constraints and typed `TsVector` / `JsonPath` columns for full-text and JSONB search — see the [Models & Types Reference](../reference/models-and-types.md).

> [!NOTE]
> **📝 Sticky note from Management**
>
> *"Good night's work. Next week: GROUP bookings. Some families travel with eleven calves."*

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 3 · The 01:00 Herd](03_bulk_insert_and_upsert.md) | [Path 1 · Schema Evolution & Migrations →](../migrations/index.md) |
<!-- /dorm:nav -->
