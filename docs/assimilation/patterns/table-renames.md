# Pattern 6 — Renaming Concatenated Table Names

[← Assimilation hub](../index.md) · **Live test fixture:** [`cases/07_concatenated_table_names/`](../../../tests/integration/migrations/onboarding/cases/07_concatenated_table_names/schema.sql)

Some frameworks derive a table name by lowercasing the model class and dropping the word boundaries. Peewee is the best-known case: `class RoomAmenity` becomes the table `roomamenity`, and `ShippingAddress` becomes `frontdesknote`. `pgdorm` derives the table name from the class name instead (`RoomAmenity` ↔ `room_amenity`), so a scaffold taken as-is gives you classes called `Ordertag` and `Shippingaddress`.

`pgdorm` cannot guess where the words were: `roomamenity` could just as well be `orderta_g`. The scaffold therefore keeps the name it finds, and **you name the target once, in the `AdoptionMap`**. Everything else follows from that one edit.

## What this pattern demonstrates

- **One edit per table**: set `TableMapping(target="room_amenity", ...)` for each concatenated source table. For a renamed lookup table, rename its primary-key column along with it (`columns={"id": "room_category_type_id"}`), because a table's own key is always `<table_name>_id`.
- **Scaffold again with your map**: `pgm.scaffold_from_db(pool, adoption=my_map, ...)` emits the matching classes (`RoomAmenity`, `ShippingAddress`, `RoomCategoryType`) and keeps your targets in its `ADOPTION_MAP`.
- **Renames are plain `ALTER TABLE ... RENAME TO`**: they run in the transactional phase with the rest of the assimilation, rewrite no data, and keep every foreign key, index, and sequence attached. Existing index names such as `roomamenity_order_id` are left as they are.
- **Re-plan is empty afterwards**: the live fixture checks for drift and re-plans after the cutover, so the renamed schema and the models agree exactly.

> [!TIP]
> Applications that still talk to the old table names (a Peewee app running next to `pgdorm` during the cutover) break at the moment of the rename. Rename in the same deployment that switches those code paths over, or keep the old names until then — leaving `target` equal to the source name is always valid; only the class name looks unusual.

## Before & After — Table-by-Table Comparison

<!-- dorm:assimilation-case cases/07_concatenated_table_names compare -->
<div class="dorm-compare" markdown="1">
<div class="dorm-compare__head" aria-hidden="true">
<div class="dorm-compare__col-head dorm-compare__col-head--before">Before · Pure SQL DDL</div>
<div class="dorm-compare__col-head dorm-compare__col-head--after">After · pgdorm (scaffolded)</div>
</div>

<div class="dorm-compare__row" markdown="1">
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>roomcategory</code> → <code>room_category_type</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--ok">TypeTable + IntEnum</span><span class="dorm-pill dorm-pill--primary">id → room_category_type_id</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · Pure SQL DDL</div>

```sql
CREATE TABLE roomcategory (
    id SERIAL NOT NULL PRIMARY KEY,
    code VARCHAR(32) NOT NULL UNIQUE
);
```

</div>
<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">After · pgdorm (scaffolded)</div>

```python
class RoomCategoryType(pg.TypeTable, schema='public'):
    BUNK = 1
    POD = 2
    CANCELLED = 3
```

</div>
</div>

<div class="dorm-compare__row" markdown="1">
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>amenity</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--ok">SERIAL → IDENTITY</span><span class="dorm-pill dorm-pill--primary">id → amenity_id</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · Pure SQL DDL</div>

```sql
CREATE TABLE amenity (
    id SERIAL NOT NULL PRIMARY KEY,
    name VARCHAR(64) NOT NULL UNIQUE
);
```

</div>
<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">After · pgdorm (scaffolded)</div>

```python
class Amenity(pg.Table, schema='public'):
    amenity_id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
    name: pg.Col[str] = pg.col(max_len=64, unique=True)
```

</div>
</div>

<div class="dorm-compare__row" markdown="1">
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>dormitory</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--ok">SERIAL → IDENTITY</span><span class="dorm-pill dorm-pill--primary">id → dormitory_id</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · Pure SQL DDL</div>

```sql
CREATE TABLE dormitory (
    id SERIAL NOT NULL PRIMARY KEY,
    email VARCHAR(120) NOT NULL UNIQUE
);
```

</div>
<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">After · pgdorm (scaffolded)</div>

```python
class Dormitory(pg.Table, schema='public'):
    dormitory_id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
    email: pg.Col[str] = pg.col(max_len=120, unique=True)
```

</div>
</div>

<div class="dorm-compare__row" markdown="1">
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>frontdesknote</code> → <code>front_desk_note</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--ok">SERIAL → IDENTITY</span><span class="dorm-pill dorm-pill--primary">id → front_desk_note_id</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · Pure SQL DDL</div>

```sql
CREATE TABLE frontdesknote (
    id SERIAL NOT NULL PRIMARY KEY,
    dormitory_id INTEGER NOT NULL REFERENCES dormitory(id) ON DELETE CASCADE,
    city VARCHAR(80) NOT NULL
);

CREATE INDEX frontdesknote_dormitory_id ON frontdesknote (dormitory_id);
```

</div>
<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">After · pgdorm (scaffolded)</div>

```python
class FrontDeskNote(pg.Table, schema='public'):
    front_desk_note_id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
    dormitory_id: pg.Col[pg.Int4] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    city: pg.Col[str] = pg.col(max_len=80)
```

</div>
</div>

<div class="dorm-compare__row" markdown="1">
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>room</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--ok">SERIAL → IDENTITY</span><span class="dorm-pill dorm-pill--primary">category_id → room_category_type_id</span><span class="dorm-pill dorm-pill--primary">id → room_id</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · Pure SQL DDL</div>

```sql
CREATE TABLE room (
    id SERIAL NOT NULL PRIMARY KEY,
    dormitory_id INTEGER NOT NULL REFERENCES dormitory(id) ON DELETE CASCADE,
    category_id INTEGER NOT NULL REFERENCES roomcategory(id)
);

CREATE INDEX room_dormitory_id ON room (dormitory_id);

CREATE INDEX room_category_id ON room (category_id);
```

</div>
<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">After · pgdorm (scaffolded)</div>

```python
class Room(pg.Table, schema='public'):
    room_id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
    dormitory_id: pg.Col[pg.Int4] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    room_category_type_id: pg.Col[RoomCategoryType] = pg.fk(RoomCategoryType, on_delete=pg.enums.OnDelete.NO_ACTION)
```

</div>
</div>

<div class="dorm-compare__row" markdown="1">
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>roomamenity</code> → <code>room_amenity</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--primary">+ room_amenity_id IDENTITY</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · Pure SQL DDL</div>

```sql
CREATE TABLE roomamenity (
    room_id INTEGER NOT NULL REFERENCES room(id) ON DELETE CASCADE,
    amenity_id INTEGER NOT NULL REFERENCES amenity(id) ON DELETE CASCADE,
    PRIMARY KEY (room_id, amenity_id)
);

CREATE INDEX roomamenity_room_id ON roomamenity (room_id);

CREATE INDEX roomamenity_amenity_id ON roomamenity (amenity_id);
```

</div>
<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">After · pgdorm (scaffolded)</div>

```python
class RoomAmenity(pg.Table, schema='public'):
    room_amenity_id: pg.Col[int] = pg.pk(default=pg.identity())
    room_id: pg.Col[pg.Int4] = pg.fk(Room, on_delete=pg.enums.OnDelete.CASCADE)
    amenity_id: pg.Col[pg.Int4] = pg.fk(Amenity, on_delete=pg.enums.OnDelete.CASCADE)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.Unique(cls.room_id, cls.amenity_id),
        )
```

</div>
</div>

</div>

<details class="contender" data-label="Complete app/models.py (with ADOPTION_MAP & APP)" markdown="1">
<summary>Complete app/models.py (with ADOPTION_MAP & APP)</summary>

```python title="Generated by pgdorm scaffold · tests/integration/migrations/onboarding/cases/07_concatenated_table_names/__captured__/scaffold.py.txt"
import pgdorm as pg
import pgdorm.migrate as pgm


class RoomCategoryType(pg.TypeTable, schema='public'):
    BUNK = 1
    POD = 2
    CANCELLED = 3


class Amenity(pg.Table, schema='public'):
    amenity_id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
    name: pg.Col[str] = pg.col(max_len=64, unique=True)


class Dormitory(pg.Table, schema='public'):
    dormitory_id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
    email: pg.Col[str] = pg.col(max_len=120, unique=True)


class FrontDeskNote(pg.Table, schema='public'):
    front_desk_note_id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
    dormitory_id: pg.Col[pg.Int4] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    city: pg.Col[str] = pg.col(max_len=80)


class Room(pg.Table, schema='public'):
    room_id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
    dormitory_id: pg.Col[pg.Int4] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    room_category_type_id: pg.Col[RoomCategoryType] = pg.fk(RoomCategoryType, on_delete=pg.enums.OnDelete.NO_ACTION)


class RoomAmenity(pg.Table, schema='public'):
    room_amenity_id: pg.Col[int] = pg.pk(default=pg.identity())
    room_id: pg.Col[pg.Int4] = pg.fk(Room, on_delete=pg.enums.OnDelete.CASCADE)
    amenity_id: pg.Col[pg.Int4] = pg.fk(Amenity, on_delete=pg.enums.OnDelete.CASCADE)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.Unique(cls.room_id, cls.amenity_id),
        )


ADOPTION_MAP = pgm.AdoptionMap(
    tables={
        'amenity': pgm.TableMapping(target='amenity', columns={'id': 'amenity_id'}, pk_strategy=pgm.enums.PkStrategy.RENAME, migrate_serial_to_identity=True),
        'dormitory': pgm.TableMapping(target='dormitory', columns={'id': 'dormitory_id'}, pk_strategy=pgm.enums.PkStrategy.RENAME, migrate_serial_to_identity=True),
        'frontdesknote': pgm.TableMapping(target='front_desk_note', columns={'id': 'front_desk_note_id'}, pk_strategy=pgm.enums.PkStrategy.RENAME, migrate_serial_to_identity=True),
        'room': pgm.TableMapping(target='room', columns={'category_id': 'room_category_type_id', 'id': 'room_id'}, pk_strategy=pgm.enums.PkStrategy.RENAME, migrate_serial_to_identity=True),
        'roomamenity': pgm.TableMapping(target='room_amenity', pk_strategy=pgm.enums.PkStrategy.ADD_SURROGATE),
        'roomcategory': pgm.TableMapping(target='room_category_type', columns={'id': 'room_category_type_id'}, as_type_table=True, pk_strategy=pgm.enums.PkStrategy.RENAME),
    },
)


APP = pgm.MigrationApp(tables=(RoomCategoryType, Amenity, Dormitory, FrontDeskNote, Room, RoomAmenity))
```

</details>

<details class="contender" data-label="PostgreSQL DDL (schema.sql)" markdown="1">
<summary>PostgreSQL DDL (schema.sql)</summary>

```sql title="tests/integration/migrations/onboarding/cases/07_concatenated_table_names/schema.sql"
CREATE TABLE roomcategory (
    id SERIAL NOT NULL PRIMARY KEY,
    code VARCHAR(32) NOT NULL UNIQUE
);

CREATE TABLE dormitory (
    id SERIAL NOT NULL PRIMARY KEY,
    email VARCHAR(120) NOT NULL UNIQUE
);

CREATE TABLE frontdesknote (
    id SERIAL NOT NULL PRIMARY KEY,
    dormitory_id INTEGER NOT NULL REFERENCES dormitory(id) ON DELETE CASCADE,
    city VARCHAR(80) NOT NULL
);
CREATE INDEX frontdesknote_dormitory_id ON frontdesknote (dormitory_id);

CREATE TABLE amenity (
    id SERIAL NOT NULL PRIMARY KEY,
    name VARCHAR(64) NOT NULL UNIQUE
);

CREATE TABLE room (
    id SERIAL NOT NULL PRIMARY KEY,
    dormitory_id INTEGER NOT NULL REFERENCES dormitory(id) ON DELETE CASCADE,
    category_id INTEGER NOT NULL REFERENCES roomcategory(id)
);
CREATE INDEX room_dormitory_id ON room (dormitory_id);
CREATE INDEX room_category_id ON room (category_id);

CREATE TABLE roomamenity (
    room_id INTEGER NOT NULL REFERENCES room(id) ON DELETE CASCADE,
    amenity_id INTEGER NOT NULL REFERENCES amenity(id) ON DELETE CASCADE,
    PRIMARY KEY (room_id, amenity_id)
);
CREATE INDEX roomamenity_room_id ON roomamenity (room_id);
CREATE INDEX roomamenity_amenity_id ON roomamenity (amenity_id);
```

</details>

<details class="contender" data-label="Live Seed Data (seed.sql)" markdown="1">
<summary>Live Seed Data (seed.sql)</summary>

```sql title="tests/integration/migrations/onboarding/cases/07_concatenated_table_names/seed.sql"
INSERT INTO roomcategory (id, code) VALUES (1, 'bunk'), (2, 'pod'), (3, 'cancelled');
INSERT INTO dormitory (email) VALUES ('gus@example.com');
INSERT INTO frontdesknote (dormitory_id, city) VALUES (1, 'Leipzig');
INSERT INTO amenity (name) VALUES ('sync');
INSERT INTO room (dormitory_id, category_id) VALUES (1, 2);
INSERT INTO roomamenity (room_id, amenity_id) VALUES (1, 1);
```

</details>
<!-- /dorm:assimilation-case -->

## Live Audit Report

<!-- dorm:assimilation-case cases/07_concatenated_table_names audit -->
<div class="dorm-audit">
<div class="dorm-audit__head">
<div><span class="dorm-pill dorm-pill--ok">migratable · exit 0</span></div>
<div class="dorm-audit__summary"><span class="dorm-pill dorm-pill--primary">6 migration</span><span class="dorm-pill dorm-pill--warn">3 unmanaged</span><span class="dorm-pill dorm-pill--muted">8 info</span></div>
</div>
<ul class="dorm-audit__list">
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_NAME_MISMATCH</span></div><span class="dorm-audit__target">amenity · id</span></div><div class="dorm-audit__detail">Table &#x27;amenity&#x27; PK is &#x27;id&#x27; instead of &#x27;amenity_id&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_NAME_MISMATCH</span></div><span class="dorm-audit__target">dormitory · id</span></div><div class="dorm-audit__detail">Table &#x27;dormitory&#x27; PK is &#x27;id&#x27; instead of &#x27;dormitory_id&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_NAME_MISMATCH</span></div><span class="dorm-audit__target">frontdesknote · id</span></div><div class="dorm-audit__detail">Table &#x27;frontdesknote&#x27; PK is &#x27;id&#x27; instead of &#x27;frontdesknote_id&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_NAME_MISMATCH</span></div><span class="dorm-audit__target">room · id</span></div><div class="dorm-audit__detail">Table &#x27;room&#x27; PK is &#x27;id&#x27; instead of &#x27;room_id&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_COMPOSITE</span></div><span class="dorm-audit__target">roomamenity · room_id,amenity_id</span></div><div class="dorm-audit__detail">Table &#x27;roomamenity&#x27; uses composite PK (room_id, amenity_id).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_NAME_MISMATCH</span></div><span class="dorm-audit__target">roomcategory · id</span></div><div class="dorm-audit__detail">Table &#x27;roomcategory&#x27; PK is &#x27;id&#x27; instead of &#x27;roomcategory_id&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--warn">UNMANAGED</span><span class="dorm-audit__code">EXTENSION_PRESENT</span></div><span class="dorm-audit__target">btree_gist</span></div><div class="dorm-audit__detail">Extension &#x27;btree_gist&#x27; is installed in schema &#x27;public&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--warn">UNMANAGED</span><span class="dorm-audit__code">EXTENSION_PRESENT</span></div><span class="dorm-audit__target">pg_stat_statements</span></div><div class="dorm-audit__detail">Extension &#x27;pg_stat_statements&#x27; is installed in schema &#x27;public&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--warn">UNMANAGED</span><span class="dorm-audit__code">EXTENSION_PRESENT</span></div><span class="dorm-audit__target">pg_trgm</span></div><div class="dorm-audit__detail">Extension &#x27;pg_trgm&#x27; is installed in schema &#x27;public&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">SERIAL_COLUMN</span></div><span class="dorm-audit__target">amenity · id</span></div><div class="dorm-audit__detail">Column amenity.id uses owned SERIAL sequence default (nextval(&#x27;amenity_id_seq&#x27;::regclass)).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">SERIAL_COLUMN</span></div><span class="dorm-audit__target">dormitory · id</span></div><div class="dorm-audit__detail">Column dormitory.id uses owned SERIAL sequence default (nextval(&#x27;dormitory_id_seq&#x27;::regclass)).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">SERIAL_COLUMN</span></div><span class="dorm-audit__target">frontdesknote · id</span></div><div class="dorm-audit__detail">Column frontdesknote.id uses owned SERIAL sequence default (nextval(&#x27;frontdesknote_id_seq&#x27;::regclass)).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">SERIAL_COLUMN</span></div><span class="dorm-audit__target">room · id</span></div><div class="dorm-audit__detail">Column room.id uses owned SERIAL sequence default (nextval(&#x27;room_id_seq&#x27;::regclass)).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">SERIAL_COLUMN</span></div><span class="dorm-audit__target">roomcategory · id</span></div><div class="dorm-audit__detail">Column roomcategory.id uses owned SERIAL sequence default (nextval(&#x27;roomcategory_id_seq&#x27;::regclass)).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">TYPE_TABLE_CANDIDATE</span></div><span class="dorm-audit__target">amenity</span></div><div class="dorm-audit__detail">Table &#x27;amenity&#x27; looks like a lookup table (Single integer PK + unique character varying(64) <code>name</code>, referenced by roomamenity.)</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">TYPE_TABLE_CANDIDATE</span></div><span class="dorm-audit__target">dormitory</span></div><div class="dorm-audit__detail">Table &#x27;dormitory&#x27; looks like a lookup table (Single integer PK + unique character varying(120) <code>email</code>, referenced by frontdesknote, room.)</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">TYPE_TABLE_CANDIDATE</span></div><span class="dorm-audit__target">roomcategory</span></div><div class="dorm-audit__detail">Table &#x27;roomcategory&#x27; looks like a lookup table (Single integer PK + unique character varying(32) <code>code</code>, referenced by room.)</div></li>
</ul>
</div>

<details class="wire" markdown="1">
<summary>Inspect raw machine-readable audit JSON (tests/integration/migrations/onboarding/cases/07_concatenated_table_names/__captured__/audit.json)</summary>

```json
{
  "counts": {
    "blocker": 0,
    "info": 8,
    "migration_required": 6,
    "unmanaged": 3
  },
  "findings": [
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "PK_NAME_MISMATCH",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Table 'amenity' PK is 'id' instead of 'amenity_id'.",
      "object_kind": "primary_key",
      "object_name": "id",
      "severity": "migration_required",
      "suggestion": "Rename single int/UUID PK to `<table_name>_id`, or add surrogate PK.",
      "table": "amenity"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "PK_NAME_MISMATCH",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Table 'dormitory' PK is 'id' instead of 'dormitory_id'.",
      "object_kind": "primary_key",
      "object_name": "id",
      "severity": "migration_required",
      "suggestion": "Rename single int/UUID PK to `<table_name>_id`, or add surrogate PK.",
      "table": "dormitory"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "PK_NAME_MISMATCH",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Table 'frontdesknote' PK is 'id' instead of 'frontdesknote_id'.",
      "object_kind": "primary_key",
      "object_name": "id",
      "severity": "migration_required",
      "suggestion": "Rename single int/UUID PK to `<table_name>_id`, or add surrogate PK.",
      "table": "frontdesknote"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "PK_NAME_MISMATCH",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Table 'room' PK is 'id' instead of 'room_id'.",
      "object_kind": "primary_key",
      "object_name": "id",
      "severity": "migration_required",
      "suggestion": "Rename single int/UUID PK to `<table_name>_id`, or add surrogate PK.",
      "table": "room"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "PK_COMPOSITE",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Table 'roomamenity' uses composite PK (room_id, amenity_id).",
      "object_kind": "primary_key",
      "object_name": "room_id,amenity_id",
      "severity": "migration_required",
      "suggestion": "Add surrogate `<table_name>_id` PK and demote composite PK to `pg.Unique(...)`.",
      "table": "roomamenity"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "PK_NAME_MISMATCH",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Table 'roomcategory' PK is 'id' instead of 'roomcategory_id'.",
      "object_kind": "primary_key",
      "object_name": "id",
      "severity": "migration_required",
      "suggestion": "Rename single int/UUID PK to `<table_name>_id`, or add surrogate PK.",
      "table": "roomcategory"
    },
    {
      "auto_fixable": false,
      "category": "unmanaged",
      "code": "EXTENSION_PRESENT",
      "doc_anchor": "unmanaged-objects",
      "message": "Extension 'btree_gist' is installed in schema 'public'.",
      "object_kind": "extension",
      "object_name": "btree_gist",
      "severity": "unmanaged",
      "suggestion": "pgdorm creates the extensions its models need (btree_gist) in `public`.",
      "table": null
    },
    {
      "auto_fixable": false,
      "category": "unmanaged",
      "code": "EXTENSION_PRESENT",
      "doc_anchor": "unmanaged-objects",
      "message": "Extension 'pg_stat_statements' is installed in schema 'public'.",
      "object_kind": "extension",
      "object_name": "pg_stat_statements",
      "severity": "unmanaged",
      "suggestion": "pgdorm creates the extensions its models need (btree_gist) in `public`.",
      "table": null
    },
    {
      "auto_fixable": false,
      "category": "unmanaged",
      "code": "EXTENSION_PRESENT",
      "doc_anchor": "unmanaged-objects",
      "message": "Extension 'pg_trgm' is installed in schema 'public'.",
      "object_kind": "extension",
      "object_name": "pg_trgm",
      "severity": "unmanaged",
      "suggestion": "pgdorm creates the extensions its models need (btree_gist) in `public`.",
      "table": null
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "SERIAL_COLUMN",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Column amenity.id uses owned SERIAL sequence default (nextval('amenity_id_seq'::regclass)).",
      "object_kind": "column",
      "object_name": "id",
      "severity": "info",
      "suggestion": "Assimilate upgrades SERIAL PKs to IDENTITY without rewriting the table.",
      "table": "amenity"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "SERIAL_COLUMN",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Column dormitory.id uses owned SERIAL sequence default (nextval('dormitory_id_seq'::regclass)).",
      "object_kind": "column",
      "object_name": "id",
      "severity": "info",
      "suggestion": "Assimilate upgrades SERIAL PKs to IDENTITY without rewriting the table.",
      "table": "dormitory"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "SERIAL_COLUMN",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Column frontdesknote.id uses owned SERIAL sequence default (nextval('frontdesknote_id_seq'::regclass)).",
      "object_kind": "column",
      "object_name": "id",
      "severity": "info",
      "suggestion": "Assimilate upgrades SERIAL PKs to IDENTITY without rewriting the table.",
      "table": "frontdesknote"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "SERIAL_COLUMN",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Column room.id uses owned SERIAL sequence default (nextval('room_id_seq'::regclass)).",
      "object_kind": "column",
      "object_name": "id",
      "severity": "info",
      "suggestion": "Assimilate upgrades SERIAL PKs to IDENTITY without rewriting the table.",
      "table": "room"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "SERIAL_COLUMN",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Column roomcategory.id uses owned SERIAL sequence default (nextval('roomcategory_id_seq'::regclass)).",
      "object_kind": "column",
      "object_name": "id",
      "severity": "info",
      "suggestion": "Assimilate upgrades SERIAL PKs to IDENTITY without rewriting the table.",
      "table": "roomcategory"
    },
    {
      "auto_fixable": true,
      "category": "type_table",
      "code": "TYPE_TABLE_CANDIDATE",
      "doc_anchor": "type-table-namespace",
      "message": "Table 'amenity' looks like a lookup table (Single integer PK + unique character varying(64) `name`, referenced by roomamenity.)",
      "object_kind": "table",
      "object_name": "amenity",
      "severity": "info",
      "suggestion": "Review candidate; pass `--type-table <table>` or `as_type_table=True` to promote.",
      "table": "amenity"
    },
    {
      "auto_fixable": true,
      "category": "type_table",
      "code": "TYPE_TABLE_CANDIDATE",
      "doc_anchor": "type-table-namespace",
      "message": "Table 'dormitory' looks like a lookup table (Single integer PK + unique character varying(120) `email`, referenced by frontdesknote, room.)",
      "object_kind": "table",
      "object_name": "dormitory",
      "severity": "info",
      "suggestion": "Review candidate; pass `--type-table <table>` or `as_type_table=True` to promote.",
      "table": "dormitory"
    },
    {
      "auto_fixable": true,
      "category": "type_table",
      "code": "TYPE_TABLE_CANDIDATE",
      "doc_anchor": "type-table-namespace",
      "message": "Table 'roomcategory' looks like a lookup table (Single integer PK + unique character varying(32) `code`, referenced by room.)",
      "object_kind": "table",
      "object_name": "roomcategory",
      "severity": "info",
      "suggestion": "Review candidate; pass `--type-table <table>` or `as_type_table=True` to promote.",
      "table": "roomcategory"
    }
  ],
  "ignored_tables": [],
  "migratable": true,
  "schema": "public",
  "table_count": 6,
  "type_table_candidates": [
    {
      "code_column": "name",
      "code_pg_type": "character varying(64)",
      "confidence": "high",
      "pk_column": "id",
      "pk_pg_type": "integer",
      "reason": "Single integer PK + unique character varying(64) `name`, referenced by roomamenity.",
      "referencing_tables": [
        "roomamenity"
      ],
      "table": "amenity"
    },
    {
      "code_column": "email",
      "code_pg_type": "character varying(120)",
      "confidence": "medium",
      "pk_column": "id",
      "pk_pg_type": "integer",
      "reason": "Single integer PK + unique character varying(120) `email`, referenced by frontdesknote, room.",
      "referencing_tables": [
        "frontdesknote",
        "room"
      ],
      "table": "dormitory"
    },
    {
      "code_column": "code",
      "code_pg_type": "character varying(32)",
      "confidence": "high",
      "pk_column": "id",
      "pk_pg_type": "integer",
      "reason": "Single integer PK + unique character varying(32) `code`, referenced by room.",
      "referencing_tables": [
        "room"
      ],
      "table": "roomcategory"
    }
  ],
  "unmanaged_objects": {
    "extensions": [
      "btree_gist",
      "pg_stat_statements",
      "pg_trgm"
    ],
    "indexes": [],
    "rls_policies": [],
    "routines": [],
    "triggers": [],
    "views": []
  },
  "workflow_steps": [
    {
      "detail": "Run `pgdorm scaffold` and `pgdorm adopt-plan` (use `execute_plan_tx` inside a psycopg3 transaction when recreating views/functions atomically).",
      "order": 1,
      "phase": "ddl",
      "summary": "Scaffold models, review AdoptionMap, and execute transactional DDL"
    },
    {
      "detail": "Run `finalize_external()` or `pgdorm upgrade`, then verify `pgdorm drift`.",
      "order": 2,
      "phase": "post_commit",
      "summary": "Run CONCURRENTLY indexes, VALIDATE constraints, and record ledger"
    }
  ]
}
```

</details>
<!-- /dorm:assimilation-case -->

## Phased Assimilation Plan

<!-- dorm:assimilation-case cases/07_concatenated_table_names plan -->
```sql title="Generated by pgdorm adopt-plan --format sql · tests/integration/migrations/onboarding/cases/07_concatenated_table_names/__captured__/plan.sql"
-- pgdorm Assimilation Plan: <UTC_VER>_07_concatenated_table_names (07_concatenated_table_names)
-- Checksum: <CHECKSUM>
-- Ignored tables: (none)
-- Preserved unmanaged objects: 3

-- ===========================================================================
-- PHASE 2 (TRANSACTIONAL DDL): Atomic pgdorm compiled schema assimilation
-- ===========================================================================
BEGIN;

-- (Optional PRE-DDL hook: DROP blocking views/matviews here)

-- [1] (ACCESS EXCLUSIVE) Rename table frontdesknote -> front_desk_note
ALTER TABLE public.frontdesknote
  RENAME TO front_desk_note;
-- [2] (ACCESS EXCLUSIVE) Rename table roomamenity -> room_amenity
ALTER TABLE public.roomamenity
  RENAME TO room_amenity;
-- [3] (ACCESS EXCLUSIVE) Rename table roomcategory -> room_category_type
ALTER TABLE public.roomcategory
  RENAME TO room_category_type;
-- [4] (ACCESS EXCLUSIVE) Rename column amenity.id -> amenity_id
ALTER TABLE public.amenity
  RENAME COLUMN id TO amenity_id;
-- [5] (ACCESS EXCLUSIVE) Rename column dormitory.id -> dormitory_id
ALTER TABLE public.dormitory
  RENAME COLUMN id TO dormitory_id;
-- [6] (ACCESS EXCLUSIVE) Rename column front_desk_note.id -> front_desk_note_id
ALTER TABLE public.front_desk_note
  RENAME COLUMN id TO front_desk_note_id;
-- [7] (ACCESS EXCLUSIVE) Rename column room.category_id -> room_category_type_id
ALTER TABLE public.room
  RENAME COLUMN category_id TO room_category_type_id;
-- [8] (ACCESS EXCLUSIVE) Rename column room.id -> room_id
ALTER TABLE public.room
  RENAME COLUMN id TO room_id;
-- [9] (ACCESS EXCLUSIVE) Rename column room_category_type.id -> room_category_type_id
ALTER TABLE public.room_category_type
  RENAME COLUMN id TO room_category_type_id;
-- [10] (ACCESS EXCLUSIVE) Drop default on amenity.amenity_id
ALTER TABLE public.amenity
  ALTER COLUMN amenity_id DROP DEFAULT;
-- [11] (ACCESS EXCLUSIVE) Add identity on amenity.amenity_id
ALTER TABLE public.amenity
  ALTER COLUMN amenity_id ADD GENERATED BY DEFAULT AS IDENTITY (START WITH 2 INCREMENT BY 1 MINVALUE 1 MAXVALUE 2147483647 CACHE 1 NO CYCLE);
-- [12] (ACCESS EXCLUSIVE) Drop sequence public.amenity_id_seq
DROP SEQUENCE IF EXISTS public.amenity_id_seq;
-- [13] (ACCESS EXCLUSIVE) Rename constraint amenity_id_not_null to nn_elzgpafq on amenity
ALTER TABLE public.amenity
  RENAME CONSTRAINT amenity_id_not_null TO nn_elzgpafq;
-- [14] (ACCESS EXCLUSIVE) Rename constraint amenity_pkey to pk_aqquxojc on amenity
ALTER TABLE public.amenity
  RENAME CONSTRAINT amenity_pkey TO pk_aqquxojc;
-- [15] (ACCESS EXCLUSIVE) Rename constraint amenity_name_key to uq_fpcztxdw on amenity
ALTER TABLE public.amenity
  RENAME CONSTRAINT amenity_name_key TO uq_fpcztxdw;
-- [16] (ACCESS EXCLUSIVE) Drop default on dormitory.dormitory_id
ALTER TABLE public.dormitory
  ALTER COLUMN dormitory_id DROP DEFAULT;
-- [17] (ACCESS EXCLUSIVE) Add identity on dormitory.dormitory_id
ALTER TABLE public.dormitory
  ALTER COLUMN dormitory_id ADD GENERATED BY DEFAULT AS IDENTITY (START WITH 2 INCREMENT BY 1 MINVALUE 1 MAXVALUE 2147483647 CACHE 1 NO CYCLE);
-- [18] (ACCESS EXCLUSIVE) Drop sequence public.dormitory_id_seq
DROP SEQUENCE IF EXISTS public.dormitory_id_seq;
-- [19] (ACCESS EXCLUSIVE) Rename constraint dormitory_id_not_null to nn_awafyvcn on dormitory
ALTER TABLE public.dormitory
  RENAME CONSTRAINT dormitory_id_not_null TO nn_awafyvcn;
-- [20] (ACCESS EXCLUSIVE) Rename constraint dormitory_pkey to pk_urpuwojh on dormitory
ALTER TABLE public.dormitory
  RENAME CONSTRAINT dormitory_pkey TO pk_urpuwojh;
-- [21] (ACCESS EXCLUSIVE) Rename constraint dormitory_email_key to uq_vramphnt on dormitory
ALTER TABLE public.dormitory
  RENAME CONSTRAINT dormitory_email_key TO uq_vramphnt;
-- [22] (ACCESS EXCLUSIVE) Drop default on front_desk_note.front_desk_note_id
ALTER TABLE public.front_desk_note
  ALTER COLUMN front_desk_note_id DROP DEFAULT;
-- [23] (ACCESS EXCLUSIVE) Add identity on front_desk_note.front_desk_note_id
ALTER TABLE public.front_desk_note
  ALTER COLUMN front_desk_note_id ADD GENERATED BY DEFAULT AS IDENTITY (START WITH 2 INCREMENT BY 1 MINVALUE 1 MAXVALUE 2147483647 CACHE 1 NO CYCLE);
-- [24] (ACCESS EXCLUSIVE) Drop sequence public.frontdesknote_id_seq
DROP SEQUENCE IF EXISTS public.frontdesknote_id_seq;
-- [25] (ACCESS EXCLUSIVE) Rename constraint frontdesknote_id_not_null to nn_urmaanhv on front_desk_note
ALTER TABLE public.front_desk_note
  RENAME CONSTRAINT frontdesknote_id_not_null TO nn_urmaanhv;
-- [26] (ACCESS EXCLUSIVE) Rename constraint frontdesknote_dormitory_id_not_null to nn_nmthfaku on front_desk_note
ALTER TABLE public.front_desk_note
  RENAME CONSTRAINT frontdesknote_dormitory_id_not_null TO nn_nmthfaku;
-- [27] (ACCESS EXCLUSIVE) Rename constraint frontdesknote_city_not_null to nn_cffjqpwm on front_desk_note
ALTER TABLE public.front_desk_note
  RENAME CONSTRAINT frontdesknote_city_not_null TO nn_cffjqpwm;
-- [28] (ACCESS EXCLUSIVE) Rename constraint frontdesknote_pkey to pk_tqjhzfev on front_desk_note
ALTER TABLE public.front_desk_note
  RENAME CONSTRAINT frontdesknote_pkey TO pk_tqjhzfev;
-- [29] (ACCESS EXCLUSIVE) Rename constraint frontdesknote_dormitory_id_fkey to fk_nxfxutbe on front_desk_note
ALTER TABLE public.front_desk_note
  RENAME CONSTRAINT frontdesknote_dormitory_id_fkey TO fk_nxfxutbe;
-- [30] (ACCESS EXCLUSIVE) Rename index frontdesknote_dormitory_id to ix_nxaacojq on front_desk_note
ALTER INDEX public.frontdesknote_dormitory_id
  RENAME TO ix_nxaacojq;
-- [31] (ACCESS EXCLUSIVE) Drop default on room.room_id
ALTER TABLE public.room
  ALTER COLUMN room_id DROP DEFAULT;
-- [32] (ACCESS EXCLUSIVE) Add identity on room.room_id
ALTER TABLE public.room
  ALTER COLUMN room_id ADD GENERATED BY DEFAULT AS IDENTITY (START WITH 2 INCREMENT BY 1 MINVALUE 1 MAXVALUE 2147483647 CACHE 1 NO CYCLE);
-- [33] (ACCESS EXCLUSIVE) Drop sequence public.room_id_seq
DROP SEQUENCE IF EXISTS public.room_id_seq;
-- [34] (ACCESS EXCLUSIVE) Rename constraint room_id_not_null to nn_apdrykpj on room
ALTER TABLE public.room
  RENAME CONSTRAINT room_id_not_null TO nn_apdrykpj;
-- [35] (ACCESS EXCLUSIVE) Rename constraint room_category_id_not_null to nn_fdvlgmpk on room
ALTER TABLE public.room
  RENAME CONSTRAINT room_category_id_not_null TO nn_fdvlgmpk;
-- [36] (ACCESS EXCLUSIVE) Rename constraint room_pkey to pk_firfkjph on room
ALTER TABLE public.room
  RENAME CONSTRAINT room_pkey TO pk_firfkjph;
-- [37] (ACCESS EXCLUSIVE) Rename constraint room_category_id_fkey to fk_bychcyoy on room
ALTER TABLE public.room
  RENAME CONSTRAINT room_category_id_fkey TO fk_bychcyoy;
-- [38] (ACCESS EXCLUSIVE) Rename constraint room_dormitory_id_fkey to fk_jwckuaya on room
ALTER TABLE public.room
  RENAME CONSTRAINT room_dormitory_id_fkey TO fk_jwckuaya;
-- [39] (ACCESS EXCLUSIVE) Rename index room_category_id to ix_hmmggazq on room
ALTER INDEX public.room_category_id
  RENAME TO ix_hmmggazq;
-- [40] (ACCESS EXCLUSIVE) Rename index room_dormitory_id to ix_ahydnlmb on room
ALTER INDEX public.room_dormitory_id
  RENAME TO ix_ahydnlmb;
-- [41] (ACCESS EXCLUSIVE) Add column room_amenity.room_amenity_id
ALTER TABLE public.room_amenity
  ADD COLUMN room_amenity_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL;
-- [42] (ACCESS EXCLUSIVE) Rename constraint roomamenity_room_id_not_null to nn_qcmpgrsp on room_amenity
ALTER TABLE public.room_amenity
  RENAME CONSTRAINT roomamenity_room_id_not_null TO nn_qcmpgrsp;
-- [43] (ACCESS EXCLUSIVE) Rename constraint roomamenity_amenity_id_not_null to nn_kryyflle on room_amenity
ALTER TABLE public.room_amenity
  RENAME CONSTRAINT roomamenity_amenity_id_not_null TO nn_kryyflle;
-- [44] (ACCESS EXCLUSIVE) Drop constraint roomamenity_pkey on room_amenity
ALTER TABLE public.room_amenity
  DROP CONSTRAINT IF EXISTS roomamenity_pkey;
-- [45] (ACCESS EXCLUSIVE) Add PRIMARY KEY pk_xudslugu on room_amenity
ALTER TABLE public.room_amenity
  ADD CONSTRAINT pk_xudslugu PRIMARY KEY (room_amenity_id);
-- [46] (ACCESS EXCLUSIVE) Rename constraint roomamenity_amenity_id_fkey to fk_vuwedsry on room_amenity
ALTER TABLE public.room_amenity
  RENAME CONSTRAINT roomamenity_amenity_id_fkey TO fk_vuwedsry;
-- [47] (ACCESS EXCLUSIVE) Rename constraint roomamenity_room_id_fkey to fk_oghwrars on room_amenity
ALTER TABLE public.room_amenity
  RENAME CONSTRAINT roomamenity_room_id_fkey TO fk_oghwrars;
-- [48] (ACCESS EXCLUSIVE) Rename index roomamenity_amenity_id to ix_eadqxiwf on room_amenity
ALTER INDEX public.roomamenity_amenity_id
  RENAME TO ix_eadqxiwf;
-- [49] (ACCESS EXCLUSIVE) Drop default on room_category_type.room_category_type_id
ALTER TABLE public.room_category_type
  ALTER COLUMN room_category_type_id DROP DEFAULT;
-- [50] (ACCESS EXCLUSIVE) Rename constraint roomcategory_id_not_null to nn_wadehbrx on room_category_type
ALTER TABLE public.room_category_type
  RENAME CONSTRAINT roomcategory_id_not_null TO nn_wadehbrx;
-- [51] (ACCESS EXCLUSIVE) Alter column type room_category_type.code -> text
ALTER TABLE public.room_category_type
  ALTER COLUMN code TYPE TEXT;
-- [52] (ACCESS EXCLUSIVE) Rename constraint roomcategory_code_not_null to nn_tcluijbm on room_category_type
ALTER TABLE public.room_category_type
  RENAME CONSTRAINT roomcategory_code_not_null TO nn_tcluijbm;
-- [53] (ACCESS EXCLUSIVE) Rename constraint roomcategory_pkey to pk_isqnmxfy on room_category_type
ALTER TABLE public.room_category_type
  RENAME CONSTRAINT roomcategory_pkey TO pk_isqnmxfy;
-- [54] (ACCESS EXCLUSIVE) Rename constraint roomcategory_code_key to uq_wzwrddnw on room_category_type
ALTER TABLE public.room_category_type
  RENAME CONSTRAINT roomcategory_code_key TO uq_wzwrddnw;

COMMIT;

-- ===========================================================================
-- PHASE 4 (POST-COMMIT ONLINE / AUTOCOMMIT): CONCURRENTLY & VALIDATE steps
-- Run outside any BEGIN ... COMMIT block (or call pgm.finalize_external()).
-- ===========================================================================
-- [post-1] (SHARE UPDATE EXCLUSIVE) Build unique index CONCURRENTLY uq_wqgooyto
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS uq_wqgooyto
  ON public.room_amenity (room_id, amenity_id);
-- [post-2] (ACCESS EXCLUSIVE) Attach UNIQUE constraint uq_wqgooyto via index
ALTER TABLE public.room_amenity
  ADD CONSTRAINT uq_wqgooyto UNIQUE USING INDEX uq_wqgooyto;
-- [post-3] (SHARE UPDATE EXCLUSIVE) Drop index roomamenity_room_id
DROP INDEX CONCURRENTLY IF EXISTS public.roomamenity_room_id;
-- [post-4] (NONE) Seed new TypeTable rows for room_category_type
-- (Parameterized query executed automatically by pgm.finalize_external())
INSERT INTO public.room_category_type (room_category_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6)
ON CONFLICT (room_category_type_id) DO NOTHING;
```
<!-- /dorm:assimilation-case -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Composite & Natural PKs](composite-and-natural-pks.md) | [Deal Breakers & Matrix →](../deal-breakers.md) |
<!-- /dorm:nav -->
