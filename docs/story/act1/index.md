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
| 2 | [Partial Updates & Guardrails](../02_patch_and_returning.md) | PATCH semantics that never wipe a column by accident, and a DELETE that refuses to delete everything. | `pg.UNSET` `RETURNING OLD/NEW` `UnsafeDmlError` |
| 3 | [The 01:00 Herd](../03_bulk_insert_and_upsert.md) | Insert 3 or 3,000 rows with one SQL text, one prepared statement and one round trip. | `insert_many()` `UNNEST WITH ORDINALITY` `in_any() → = ANY($1)` |
| 4 | [A Mammoth at the Kiosk](../04_column_types_and_ddl.md) | Enums the database can enforce, typed codecs, UUIDv7 public IDs and PostgreSQL virtual columns. | `TypeTable` `TypeDecorator` `public_id()` |
<!-- /dorm:chapters -->

## The Act I schema

Rather than dumping a twenty-table enterprise diagram on Maya at midnight, Act I uses just the core tables from the shared [`examples/schema/__init__.py`](../../../examples/schema/__init__.py). Every example in the book imports from that one file, so you'll recognise these classes everywhere.

Three house rules make the schema boring in the best way:

- **Every table has a `<table_name>_id` primary key.** `guest_id`, `room_id`, `dormitory_id`. You never have to guess which `id` a join refers to, and pgdorm can write `JOIN … USING (guest_id)` for you.
- **Lookup values live in `TypeTable`s, never in strings.** `SpeciesType`, `RoomCategoryType` and `LoyaltyTierType` are real tables seeded from Python enums, and every reference to them is a foreign key.
- **Typed end to end.** Tables, constraints, defaults and indexes are all typed Python, compiled to SQL by pgdorm's Rust compiler.

<!-- dorm:schema SpeciesType, Dormitory, Room, Guest -->
```python title="examples/schema/ · SpeciesType, Dormitory, Room, Guest"
class SpeciesType(pg.TypeTable, schema="core"):
    SAVANNA = 1
    FOREST = 2
    PYGMY = 3
    MAMMOTH = 4


class Dormitory(CoreTable):
    dormitory_id: Col[int] = pg.pk()
    region_id: Col[int | None] = pg.fk(Region, on_delete=pg.enums.OnDelete.SET_NULL, default=None)
    code: Col[Code] = pg.col(unique=True)
    name: Col[str]
    city: Col[str]
    country: Col[Country]
    timezone: Col[str]
    check_in: Col[time] = pg.col(default=time(15, 0))
    check_out: Col[time] = pg.col(default=time(11, 0))
    city_tax: Col[Money] = pg.col(default=Decimal("2.50"))
    opened_on: Col[date]


class Room(OpsTable):
    room_id: Col[int] = pg.pk()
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


class Guest(DeskTable, comment="Registered elephant guests across all dormitories."):
    guest_id: Col[int] = pg.pk()
    public_id: Col[UUID] = pg.public_id()
    email: Col[Email] = pg.col(
        unique=True, comment="Primary contact email for booking confirmations."
    )
    first_name: Col[str]
    last_name: Col[str]
    full_name: Col[str] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)
    species_type_id: Col[Species] = pg.col(default=Species.SAVANNA)
    phone: Col[str | None] = pg.col(default=None)
    country: Col[Country | None] = pg.col(default=None)
    birth_date: Col[date | None] = pg.col(default=None)
    loyalty_tier_type_id: Col[LoyaltyTier] = pg.col(default=LoyaltyTier.CALF)
    peanut_points: Col[int] = pg.col(default=0)
    reinforced_floor: Col[bool] = pg.col(default=False)
    extra_peanuts: Col[bool] = pg.col(default=False)
    mud_bath_access: Col[bool] = pg.col(default=False)
    pillow: Col[str | None] = pg.col(default=None)
    marketing_opt_in: Col[bool] = pg.col(default=False)
    created_at: Col[datetime] = pg.created_at()

    @classmethod
    def __generated__(cls) -> tuple[pg.Generated, ...]:
        return (pg.Generated(cls.full_name, cls.first_name.concat(" ").concat(cls.last_name)),)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.Index(cls.last_name, cls.guest_id),
            pg.Index(
                pg.Index.col(pg.func("lower", cls.last_name), opclass="gin_trgm_ops"),
                using=pg.enums.IndexMethod.GIN,
            ),
        )
```
<!-- /dorm:schema -->

pgdorm draws the same model as an entity-relationship diagram, straight from those classes (`pg.to_svg_erd(*ACT1_TABLES)`, pure Rust, no Graphviz):

<!-- dorm:erd act1 -->
[![Entity-relationship diagram of Act 1, generated by pg.to_svg_erd()](../../assets/erd/schema_act1.svg)](../../assets/erd/schema_act1.svg)
<!-- /dorm:erd -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Prologue](../00_prologue.md) | [Chapter 1 · First Check-In →](../01_hello_dorm.md) |
<!-- /dorm:nav -->
