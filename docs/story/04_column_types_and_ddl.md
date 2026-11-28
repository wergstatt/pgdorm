# Act I · Chapter 4 — Species, UUIDv7, Virtual Columns & JSONB

Night 4: **Manny Pleistocene** — an eight-ton woolly mammoth — checks in using `"  Manny.Tundra@Pleistocene.ORG "` on the kiosk tablet, requests a glacier-foam pillow and a hay-and-apples diet, and needs a third-floor mud-spa penthouse that isn't currently out of service.

Instead of scattering `.strip().lower()`, `json.loads()`, and string-formatting helpers across twelve service files, Maya lets `pgdorm` and PostgreSQL 18 enforce every invariant right at the schema boundary.

## The Schema Primitives at Work

{{schema: LowerEmail, StayPreferences, Room, Guest}}

## Seeded `TypeTable`, `TypeDecorator`, UUIDv7 & Typed `Jsonb[T]`

- `SpeciesType` seeds `(1, 'savanna')` … `(4, 'mammoth')` automatically.
- `LowerEmail` (`pg.TypeDecorator[str, str]`) normalizes addresses both on **insert/update** and inside **`.where(Guest.email == ...)`** filters.
- `public_id` uses PostgreSQL 18's native `DEFAULT uuidv7()` (time-ordered, URL-safe, index-friendly).
- `full_name` is a PostgreSQL 18 **`VIRTUAL` generated column** — computed on read, zero bytes on disk.
- `preferences: Col[pg.Jsonb[StayPreferences]]` serializes and hydrates a frozen slotted dataclass automatically.

{{code: column_types_and_ddl#inspect_type_table_and_codecs}}

## Array Containment (`@>`) & Partial Indexes

Room 302 is closed for floor reinforcement (`out_of_service=True`). Because `Room` declares a partial index `pg.Index(dormitory_id, category, name="idx_room_available_by_category", where="out_of_service IS FALSE")`, querying available mud-spa penthouses hits the tiny partial index directly — verified live with `pool.explain(..., disable_seqscan=True)`:

{{code: column_types_and_ddl#query_arrays_and_partial_index}}

!!! note "Deep Dive"
    See `tests/codecs/README.md` and `tests/features/pg18/README.md` for exhaustive binary wire codec boundaries (arbitrary-precision `NUMERIC`, ranges, `TypeDecorator`, and PG 18 features).
