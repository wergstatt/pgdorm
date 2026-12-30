# Act I — The First Night

<!-- dorm:comic scene=lobby -->
> *Night 1. The spreadsheet is gone. The lobby is not empty.*
>
> **👩‍💻 Maya (worried):** Okay. Tables, rows, a guest list. How hard can it be?
>
> **🦣 Bram (happy):** HELLO! Is the top bunk free? It's always free for me!

**Friday 23:45 to Saturday 03:00.** Four chapters, one night, and by dawn the hostel runs on PostgreSQL. You'll create tables from Python classes, insert and read rows, update them without wiping anything by accident, load a whole herd in one statement, and teach the database which species exist.

## Tonight's shifts

<!-- dorm:chapters 1 -->
| Ch. | Shift | What you'll get | Superpowers |
| :---: | :--- | :--- | :--- |
| 1 | [First Check-In](../01_hello_dorm.md) | Insert a row and get the ID, UUIDv7, defaults and computed columns back in the same round trip. | `create_all()` `insert().returning()` `one_or_none()` |
| 2 | [Partial Updates & Guardrails](../02_patch_and_returning.md) | PATCH semantics that never wipe a column by accident, and a DELETE that refuses to delete everything. | `pgd.UNSET` `RETURNING OLD/NEW` `UnsafeDmlError` |
| 3 | [The 01:00 Herd](../03_bulk_insert_and_upsert.md) | Insert 3 or 3,000 rows with one SQL text, one prepared statement and one round trip. | `insert_many()` `UNNEST WITH ORDINALITY` `in_any() → = ANY($1)` |
| 4 | [A Mammoth at the Kiosk](../04_column_types_and_ddl.md) | Enums the database can enforce, typed codecs, UUIDv7 public IDs and PostgreSQL virtual columns. | `TypeTable` `TypeDecorator` `public_id()` |
<!-- /dorm:chapters -->

## The Act I schema

Rather than dumping a twenty-table enterprise diagram on Maya at midnight, Act I uses just the core tables from the shared [`examples/schema/__init__.py`](../../../examples/schema/__init__.py). Every example in the book imports from that one file, so you'll recognise these classes everywhere.

Three house rules make the schema boring in the best way:

- **Every table has a `<table_name>_id` primary key.** `guest_id`, `room_id`, `dormitory_id`. You never have to guess which `id` a join refers to, and pgdorm can write `JOIN … USING (guest_id)` for you.
- **Lookup values live in `TypeTable`s, never in strings.** `SpeciesType`, `RoomCategoryType` and `LoyaltyTierType` are real tables seeded from Python enums, and every reference to them is a foreign key.
- **Typed end to end.** Tables, constraints, defaults and indexes are all typed Python, compiled deterministically to PostgreSQL SQL.

<!-- dorm:schema SpeciesType, Dormitory, Room, Guest -->
<!-- /dorm:schema -->

pgdorm draws the same model as an entity-relationship diagram, straight from those classes (`pgd.to_svg_erd(*ACT1_TABLES)`, pure Python, no Graphviz):

<!-- dorm:erd act1 -->
<!-- /dorm:erd -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Prologue](../00_prologue.md) | [Chapter 1 · First Check-In →](../01_hello_dorm.md) |
<!-- /dorm:nav -->
