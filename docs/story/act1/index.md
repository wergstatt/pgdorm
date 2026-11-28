# Act I — The First Night

<!-- dorm:comic scene=lobby -->
> *Night 1. The spreadsheet is gone. The lobby is not empty.*
>
> **👩‍💻 Maya (worried):** Okay. Tables, rows, a guest list. How hard can it be?
>
> **🦣 Manny (happy):** HELLO! Is the top bunk free? It's always free for me!

**Friday 23:45 to Saturday 03:00.** Four chapters, one night, and by dawn the hostel runs on PostgreSQL. You'll create tables from Python classes, insert and read rows, update them without wiping anything by accident, load a whole herd in one statement, and teach the database which species exist.

## Tonight's shifts

<!-- dorm:chapters 1 -->
<!-- /dorm:chapters -->

## The Act I schema

Rather than dumping a twenty-table enterprise diagram on Maya at midnight, Act I uses just the core tables from the shared [`examples/schema.py`](../../../examples/schema.py). Every example in the book imports from that one file, so you'll recognise these classes everywhere.

Three house rules make the schema boring in the best way:

- **Every table has a `<table_name>_id` primary key.** `guest_id`, `room_id`, `dormitory_id`. You never have to guess which `id` a join refers to, and pgdorm can write `JOIN … USING (guest_id)` for you.
- **Lookup values live in `TypeTable`s, never in strings.** `SpeciesType`, `RoomCategoryType` and `LoyaltyTierType` are real tables seeded from Python enums, and every reference to them is a foreign key.
- **No raw SQL.** Tables, constraints, defaults and indexes are all typed Python, compiled to SQL by pgdorm's Rust compiler.

<!-- dorm:schema SpeciesType, Dormitory, Room, Guest -->
<!-- /dorm:schema -->

pgdorm draws the same model as an entity-relationship diagram, straight from those classes (`pg.to_svg_erd(*ACT1_TABLES)`, pure Rust, no Graphviz):

<!-- dorm:erd act1 -->
<!-- /dorm:erd -->

<!-- dorm:nav -->
<!-- /dorm:nav -->
