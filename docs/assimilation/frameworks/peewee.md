# Assimilating Peewee

[← Assimilation hub](../index.md) · **Live test fixture:** [`frameworks/07_peewee/`](../../../tests/integration/migrations/onboarding/frameworks/07_peewee/schema.sql)

Peewee (`peewee-migrate`) PostgreSQL databases share four distinctive traits that make assimilation fast and predictable:

1. **Auto-indexed foreign keys**: Peewee creates a B-tree index on every `ForeignKeyField` by default (`order_dormitory_id`, `room_category_id`, `roomamenity_order_id`, `roomamenity_amenity_id`). `pgdorm` detects and keeps every existing FK index untouched — zero redundant index builds in Phase 4!
2. **Migration ledger (`migratehistory`)**: Pass `--ignore-table migratehistory` so `peewee-migrate`'s history table remains untouched.
3. **Lowercase concatenated table names & `CompositeKey` join tables**: Peewee defaults to lowercase class names (`roomcategory`, `roomamenity`) and `pw.CompositeKey(room, "tag")` on junction models. `pgdorm` promotes `roomamenity` to a surrogate `roomamenity_id IDENTITY` PK with an online 2-phase `UNIQUE (order_id, amenity_id)` constraint — or name the targets in a custom `AdoptionMap` to rename `roomamenity` → `room_amenity` and `roomcategory` → `room_category_type` in the same cutover (worked example: [Renaming Concatenated Table Names](../patterns/table-renames.md)).
4. **Naive `DateTimeField` (`TIMESTAMP WITHOUT TIME ZONE`) & `INT4 SERIAL` `AutoField`**: Preserved cleanly via `pg.Timestamp` and `pg.Int4` + `pg.pk(default=pg.identity())` (`migrate_serial_to_identity=True`) with zero table rewrites.

## 1. Before & After — Table-by-Table Schema Comparison

Run `pgdorm scaffold` while ignoring `migratehistory`:

```bash
pgdorm --dsn "$DATABASE_URL" --ignore-table migratehistory \
  scaffold --type-table roomcategory --out app/models.py
```

Every original Peewee `Model` lines up directly beside its scaffolded `pgdorm` class below:

<!-- dorm:assimilation-case frameworks/07_peewee compare -->
<div class="dorm-compare" markdown="1">
<div class="dorm-compare__head" aria-hidden="true">
<div class="dorm-compare__col-head dorm-compare__col-head--before">Before · Peewee</div>
<div class="dorm-compare__col-head dorm-compare__col-head--after">After · pgdorm (scaffolded)</div>
</div>

<div class="dorm-compare__row" markdown="1">
<div class="dorm-compare__bar"><span class="dorm-compare__title">Imports &amp; base setup</span></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · Peewee</div>

```python
import peewee as pw

db = pw.PostgresqlDatabase(None)

class BaseModel(pw.Model):
    class Meta:
        database = db

class Room(BaseModel):
    dormitory = pw.ForeignKeyField(Dormitory, backref="rooms", on_delete="CASCADE")
    category = pw.ForeignKeyField(RoomCategory, backref="rooms")
    nightly_eur = pw.DecimalField(max_digits=10, decimal_places=2, default=0)
    placed_at = pw.DateTimeField()

    class Meta:
        table_name = room
```

</div>
<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">After · pgdorm (scaffolded)</div>

```python
from decimal import Decimal
import pgdorm as pg
import pgdorm.migrate as pgm
```

</div>
</div>

<div class="dorm-compare__row" markdown="1">
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>roomcategory</code> → <code>roomcategory_type</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--ok">TypeTable + IntEnum</span><span class="dorm-pill dorm-pill--primary">id → roomcategory_type_id</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · Peewee</div>

```python
class RoomCategory(BaseModel):
    code = pw.CharField(max_length=32, unique=True)

    class Meta:
        table_name = "roomcategory"
```

</div>
<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">After · pgdorm (scaffolded)</div>

```python
class RoomcategoryType(pg.TypeTable, schema='public'):
    BUNK = 1
    POD = 2
    PRIVATE = 3
```

</div>
</div>

<div class="dorm-compare__row" markdown="1">
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>amenity</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--ok">SERIAL → IDENTITY</span><span class="dorm-pill dorm-pill--primary">id → amenity_id</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · Peewee</div>

```python
class Amenity(BaseModel):
    name = pw.CharField(max_length=64, unique=True)

    class Meta:
        table_name = "amenity"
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
<div class="dorm-compare__pane-label" aria-hidden="true">Before · Peewee</div>

```python
class Dormitory(BaseModel):
    email = pw.CharField(max_length=120, unique=True)
    is_active = pw.BooleanField(default=True)
    created_at = pw.DateTimeField()

    class Meta:
        table_name = "dormitory"
```

</div>
<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">After · pgdorm (scaffolded)</div>

```python
class Dormitory(pg.Table, schema='public'):
    dormitory_id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
    email: pg.Col[str] = pg.col(max_len=120, unique=True)
    is_active: pg.Col[bool] = pg.col(default=True)
    created_at: pg.Col[pg.Timestamp] = pg.col(default=pg.now())
```

</div>
</div>

<div class="dorm-compare__row" markdown="1">
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>room</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--ok">SERIAL → IDENTITY</span><span class="dorm-pill dorm-pill--primary">category_id → roomcategory_type_id</span><span class="dorm-pill dorm-pill--primary">id → room_id</span><span class="dorm-pill dorm-pill--warn">Implicit M2M DDL</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · Peewee</div>

```sql
CREATE TABLE room (
    id SERIAL NOT NULL PRIMARY KEY,
    dormitory_id INTEGER NOT NULL REFERENCES dormitory(id) ON DELETE CASCADE,
    category_id INTEGER NOT NULL REFERENCES roomcategory(id),
    nightly_eur NUMERIC(10, 2) NOT NULL DEFAULT 0.00,
    placed_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT now()
);

CREATE INDEX order_dormitory_id ON room (dormitory_id);

CREATE INDEX room_category_id ON room (category_id);
```

</div>
<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">After · pgdorm (scaffolded)</div>

```python
class Room(pg.Table, schema='public'):
    room_id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
    dormitory_id: pg.Col[pg.Int4] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    roomcategory_type_id: pg.Col[RoomcategoryType] = pg.fk(RoomcategoryType, on_delete=pg.enums.OnDelete.NO_ACTION)
    nightly_eur: pg.Col[Decimal] = pg.col(precision=10, scale=2, default=Decimal('0.00'))
    placed_at: pg.Col[pg.Timestamp] = pg.col(default=pg.now())
```

</div>
</div>

<div class="dorm-compare__row" markdown="1">
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>roomamenity</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--primary">+ roomamenity_id IDENTITY</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · Peewee</div>

```python
class RoomAmenity(BaseModel):
    room = pw.ForeignKeyField(Room, on_delete="CASCADE")
    amenity = pw.ForeignKeyField(Amenity, on_delete="CASCADE")

    class Meta:
        table_name = "roomamenity"
        primary_key = pw.CompositeKey(room, "amenity")
```

</div>
<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">After · pgdorm (scaffolded)</div>

```python
class Roomamenity(pg.Table, schema='public'):
    roomamenity_id: pg.Col[int] = pg.pk(default=pg.identity())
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

<div class="dorm-compare__row" markdown="1">
<div class="dorm-compare__bar"><span class="dorm-compare__title">Ignored framework tables</span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--ok">--ignore-table</span><span class="dorm-pill dorm-pill--ok">Preserved untouched</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · PostgreSQL DDL</div>

```sql
CREATE TABLE migratehistory (
    id SERIAL NOT NULL PRIMARY KEY,
    name VARCHAR(255) NOT NULL,
    migrated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT now()
);
```

</div>
<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">After · pgdorm (scaffolded)</div>

<div class="dorm-compare__note"><p><strong>Left completely untouched</strong> via <code>ignore_tables</code> (<code>migratehistory</code>). Never audited, renamed, or dropped by <code>pgdorm.migrate</code> — even when a legacy table name ends in <code>_type</code>.</p></div>

</div>
</div>

</div>

<details class="contender" data-label="Complete app/models.py (with ADOPTION_MAP & APP)" markdown="1">
<summary>Complete app/models.py (with ADOPTION_MAP & APP)</summary>

```python title="Generated by pgdorm scaffold · tests/integration/migrations/onboarding/frameworks/07_peewee/__captured__/scaffold.py.txt"
from decimal import Decimal

import pgdorm as pg
import pgdorm.migrate as pgm


class RoomcategoryType(pg.TypeTable, schema='public'):
    BUNK = 1
    POD = 2
    PRIVATE = 3


class Amenity(pg.Table, schema='public'):
    amenity_id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
    name: pg.Col[str] = pg.col(max_len=64, unique=True)


class Dormitory(pg.Table, schema='public'):
    dormitory_id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
    email: pg.Col[str] = pg.col(max_len=120, unique=True)
    is_active: pg.Col[bool] = pg.col(default=True)
    created_at: pg.Col[pg.Timestamp] = pg.col(default=pg.now())


class Room(pg.Table, schema='public'):
    room_id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
    dormitory_id: pg.Col[pg.Int4] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    roomcategory_type_id: pg.Col[RoomcategoryType] = pg.fk(RoomcategoryType, on_delete=pg.enums.OnDelete.NO_ACTION)
    nightly_eur: pg.Col[Decimal] = pg.col(precision=10, scale=2, default=Decimal('0.00'))
    placed_at: pg.Col[pg.Timestamp] = pg.col(default=pg.now())


class Roomamenity(pg.Table, schema='public'):
    roomamenity_id: pg.Col[int] = pg.pk(default=pg.identity())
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
        'room': pgm.TableMapping(target='room', columns={'category_id': 'roomcategory_type_id', 'id': 'room_id'}, pk_strategy=pgm.enums.PkStrategy.RENAME, migrate_serial_to_identity=True),
        'roomamenity': pgm.TableMapping(target='roomamenity', pk_strategy=pgm.enums.PkStrategy.ADD_SURROGATE),
        'roomcategory': pgm.TableMapping(target='roomcategory_type', columns={'id': 'roomcategory_type_id'}, as_type_table=True, pk_strategy=pgm.enums.PkStrategy.RENAME),
    },
    ignore_tables=frozenset({'migratehistory'}),
)


APP = pgm.MigrationApp(tables=(RoomcategoryType, Amenity, Dormitory, Room, Roomamenity), ignore_tables=frozenset({'migratehistory'}))
```

</details>

<details class="contender" data-label="Complete Original Models (Peewee)" markdown="1">
<summary>Complete Original Models (Peewee)</summary>

```python title="tests/integration/migrations/onboarding/frameworks/07_peewee/source.py.txt"
import peewee as pw

db = pw.PostgresqlDatabase(None)


class BaseModel(pw.Model):
    class Meta:
        database = db


class RoomCategory(BaseModel):
    code = pw.CharField(max_length=32, unique=True)

    class Meta:
        table_name = "roomcategory"


class Dormitory(BaseModel):
    email = pw.CharField(max_length=120, unique=True)
    is_active = pw.BooleanField(default=True)
    created_at = pw.DateTimeField()

    class Meta:
        table_name = "dormitory"


class Amenity(BaseModel):
    name = pw.CharField(max_length=64, unique=True)

    class Meta:
        table_name = "amenity"


class Room(BaseModel):
    dormitory = pw.ForeignKeyField(Dormitory, backref="rooms", on_delete="CASCADE")
    category = pw.ForeignKeyField(RoomCategory, backref="rooms")
    nightly_eur = pw.DecimalField(max_digits=10, decimal_places=2, default=0)
    placed_at = pw.DateTimeField()

    class Meta:
        table_name = room


class RoomAmenity(BaseModel):
    room = pw.ForeignKeyField(Room, on_delete="CASCADE")
    amenity = pw.ForeignKeyField(Amenity, on_delete="CASCADE")

    class Meta:
        table_name = "roomamenity"
        primary_key = pw.CompositeKey(room, "amenity")
```

</details>

<details class="contender" data-label="PostgreSQL DDL (schema.sql)" markdown="1">
<summary>PostgreSQL DDL (schema.sql)</summary>

```sql title="tests/integration/migrations/onboarding/frameworks/07_peewee/schema.sql"
CREATE TABLE migratehistory (
    id SERIAL NOT NULL PRIMARY KEY,
    name VARCHAR(255) NOT NULL,
    migrated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT now()
);

CREATE TABLE roomcategory (
    id SERIAL NOT NULL PRIMARY KEY,
    code VARCHAR(32) NOT NULL UNIQUE
);

CREATE TABLE dormitory (
    id SERIAL NOT NULL PRIMARY KEY,
    email VARCHAR(120) NOT NULL UNIQUE,
    is_active BOOLEAN NOT NULL DEFAULT true,
    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT now()
);

CREATE TABLE amenity (
    id SERIAL NOT NULL PRIMARY KEY,
    name VARCHAR(64) NOT NULL UNIQUE
);

CREATE TABLE room (
    id SERIAL NOT NULL PRIMARY KEY,
    dormitory_id INTEGER NOT NULL REFERENCES dormitory(id) ON DELETE CASCADE,
    category_id INTEGER NOT NULL REFERENCES roomcategory(id),
    nightly_eur NUMERIC(10, 2) NOT NULL DEFAULT 0.00,
    placed_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT now()
);
CREATE INDEX order_dormitory_id ON room (dormitory_id);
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

```sql title="tests/integration/migrations/onboarding/frameworks/07_peewee/seed.sql"
INSERT INTO migratehistory (name) VALUES ('001_initial');
INSERT INTO roomcategory (id, code) VALUES (1, 'bunk'), (2, 'pod'), (3, 'private');
INSERT INTO dormitory (email) VALUES ('gus@example.com');
INSERT INTO amenity (name) VALUES ('sync');
INSERT INTO room (dormitory_id, category_id, nightly_eur) VALUES (1, 2, 88.50);
INSERT INTO roomamenity (room_id, amenity_id) VALUES (1, 1);
```

</details>
<!-- /dorm:assimilation-case -->

## 2. Live catalog audit

Notice **zero `UNINDEXED_FK` findings** because Peewee indexed every `ForeignKeyField` automatically.

<!-- dorm:assimilation-case frameworks/07_peewee audit -->
<div class="dorm-audit">
<div class="dorm-audit__head">
<div><span class="dorm-pill dorm-pill--ok">migratable · exit 0</span></div>
<div class="dorm-audit__summary"><span class="dorm-pill dorm-pill--primary">5 migration</span><span class="dorm-pill dorm-pill--warn">3 unmanaged</span><span class="dorm-pill dorm-pill--muted">9 info</span></div>
</div>
<ul class="dorm-audit__list">
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_NAME_MISMATCH</span></div><span class="dorm-audit__target">amenity · id</span></div><div class="dorm-audit__detail">Table &#x27;amenity&#x27; PK is &#x27;id&#x27; instead of &#x27;amenity_id&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_NAME_MISMATCH</span></div><span class="dorm-audit__target">dormitory · id</span></div><div class="dorm-audit__detail">Table &#x27;dormitory&#x27; PK is &#x27;id&#x27; instead of &#x27;dormitory_id&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_NAME_MISMATCH</span></div><span class="dorm-audit__target">room · id</span></div><div class="dorm-audit__detail">Table &#x27;room&#x27; PK is &#x27;id&#x27; instead of &#x27;room_id&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_COMPOSITE</span></div><span class="dorm-audit__target">roomamenity · room_id,amenity_id</span></div><div class="dorm-audit__detail">Table &#x27;roomamenity&#x27; uses composite PK (room_id, amenity_id).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_NAME_MISMATCH</span></div><span class="dorm-audit__target">roomcategory · id</span></div><div class="dorm-audit__detail">Table &#x27;roomcategory&#x27; PK is &#x27;id&#x27; instead of &#x27;roomcategory_id&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--warn">UNMANAGED</span><span class="dorm-audit__code">EXTENSION_PRESENT</span></div><span class="dorm-audit__target">btree_gist</span></div><div class="dorm-audit__detail">Extension &#x27;btree_gist&#x27; is installed in schema &#x27;public&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--warn">UNMANAGED</span><span class="dorm-audit__code">EXTENSION_PRESENT</span></div><span class="dorm-audit__target">pg_stat_statements</span></div><div class="dorm-audit__detail">Extension &#x27;pg_stat_statements&#x27; is installed in schema &#x27;public&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--warn">UNMANAGED</span><span class="dorm-audit__code">EXTENSION_PRESENT</span></div><span class="dorm-audit__target">pg_trgm</span></div><div class="dorm-audit__detail">Extension &#x27;pg_trgm&#x27; is installed in schema &#x27;public&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">SERIAL_COLUMN</span></div><span class="dorm-audit__target">amenity · id</span></div><div class="dorm-audit__detail">Column amenity.id uses owned SERIAL sequence default (nextval(&#x27;amenity_id_seq&#x27;::regclass)).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">SERIAL_COLUMN</span></div><span class="dorm-audit__target">dormitory · id</span></div><div class="dorm-audit__detail">Column dormitory.id uses owned SERIAL sequence default (nextval(&#x27;dormitory_id_seq&#x27;::regclass)).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">SERIAL_COLUMN</span></div><span class="dorm-audit__target">room · id</span></div><div class="dorm-audit__detail">Column room.id uses owned SERIAL sequence default (nextval(&#x27;room_id_seq&#x27;::regclass)).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">SERIAL_COLUMN</span></div><span class="dorm-audit__target">roomcategory · id</span></div><div class="dorm-audit__detail">Column roomcategory.id uses owned SERIAL sequence default (nextval(&#x27;roomcategory_id_seq&#x27;::regclass)).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">TYPE_TABLE_CANDIDATE</span></div><span class="dorm-audit__target">amenity</span></div><div class="dorm-audit__detail">Table &#x27;amenity&#x27; looks like a lookup table (Single integer PK + unique character varying(64) <code>name</code>, referenced by roomamenity.)</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">TYPE_TABLE_CANDIDATE</span></div><span class="dorm-audit__target">dormitory</span></div><div class="dorm-audit__detail">Table &#x27;dormitory&#x27; looks like a lookup table (Single integer PK + unique character varying(120) <code>email</code>, referenced by room.)</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">TYPE_TABLE_CANDIDATE</span></div><span class="dorm-audit__target">roomcategory</span></div><div class="dorm-audit__detail">Table &#x27;roomcategory&#x27; looks like a lookup table (Single integer PK + unique character varying(32) <code>code</code>, referenced by room.)</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">TIMESTAMP_WITHOUT_TZ</span></div><span class="dorm-audit__target">dormitory · created_at</span></div><div class="dorm-audit__detail">Column dormitory.created_at uses TIMESTAMP WITHOUT TIME ZONE.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">TIMESTAMP_WITHOUT_TZ</span></div><span class="dorm-audit__target">room · placed_at</span></div><div class="dorm-audit__detail">Column room.placed_at uses TIMESTAMP WITHOUT TIME ZONE.</div></li>
</ul>
</div>

<details class="wire" markdown="1">
<summary>Inspect raw machine-readable audit JSON (tests/integration/migrations/onboarding/frameworks/07_peewee/__captured__/audit.json)</summary>

```json
{
  "counts": {
    "blocker": 0,
    "info": 9,
    "migration_required": 5,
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
      "message": "Table 'dormitory' looks like a lookup table (Single integer PK + unique character varying(120) `email`, referenced by room.)",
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
    },
    {
      "auto_fixable": false,
      "category": "types",
      "code": "TIMESTAMP_WITHOUT_TZ",
      "doc_anchor": "column-types",
      "message": "Column dormitory.created_at uses TIMESTAMP WITHOUT TIME ZONE.",
      "object_kind": "column",
      "object_name": "created_at",
      "severity": "info",
      "suggestion": "Scaffold emits `pg.Col[pg.Timestamp]` automatically.",
      "table": "dormitory"
    },
    {
      "auto_fixable": false,
      "category": "types",
      "code": "TIMESTAMP_WITHOUT_TZ",
      "doc_anchor": "column-types",
      "message": "Column room.placed_at uses TIMESTAMP WITHOUT TIME ZONE.",
      "object_kind": "column",
      "object_name": "placed_at",
      "severity": "info",
      "suggestion": "Scaffold emits `pg.Col[pg.Timestamp]` automatically.",
      "table": "room"
    }
  ],
  "ignored_tables": [
    "migratehistory"
  ],
  "migratable": true,
  "schema": "public",
  "table_count": 5,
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
      "reason": "Single integer PK + unique character varying(120) `email`, referenced by room.",
      "referencing_tables": [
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

## 3. Compiled assimilation SQL

Because all FK indexes already exist, Phase 4 only syncs `roomcategory_type` seeds and attaches the online 2-phase `UNIQUE USING INDEX` constraint on `roomamenity(order_id, amenity_id)`.

<!-- dorm:assimilation-case frameworks/07_peewee plan -->
```sql title="Generated by pgdorm adopt-plan --format sql · tests/integration/migrations/onboarding/frameworks/07_peewee/__captured__/plan.sql"
-- pgdorm Assimilation Plan: <UTC_VER>_07_peewee (07_peewee)
-- Checksum: <CHECKSUM>
-- Ignored tables: migratehistory
-- Preserved unmanaged objects: 3

-- ===========================================================================
-- PHASE 2 (TRANSACTIONAL DDL): Atomic pgdorm compiled schema assimilation
-- ===========================================================================
BEGIN;

-- (Optional PRE-DDL hook: DROP blocking views/matviews here)

-- [1] (ACCESS EXCLUSIVE) Rename table roomcategory -> roomcategory_type
ALTER TABLE public.roomcategory
  RENAME TO roomcategory_type;
-- [2] (ACCESS EXCLUSIVE) Rename column amenity.id -> amenity_id
ALTER TABLE public.amenity
  RENAME COLUMN id TO amenity_id;
-- [3] (ACCESS EXCLUSIVE) Rename column dormitory.id -> dormitory_id
ALTER TABLE public.dormitory
  RENAME COLUMN id TO dormitory_id;
-- [4] (ACCESS EXCLUSIVE) Rename column room.category_id -> roomcategory_type_id
ALTER TABLE public.room
  RENAME COLUMN category_id TO roomcategory_type_id;
-- [5] (ACCESS EXCLUSIVE) Rename column room.id -> room_id
ALTER TABLE public.room
  RENAME COLUMN id TO room_id;
-- [6] (ACCESS EXCLUSIVE) Rename column roomcategory_type.id -> roomcategory_type_id
ALTER TABLE public.roomcategory_type
  RENAME COLUMN id TO roomcategory_type_id;
-- [7] (ACCESS EXCLUSIVE) Drop default on amenity.amenity_id
ALTER TABLE public.amenity
  ALTER COLUMN amenity_id DROP DEFAULT;
-- [8] (ACCESS EXCLUSIVE) Add identity on amenity.amenity_id
ALTER TABLE public.amenity
  ALTER COLUMN amenity_id ADD GENERATED BY DEFAULT AS IDENTITY (START WITH 2 INCREMENT BY 1 MINVALUE 1 MAXVALUE 2147483647 CACHE 1 NO CYCLE);
-- [9] (ACCESS EXCLUSIVE) Drop sequence public.amenity_id_seq
DROP SEQUENCE IF EXISTS public.amenity_id_seq;
-- [10] (ACCESS EXCLUSIVE) Rename constraint amenity_id_not_null to nn_elzgpafq on amenity
ALTER TABLE public.amenity
  RENAME CONSTRAINT amenity_id_not_null TO nn_elzgpafq;
-- [11] (ACCESS EXCLUSIVE) Rename constraint amenity_pkey to pk_aqquxojc on amenity
ALTER TABLE public.amenity
  RENAME CONSTRAINT amenity_pkey TO pk_aqquxojc;
-- [12] (ACCESS EXCLUSIVE) Rename constraint amenity_name_key to uq_fpcztxdw on amenity
ALTER TABLE public.amenity
  RENAME CONSTRAINT amenity_name_key TO uq_fpcztxdw;
-- [13] (ACCESS EXCLUSIVE) Drop default on dormitory.dormitory_id
ALTER TABLE public.dormitory
  ALTER COLUMN dormitory_id DROP DEFAULT;
-- [14] (ACCESS EXCLUSIVE) Add identity on dormitory.dormitory_id
ALTER TABLE public.dormitory
  ALTER COLUMN dormitory_id ADD GENERATED BY DEFAULT AS IDENTITY (START WITH 2 INCREMENT BY 1 MINVALUE 1 MAXVALUE 2147483647 CACHE 1 NO CYCLE);
-- [15] (ACCESS EXCLUSIVE) Drop sequence public.dormitory_id_seq
DROP SEQUENCE IF EXISTS public.dormitory_id_seq;
-- [16] (ACCESS EXCLUSIVE) Rename constraint dormitory_id_not_null to nn_awafyvcn on dormitory
ALTER TABLE public.dormitory
  RENAME CONSTRAINT dormitory_id_not_null TO nn_awafyvcn;
-- [17] (ACCESS EXCLUSIVE) Rename constraint dormitory_pkey to pk_urpuwojh on dormitory
ALTER TABLE public.dormitory
  RENAME CONSTRAINT dormitory_pkey TO pk_urpuwojh;
-- [18] (ACCESS EXCLUSIVE) Rename constraint dormitory_email_key to uq_vramphnt on dormitory
ALTER TABLE public.dormitory
  RENAME CONSTRAINT dormitory_email_key TO uq_vramphnt;
-- [19] (ACCESS EXCLUSIVE) Drop default on room.room_id
ALTER TABLE public.room
  ALTER COLUMN room_id DROP DEFAULT;
-- [20] (ACCESS EXCLUSIVE) Add identity on room.room_id
ALTER TABLE public.room
  ALTER COLUMN room_id ADD GENERATED BY DEFAULT AS IDENTITY (START WITH 2 INCREMENT BY 1 MINVALUE 1 MAXVALUE 2147483647 CACHE 1 NO CYCLE);
-- [21] (ACCESS EXCLUSIVE) Drop sequence public.room_id_seq
DROP SEQUENCE IF EXISTS public.room_id_seq;
-- [22] (ACCESS EXCLUSIVE) Rename constraint room_id_not_null to nn_apdrykpj on room
ALTER TABLE public.room
  RENAME CONSTRAINT room_id_not_null TO nn_apdrykpj;
-- [23] (ACCESS EXCLUSIVE) Rename constraint room_category_id_not_null to nn_sscdulkq on room
ALTER TABLE public.room
  RENAME CONSTRAINT room_category_id_not_null TO nn_sscdulkq;
-- [24] (ACCESS EXCLUSIVE) Rename constraint room_pkey to pk_firfkjph on room
ALTER TABLE public.room
  RENAME CONSTRAINT room_pkey TO pk_firfkjph;
-- [25] (ACCESS EXCLUSIVE) Rename constraint room_category_id_fkey to fk_ewizwnpt on room
ALTER TABLE public.room
  RENAME CONSTRAINT room_category_id_fkey TO fk_ewizwnpt;
-- [26] (ACCESS EXCLUSIVE) Rename constraint room_dormitory_id_fkey to fk_jwckuaya on room
ALTER TABLE public.room
  RENAME CONSTRAINT room_dormitory_id_fkey TO fk_jwckuaya;
-- [27] (ACCESS EXCLUSIVE) Rename index order_dormitory_id to ix_ahydnlmb on room
ALTER INDEX public.order_dormitory_id
  RENAME TO ix_ahydnlmb;
-- [28] (ACCESS EXCLUSIVE) Rename index room_category_id to ix_krbazvwu on room
ALTER INDEX public.room_category_id
  RENAME TO ix_krbazvwu;
-- [29] (ACCESS EXCLUSIVE) Add column roomamenity.roomamenity_id
ALTER TABLE public.roomamenity
  ADD COLUMN roomamenity_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL;
-- [30] (ACCESS EXCLUSIVE) Drop constraint roomamenity_pkey on roomamenity
ALTER TABLE public.roomamenity
  DROP CONSTRAINT IF EXISTS roomamenity_pkey;
-- [31] (ACCESS EXCLUSIVE) Add PRIMARY KEY pk_xuwmpiaq on roomamenity
ALTER TABLE public.roomamenity
  ADD CONSTRAINT pk_xuwmpiaq PRIMARY KEY (roomamenity_id);
-- [32] (ACCESS EXCLUSIVE) Rename constraint roomamenity_amenity_id_fkey to fk_yynzqdfh on roomamenity
ALTER TABLE public.roomamenity
  RENAME CONSTRAINT roomamenity_amenity_id_fkey TO fk_yynzqdfh;
-- [33] (ACCESS EXCLUSIVE) Rename constraint roomamenity_room_id_fkey to fk_kmkhrzgx on roomamenity
ALTER TABLE public.roomamenity
  RENAME CONSTRAINT roomamenity_room_id_fkey TO fk_kmkhrzgx;
-- [34] (ACCESS EXCLUSIVE) Rename index roomamenity_amenity_id to ix_mbbcnnte on roomamenity
ALTER INDEX public.roomamenity_amenity_id
  RENAME TO ix_mbbcnnte;
-- [35] (ACCESS EXCLUSIVE) Drop default on roomcategory_type.roomcategory_type_id
ALTER TABLE public.roomcategory_type
  ALTER COLUMN roomcategory_type_id DROP DEFAULT;
-- [36] (ACCESS EXCLUSIVE) Rename constraint roomcategory_id_not_null to nn_jjifxtse on roomcategory_type
ALTER TABLE public.roomcategory_type
  RENAME CONSTRAINT roomcategory_id_not_null TO nn_jjifxtse;
-- [37] (ACCESS EXCLUSIVE) Alter column type roomcategory_type.code -> text
ALTER TABLE public.roomcategory_type
  ALTER COLUMN code TYPE TEXT;
-- [38] (ACCESS EXCLUSIVE) Rename constraint roomcategory_code_not_null to nn_frzauatt on roomcategory_type
ALTER TABLE public.roomcategory_type
  RENAME CONSTRAINT roomcategory_code_not_null TO nn_frzauatt;
-- [39] (ACCESS EXCLUSIVE) Rename constraint roomcategory_pkey to pk_oqaxmrpc on roomcategory_type
ALTER TABLE public.roomcategory_type
  RENAME CONSTRAINT roomcategory_pkey TO pk_oqaxmrpc;
-- [40] (ACCESS EXCLUSIVE) Rename constraint roomcategory_code_key to uq_tykcbier on roomcategory_type
ALTER TABLE public.roomcategory_type
  RENAME CONSTRAINT roomcategory_code_key TO uq_tykcbier;

COMMIT;

-- ===========================================================================
-- PHASE 4 (POST-COMMIT ONLINE / AUTOCOMMIT): CONCURRENTLY & VALIDATE steps
-- Run outside any BEGIN ... COMMIT block (or call pgm.finalize_external()).
-- ===========================================================================
-- [post-1] (SHARE UPDATE EXCLUSIVE) Build unique index CONCURRENTLY uq_ueubexwy
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS uq_ueubexwy
  ON public.roomamenity (room_id, amenity_id);
-- [post-2] (ACCESS EXCLUSIVE) Attach UNIQUE constraint uq_ueubexwy via index
ALTER TABLE public.roomamenity
  ADD CONSTRAINT uq_ueubexwy UNIQUE USING INDEX uq_ueubexwy;
-- [post-3] (SHARE UPDATE EXCLUSIVE) Drop index roomamenity_room_id
DROP INDEX CONCURRENTLY IF EXISTS public.roomamenity_room_id;
-- [post-4] (NONE) Seed new TypeTable rows for roomcategory_type
-- (Parameterized query executed automatically by pgm.finalize_external())
INSERT INTO public.roomcategory_type (roomcategory_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6)
ON CONFLICT (roomcategory_type_id) DO NOTHING;
```
<!-- /dorm:assimilation-case -->

## 4. Apply directly with `upgrade_schema()`

With zero unmanaged view dependencies, apply `ap.plan.ops` via `pgm.Migration` + `pgm.upgrade_schema(..., allow_breaking=True, allow_destructive=True, ignore_tables=APP.ignore_tables)` (same pattern as [SQLAlchemy Step 4](sqlalchemy.md#4-apply-directly-with-upgrade_schema)), then verify zero drift with `pgdorm ... status`.

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Piccolo ORM](piccolo.md) | [Serials, Plurals & PKs →](../patterns/serial-to-identity.md) |
<!-- /dorm:nav -->
