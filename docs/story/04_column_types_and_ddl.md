# Chapter 4 — A Mammoth at the Kiosk

<!-- dorm:hero -->
<!-- /dorm:hero -->

<!-- dorm:comic scene=lobby -->
> *02:30. The kiosk screen has a trunk print on it.*
>
> **🦣 Manny (happy):** Email: `  Manny.Tundra@Pleistocene.ORG `. Species: mammoth. Pillow: glacier foam. Diet: hay, and apples on Sundays!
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
<!-- /dorm:schema -->

`LowerEmail` is a **TypeDecorator**: a tiny class that transforms values on their way into and out of PostgreSQL. `StayPreferences` is a frozen dataclass that pgdorm stores as typed `JSONB`.

## 2. Check Manny in, messy input and all

<!-- dorm:code column_types_and_ddl#inspect_type_table_and_codecs -->
<!-- /dorm:code -->

**What just happened**

- `select(SpeciesType)` shows the seeded rows: `savanna`, `forest`, `pygmy`, `mammoth`. Analysts writing SQL see readable codes, and `species = 7` would be rejected by a real foreign key.
- `"  Manny.Tundra@Pleistocene.ORG "` was stored as `manny.tundra@pleistocene.org`. `LowerEmail` ran before binding.
- The same decorator runs on **query parameters** too: searching for `"MANNY.TUNDRA@PLEISTOCENE.ORG"` finds him.
- `public_id` came from PostgreSQL 18's built-in `uuidv7()`: time-ordered, so it's index-friendly, and safe to show publicly (the test suite masks it as `<UUIDv7>` because it changes on every run).
- `full_name` is a **virtual generated column** (new in PostgreSQL 18): computed on read, zero bytes on disk.
- `manny.preferences` is a real `StayPreferences` object, so `manny.preferences.dietary` is a tuple, not a JSON string.

## 3. Arrays and a partial index for the mud-spa search

Room 302 is closed for floor reinforcement. The `Room` table declares a **partial index**, `idx_room_available_by_category`, that only covers rooms in service, plus a `TEXT[]` column of amenities:

<!-- dorm:schema Room -->
<!-- /dorm:schema -->

<!-- dorm:code column_types_and_ddl#query_arrays_and_partial_index -->
<!-- /dorm:code -->

**What just happened**

- `Room.amenities.contains(["mud_spa"])` compiles to PostgreSQL's array containment operator `@>`.
- `Room.out_of_service.is_false()` matches the partial index's `WHERE` clause, so the planner can use the small index that skips broken rooms.
- `pool.explain(..., disable_seqscan=True)` asks PostgreSQL for its plan, and `plan.assert_uses_index(...)` turns "is my index used?" into an assertion your tests can run.

> [!TIP]
> **🦀 Ferris' basement: why integer lookup keys instead of PostgreSQL enums?**
>
> PostgreSQL has native `ENUM` types, but adding or renaming a value is a schema migration, and other tables can't hold extra columns about each value. A TypeTable is a plain table: it can carry descriptions or sort orders, it's joined like any other table, and pgdorm keeps it in sync with your `IntEnum` every time `create_all()` runs. TypeTable keys default to `INTEGER`; regular entity keys default to `BIGINT` identities.

## What PostgreSQL actually received

<!-- dorm:wire column_types_and_ddl -->
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Generated and seeded lookup tables from Python enums
> - [x] Normalised values on the way in and out with a `TypeDecorator`
> - [x] Let PostgreSQL 18 generate UUIDv7 badges and virtual columns
> - [x] Stored typed preferences in `JSONB` and read them back as dataclasses
> - [x] Queried arrays and proved a partial index is used

> [!TIP]
> **🧪 Try it yourself**
>
> Add `pillow="cloud"` to Manny's `StayPreferences` and a new boolean field `snores: bool = False` to the dataclass in `examples/schema.py`. Does the stored JSON change for guests created before the field existed?

<!-- dorm:dives -->
<!-- /dorm:dives -->

> [!NOTE]
> **📝 Sticky note from Management**
>
> *"Good night's work. Next week: GROUP bookings. Some families travel with eleven calves."*

<!-- dorm:nav -->
<!-- /dorm:nav -->
