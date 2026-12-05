# Assimilating Piccolo ORM

[← Assimilation hub](../index.md) · **Live test fixture:** [`frameworks/06_piccolo/`](../../../tests/integration/migrations/onboarding/frameworks/06_piccolo/schema.sql)

Piccolo ORM schemas are already halfway to `pgdorm`'s conventions — with four distinct traits worth knowing before cutover:

1. **Already-singular `snake_case` table names**: Piccolo derives singular table names (`account`, `order`, `tag`, `room_amenity`) automatically, so **zero** ordinary entity tables need renaming — only `room_category` renames to `room_category_type` when promoted to a `pg.TypeTable`.
2. **Piccolo migration table (`migration`)**: Pass `--ignore-table migration` so Piccolo's migration ledger stays completely untouched.
3. **Naive `TIMESTAMP WITHOUT TIME ZONE` by default**: Piccolo's `Timestamp()` column maps to `TIMESTAMP WITHOUT TIME ZONE` (whereas `Timestamptz()` opts into timezone-aware timestamps). `audit-schema` flags `TIMESTAMP_WITHOUT_TZ` and `pgdorm scaffold` binds those columns cleanly to `pg.Timestamp` with zero column rewrites.
4. **Implicit `id SERIAL` PKs & unindexed FKs**: Every Piccolo table carries an implicit `id SERIAL PRIMARY KEY`, and `ForeignKey(...)` omits indexes unless `index=True` is set. `pgdorm` renames `id` → `<table_name>_id` (preserving `INT4 SERIAL`) and adds every missing FK index online `CONCURRENTLY`.

## 1. Before & After — Table-by-Table Schema Comparison

Run `pgdorm scaffold` while ignoring Piccolo's `migration` table:

```bash
pgdorm --dsn "$DATABASE_URL" --ignore-table migration \
  scaffold --type-table room_category --out app/models.py
```

Every original Piccolo `Table` class lines up directly beside its scaffolded `pgdorm` class below:

<!-- dorm:assimilation-case frameworks/06_piccolo compare -->
<div class="dorm-compare" markdown="1">
<div class="dorm-compare__head" aria-hidden="true">
<div class="dorm-compare__col-head dorm-compare__col-head--before">Before · Piccolo ORM</div>
<div class="dorm-compare__col-head dorm-compare__col-head--after">After · pgdorm (scaffolded)</div>
</div>

<div class="dorm-compare__row" markdown="1">
<div class="dorm-compare__bar"><span class="dorm-compare__title">Imports &amp; base setup</span></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · Piccolo ORM</div>

```python
from piccolo.columns import Boolean, ForeignKey, Numeric, Timestamp, Varchar
from piccolo.table import Table

class Room(Table, tablename=room):
    dormitory_id = ForeignKey(references=Dormitory)
    category_id = ForeignKey(references=RoomCategory)
    nightly_eur = Numeric(digits=(10, 2), default=0)
    placed_at = Timestamp()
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
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>room_category</code> → <code>room_category_type</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--ok">TypeTable + IntEnum</span><span class="dorm-pill dorm-pill--primary">id → room_category_type_id</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · Piccolo ORM</div>

```python
class RoomCategory(Table, tablename="room_category"):
    code = Varchar(length=32, unique=True)
```

</div>
<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">After · pgdorm (scaffolded)</div>

```python
class RoomCategoryType(pg.TypeTable, schema='public'):
    BUNK = 1
    POD = 2
    PRIVATE = 3
```

</div>
</div>

<div class="dorm-compare__row" markdown="1">
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>amenity</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--ok">SERIAL → IDENTITY</span><span class="dorm-pill dorm-pill--primary">id → amenity_id</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · Piccolo ORM</div>

```python
class Amenity(Table, tablename="amenity"):
    name = Varchar(length=64, unique=True)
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
<div class="dorm-compare__pane-label" aria-hidden="true">Before · Piccolo ORM</div>

```python
class Dormitory(Table, tablename="dormitory"):
    email = Varchar(length=120, unique=True)
    is_active = Boolean(default=True)
    created_at = Timestamp()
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
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>room</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--ok">SERIAL → IDENTITY</span><span class="dorm-pill dorm-pill--primary">category_id → room_category_type_id</span><span class="dorm-pill dorm-pill--primary">id → room_id</span><span class="dorm-pill dorm-pill--warn">Implicit M2M DDL</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · Piccolo ORM</div>

```sql
CREATE TABLE room (
    id SERIAL NOT NULL PRIMARY KEY,
    dormitory_id INTEGER NOT NULL REFERENCES dormitory(id) ON DELETE CASCADE,
    category_id INTEGER NOT NULL REFERENCES room_category(id),
    nightly_eur NUMERIC(10, 2) NOT NULL DEFAULT 0.00,
    placed_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT now()
);
```

</div>
<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">After · pgdorm (scaffolded)</div>

```python
class Room(pg.Table, schema='public'):
    room_id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
    dormitory_id: pg.Col[pg.Int4] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    room_category_type_id: pg.Col[RoomCategoryType] = pg.fk(RoomCategoryType, on_delete=pg.enums.OnDelete.NO_ACTION)
    nightly_eur: pg.Col[Decimal] = pg.col(precision=10, scale=2, default=Decimal('0.00'))
    placed_at: pg.Col[pg.Timestamp] = pg.col(default=pg.now())
```

</div>
</div>

<div class="dorm-compare__row" markdown="1">
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>room_amenity</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--ok">SERIAL → IDENTITY</span><span class="dorm-pill dorm-pill--primary">id → room_amenity_id</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · Piccolo ORM</div>

```python
class RoomAmenity(Table, tablename="room_amenity"):
    room_id = ForeignKey(references=Room)
    amenity_id = ForeignKey(references=Amenity)
```

</div>
<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">After · pgdorm (scaffolded)</div>

```python
class RoomAmenity(pg.Table, schema='public'):
    room_amenity_id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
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
CREATE TABLE migration (
    id SERIAL NOT NULL PRIMARY KEY,
    name VARCHAR(200) NOT NULL,
    ran_on TIMESTAMPTZ NOT NULL DEFAULT now()
);
```

</div>
<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">After · pgdorm (scaffolded)</div>

<div class="dorm-compare__note"><p><strong>Left completely untouched</strong> via <code>ignore_tables</code> (<code>migration</code>). Never audited, renamed, or dropped by <code>pgdorm.migrate</code> — even when a legacy table name ends in <code>_type</code>.</p></div>

</div>
</div>

</div>

<details class="contender" data-label="Complete app/models.py (with ADOPTION_MAP & APP)" markdown="1">
<summary>Complete app/models.py (with ADOPTION_MAP & APP)</summary>

```python title="Generated by pgdorm scaffold · tests/integration/migrations/onboarding/frameworks/06_piccolo/__captured__/scaffold.py.txt"
from decimal import Decimal

import pgdorm as pg
import pgdorm.migrate as pgm


class RoomCategoryType(pg.TypeTable, schema='public'):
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
    room_category_type_id: pg.Col[RoomCategoryType] = pg.fk(RoomCategoryType, on_delete=pg.enums.OnDelete.NO_ACTION)
    nightly_eur: pg.Col[Decimal] = pg.col(precision=10, scale=2, default=Decimal('0.00'))
    placed_at: pg.Col[pg.Timestamp] = pg.col(default=pg.now())


class RoomAmenity(pg.Table, schema='public'):
    room_amenity_id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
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
        'room': pgm.TableMapping(target='room', columns={'category_id': 'room_category_type_id', 'id': 'room_id'}, pk_strategy=pgm.enums.PkStrategy.RENAME, migrate_serial_to_identity=True),
        'room_amenity': pgm.TableMapping(target='room_amenity', columns={'id': 'room_amenity_id'}, pk_strategy=pgm.enums.PkStrategy.RENAME, migrate_serial_to_identity=True),
        'room_category': pgm.TableMapping(target='room_category_type', columns={'id': 'room_category_type_id'}, as_type_table=True, pk_strategy=pgm.enums.PkStrategy.RENAME),
    },
    ignore_tables=frozenset({'migration'}),
)


APP = pgm.MigrationApp(tables=(RoomCategoryType, Amenity, Dormitory, Room, RoomAmenity), ignore_tables=frozenset({'migration'}))
```

</details>

<details class="contender" data-label="Complete Original Models (Piccolo ORM)" markdown="1">
<summary>Complete Original Models (Piccolo ORM)</summary>

```python title="tests/integration/migrations/onboarding/frameworks/06_piccolo/source.py.txt"
from piccolo.columns import Boolean, ForeignKey, Numeric, Timestamp, Varchar
from piccolo.table import Table


class RoomCategory(Table, tablename="room_category"):
    code = Varchar(length=32, unique=True)


class Dormitory(Table, tablename="dormitory"):
    email = Varchar(length=120, unique=True)
    is_active = Boolean(default=True)
    created_at = Timestamp()


class Amenity(Table, tablename="amenity"):
    name = Varchar(length=64, unique=True)


class Room(Table, tablename=room):
    dormitory_id = ForeignKey(references=Dormitory)
    category_id = ForeignKey(references=RoomCategory)
    nightly_eur = Numeric(digits=(10, 2), default=0)
    placed_at = Timestamp()


class RoomAmenity(Table, tablename="room_amenity"):
    room_id = ForeignKey(references=Room)
    amenity_id = ForeignKey(references=Amenity)
```

</details>

<details class="contender" data-label="PostgreSQL DDL (schema.sql)" markdown="1">
<summary>PostgreSQL DDL (schema.sql)</summary>

```sql title="tests/integration/migrations/onboarding/frameworks/06_piccolo/schema.sql"
CREATE TABLE migration (
    id SERIAL NOT NULL PRIMARY KEY,
    name VARCHAR(200) NOT NULL,
    ran_on TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE room_category (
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
    category_id INTEGER NOT NULL REFERENCES room_category(id),
    nightly_eur NUMERIC(10, 2) NOT NULL DEFAULT 0.00,
    placed_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT now()
);

CREATE TABLE room_amenity (
    id SERIAL NOT NULL PRIMARY KEY,
    room_id INTEGER NOT NULL REFERENCES room(id) ON DELETE CASCADE,
    amenity_id INTEGER NOT NULL REFERENCES amenity(id) ON DELETE CASCADE,
    UNIQUE (room_id, amenity_id)
);
```

</details>

<details class="contender" data-label="Live Seed Data (seed.sql)" markdown="1">
<summary>Live Seed Data (seed.sql)</summary>

```sql title="tests/integration/migrations/onboarding/frameworks/06_piccolo/seed.sql"
INSERT INTO migration (name) VALUES ('2026-11-28T12:00:00:000000');
INSERT INTO room_category (id, code) VALUES (1, 'bunk'), (2, 'pod'), (3, 'private');
INSERT INTO dormitory (email) VALUES ('fiona@example.com');
INSERT INTO amenity (name) VALUES ('piccolo');
INSERT INTO room (dormitory_id, category_id, nightly_eur) VALUES (1, 1, 64.00);
INSERT INTO room_amenity (room_id, amenity_id) VALUES (1, 1);
```

</details>
<!-- /dorm:assimilation-case -->

## 2. Live catalog audit

Notice zero `TABLE_NAME_PLURAL` findings — only PK renames, `SERIAL` metadata, naive `TIMESTAMP_WITHOUT_TZ` info notices, and unindexed FKs.

<!-- dorm:assimilation-case frameworks/06_piccolo audit -->
<div class="dorm-audit">
<div class="dorm-audit__head">
<div><span class="dorm-pill dorm-pill--ok">migratable · exit 0</span></div>
<div class="dorm-audit__summary"><span class="dorm-pill dorm-pill--primary">5 migration</span><span class="dorm-pill dorm-pill--warn">3 unmanaged</span><span class="dorm-pill dorm-pill--muted">12 info</span></div>
</div>
<ul class="dorm-audit__list">
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_NAME_MISMATCH</span></div><span class="dorm-audit__target">amenity · id</span></div><div class="dorm-audit__detail">Table &#x27;amenity&#x27; PK is &#x27;id&#x27; instead of &#x27;amenity_id&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_NAME_MISMATCH</span></div><span class="dorm-audit__target">dormitory · id</span></div><div class="dorm-audit__detail">Table &#x27;dormitory&#x27; PK is &#x27;id&#x27; instead of &#x27;dormitory_id&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_NAME_MISMATCH</span></div><span class="dorm-audit__target">room · id</span></div><div class="dorm-audit__detail">Table &#x27;room&#x27; PK is &#x27;id&#x27; instead of &#x27;room_id&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_NAME_MISMATCH</span></div><span class="dorm-audit__target">room_amenity · id</span></div><div class="dorm-audit__detail">Table &#x27;room_amenity&#x27; PK is &#x27;id&#x27; instead of &#x27;room_amenity_id&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_NAME_MISMATCH</span></div><span class="dorm-audit__target">room_category · id</span></div><div class="dorm-audit__detail">Table &#x27;room_category&#x27; PK is &#x27;id&#x27; instead of &#x27;room_category_id&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--warn">UNMANAGED</span><span class="dorm-audit__code">EXTENSION_PRESENT</span></div><span class="dorm-audit__target">btree_gist</span></div><div class="dorm-audit__detail">Extension &#x27;btree_gist&#x27; is installed in schema &#x27;public&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--warn">UNMANAGED</span><span class="dorm-audit__code">EXTENSION_PRESENT</span></div><span class="dorm-audit__target">pg_stat_statements</span></div><div class="dorm-audit__detail">Extension &#x27;pg_stat_statements&#x27; is installed in schema &#x27;public&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--warn">UNMANAGED</span><span class="dorm-audit__code">EXTENSION_PRESENT</span></div><span class="dorm-audit__target">pg_trgm</span></div><div class="dorm-audit__detail">Extension &#x27;pg_trgm&#x27; is installed in schema &#x27;public&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">UNINDEXED_FK</span></div><span class="dorm-audit__target">room · room_category_id_fkey, room_dormitory_id_fkey</span></div><div class="dorm-audit__detail">2 FK(s) on room ((category_id), (dormitory_id)) lack a covering B-tree index; adoption adds FK indexes automatically.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">UNINDEXED_FK</span></div><span class="dorm-audit__target">room_amenity · room_amenity_amenity_id_fkey</span></div><div class="dorm-audit__detail">1 FK(s) on room_amenity ((amenity_id)) lack a covering B-tree index; adoption adds FK indexes automatically.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">SERIAL_COLUMN</span></div><span class="dorm-audit__target">amenity · id</span></div><div class="dorm-audit__detail">Column amenity.id uses owned SERIAL sequence default (nextval(&#x27;amenity_id_seq&#x27;::regclass)).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">SERIAL_COLUMN</span></div><span class="dorm-audit__target">dormitory · id</span></div><div class="dorm-audit__detail">Column dormitory.id uses owned SERIAL sequence default (nextval(&#x27;dormitory_id_seq&#x27;::regclass)).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">SERIAL_COLUMN</span></div><span class="dorm-audit__target">room · id</span></div><div class="dorm-audit__detail">Column room.id uses owned SERIAL sequence default (nextval(&#x27;room_id_seq&#x27;::regclass)).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">SERIAL_COLUMN</span></div><span class="dorm-audit__target">room_amenity · id</span></div><div class="dorm-audit__detail">Column room_amenity.id uses owned SERIAL sequence default (nextval(&#x27;room_amenity_id_seq&#x27;::regclass)).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">SERIAL_COLUMN</span></div><span class="dorm-audit__target">room_category · id</span></div><div class="dorm-audit__detail">Column room_category.id uses owned SERIAL sequence default (nextval(&#x27;room_category_id_seq&#x27;::regclass)).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">TYPE_TABLE_CANDIDATE</span></div><span class="dorm-audit__target">amenity</span></div><div class="dorm-audit__detail">Table &#x27;amenity&#x27; looks like a lookup table (Single integer PK + unique character varying(64) <code>name</code>, referenced by room_amenity.)</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">TYPE_TABLE_CANDIDATE</span></div><span class="dorm-audit__target">dormitory</span></div><div class="dorm-audit__detail">Table &#x27;dormitory&#x27; looks like a lookup table (Single integer PK + unique character varying(120) <code>email</code>, referenced by room.)</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">TYPE_TABLE_CANDIDATE</span></div><span class="dorm-audit__target">room_category</span></div><div class="dorm-audit__detail">Table &#x27;room_category&#x27; looks like a lookup table (Single integer PK + unique character varying(32) <code>code</code>, referenced by room.)</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">TIMESTAMP_WITHOUT_TZ</span></div><span class="dorm-audit__target">dormitory · created_at</span></div><div class="dorm-audit__detail">Column dormitory.created_at uses TIMESTAMP WITHOUT TIME ZONE.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">TIMESTAMP_WITHOUT_TZ</span></div><span class="dorm-audit__target">room · placed_at</span></div><div class="dorm-audit__detail">Column room.placed_at uses TIMESTAMP WITHOUT TIME ZONE.</div></li>
</ul>
</div>

<details class="wire" markdown="1">
<summary>Inspect raw machine-readable audit JSON (tests/integration/migrations/onboarding/frameworks/06_piccolo/__captured__/audit.json)</summary>

```json
{
  "counts": {
    "blocker": 0,
    "info": 12,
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
      "code": "PK_NAME_MISMATCH",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Table 'room_amenity' PK is 'id' instead of 'room_amenity_id'.",
      "object_kind": "primary_key",
      "object_name": "id",
      "severity": "migration_required",
      "suggestion": "Rename single int/UUID PK to `<table_name>_id`, or add surrogate PK.",
      "table": "room_amenity"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "PK_NAME_MISMATCH",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Table 'room_category' PK is 'id' instead of 'room_category_id'.",
      "object_kind": "primary_key",
      "object_name": "id",
      "severity": "migration_required",
      "suggestion": "Rename single int/UUID PK to `<table_name>_id`, or add surrogate PK.",
      "table": "room_category"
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
      "category": "indexes",
      "code": "UNINDEXED_FK",
      "doc_anchor": "constraints-and-indexes",
      "message": "2 FK(s) on room ((category_id), (dormitory_id)) lack a covering B-tree index; adoption adds FK indexes automatically.",
      "object_kind": "foreign_key",
      "object_name": "room_category_id_fkey, room_dormitory_id_fkey",
      "severity": "info",
      "suggestion": "Assimilation plans online `CREATE INDEX CONCURRENTLY` for uncovered FKs.",
      "table": "room"
    },
    {
      "auto_fixable": true,
      "category": "indexes",
      "code": "UNINDEXED_FK",
      "doc_anchor": "constraints-and-indexes",
      "message": "1 FK(s) on room_amenity ((amenity_id)) lack a covering B-tree index; adoption adds FK indexes automatically.",
      "object_kind": "foreign_key",
      "object_name": "room_amenity_amenity_id_fkey",
      "severity": "info",
      "suggestion": "Assimilation plans online `CREATE INDEX CONCURRENTLY` for uncovered FKs.",
      "table": "room_amenity"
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
      "message": "Column room_amenity.id uses owned SERIAL sequence default (nextval('room_amenity_id_seq'::regclass)).",
      "object_kind": "column",
      "object_name": "id",
      "severity": "info",
      "suggestion": "Assimilate upgrades SERIAL PKs to IDENTITY without rewriting the table.",
      "table": "room_amenity"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "SERIAL_COLUMN",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Column room_category.id uses owned SERIAL sequence default (nextval('room_category_id_seq'::regclass)).",
      "object_kind": "column",
      "object_name": "id",
      "severity": "info",
      "suggestion": "Assimilate upgrades SERIAL PKs to IDENTITY without rewriting the table.",
      "table": "room_category"
    },
    {
      "auto_fixable": true,
      "category": "type_table",
      "code": "TYPE_TABLE_CANDIDATE",
      "doc_anchor": "type-table-namespace",
      "message": "Table 'amenity' looks like a lookup table (Single integer PK + unique character varying(64) `name`, referenced by room_amenity.)",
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
      "message": "Table 'room_category' looks like a lookup table (Single integer PK + unique character varying(32) `code`, referenced by room.)",
      "object_kind": "table",
      "object_name": "room_category",
      "severity": "info",
      "suggestion": "Review candidate; pass `--type-table <table>` or `as_type_table=True` to promote.",
      "table": "room_category"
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
    "migration"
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
      "reason": "Single integer PK + unique character varying(64) `name`, referenced by room_amenity.",
      "referencing_tables": [
        "room_amenity"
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
      "table": "room_category"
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

Because `account`, `order`, `tag`, and `room_amenity` already use singular names, Phase 2 is remarkably compact (only 7 metadata-only statements) and Phase 4 builds the three missing FK indexes `CONCURRENTLY`.

<!-- dorm:assimilation-case frameworks/06_piccolo plan -->
```sql title="Generated by pgdorm adopt-plan --format sql · tests/integration/migrations/onboarding/frameworks/06_piccolo/__captured__/plan.sql"
-- pgdorm Assimilation Plan: <UTC_VER>_06_piccolo (06_piccolo)
-- Checksum: <CHECKSUM>
-- Ignored tables: migration
-- Preserved unmanaged objects: 3

-- ===========================================================================
-- PHASE 2 (TRANSACTIONAL DDL): Atomic pgdorm compiled schema assimilation
-- ===========================================================================
BEGIN;

-- (Optional PRE-DDL hook: DROP blocking views/matviews here)

-- [1] (ACCESS EXCLUSIVE) Rename table room_category -> room_category_type
ALTER TABLE public.room_category
  RENAME TO room_category_type;
-- [2] (ACCESS EXCLUSIVE) Rename column amenity.id -> amenity_id
ALTER TABLE public.amenity
  RENAME COLUMN id TO amenity_id;
-- [3] (ACCESS EXCLUSIVE) Rename column dormitory.id -> dormitory_id
ALTER TABLE public.dormitory
  RENAME COLUMN id TO dormitory_id;
-- [4] (ACCESS EXCLUSIVE) Rename column room.category_id -> room_category_type_id
ALTER TABLE public.room
  RENAME COLUMN category_id TO room_category_type_id;
-- [5] (ACCESS EXCLUSIVE) Rename column room.id -> room_id
ALTER TABLE public.room
  RENAME COLUMN id TO room_id;
-- [6] (ACCESS EXCLUSIVE) Rename column room_amenity.id -> room_amenity_id
ALTER TABLE public.room_amenity
  RENAME COLUMN id TO room_amenity_id;
-- [7] (ACCESS EXCLUSIVE) Rename column room_category_type.id -> room_category_type_id
ALTER TABLE public.room_category_type
  RENAME COLUMN id TO room_category_type_id;
-- [8] (ACCESS EXCLUSIVE) Drop default on amenity.amenity_id
ALTER TABLE public.amenity
  ALTER COLUMN amenity_id DROP DEFAULT;
-- [9] (ACCESS EXCLUSIVE) Add identity on amenity.amenity_id
ALTER TABLE public.amenity
  ALTER COLUMN amenity_id ADD GENERATED BY DEFAULT AS IDENTITY (START WITH 2 INCREMENT BY 1 MINVALUE 1 MAXVALUE 2147483647 CACHE 1 NO CYCLE);
-- [10] (ACCESS EXCLUSIVE) Drop sequence public.amenity_id_seq
DROP SEQUENCE IF EXISTS public.amenity_id_seq;
-- [11] (ACCESS EXCLUSIVE) Rename constraint amenity_id_not_null to nn_elzgpafq on amenity
ALTER TABLE public.amenity
  RENAME CONSTRAINT amenity_id_not_null TO nn_elzgpafq;
-- [12] (ACCESS EXCLUSIVE) Rename constraint amenity_pkey to pk_aqquxojc on amenity
ALTER TABLE public.amenity
  RENAME CONSTRAINT amenity_pkey TO pk_aqquxojc;
-- [13] (ACCESS EXCLUSIVE) Rename constraint amenity_name_key to uq_fpcztxdw on amenity
ALTER TABLE public.amenity
  RENAME CONSTRAINT amenity_name_key TO uq_fpcztxdw;
-- [14] (ACCESS EXCLUSIVE) Drop default on dormitory.dormitory_id
ALTER TABLE public.dormitory
  ALTER COLUMN dormitory_id DROP DEFAULT;
-- [15] (ACCESS EXCLUSIVE) Add identity on dormitory.dormitory_id
ALTER TABLE public.dormitory
  ALTER COLUMN dormitory_id ADD GENERATED BY DEFAULT AS IDENTITY (START WITH 2 INCREMENT BY 1 MINVALUE 1 MAXVALUE 2147483647 CACHE 1 NO CYCLE);
-- [16] (ACCESS EXCLUSIVE) Drop sequence public.dormitory_id_seq
DROP SEQUENCE IF EXISTS public.dormitory_id_seq;
-- [17] (ACCESS EXCLUSIVE) Rename constraint dormitory_id_not_null to nn_awafyvcn on dormitory
ALTER TABLE public.dormitory
  RENAME CONSTRAINT dormitory_id_not_null TO nn_awafyvcn;
-- [18] (ACCESS EXCLUSIVE) Rename constraint dormitory_pkey to pk_urpuwojh on dormitory
ALTER TABLE public.dormitory
  RENAME CONSTRAINT dormitory_pkey TO pk_urpuwojh;
-- [19] (ACCESS EXCLUSIVE) Rename constraint dormitory_email_key to uq_vramphnt on dormitory
ALTER TABLE public.dormitory
  RENAME CONSTRAINT dormitory_email_key TO uq_vramphnt;
-- [20] (ACCESS EXCLUSIVE) Drop default on room.room_id
ALTER TABLE public.room
  ALTER COLUMN room_id DROP DEFAULT;
-- [21] (ACCESS EXCLUSIVE) Add identity on room.room_id
ALTER TABLE public.room
  ALTER COLUMN room_id ADD GENERATED BY DEFAULT AS IDENTITY (START WITH 2 INCREMENT BY 1 MINVALUE 1 MAXVALUE 2147483647 CACHE 1 NO CYCLE);
-- [22] (ACCESS EXCLUSIVE) Drop sequence public.room_id_seq
DROP SEQUENCE IF EXISTS public.room_id_seq;
-- [23] (ACCESS EXCLUSIVE) Rename constraint room_id_not_null to nn_apdrykpj on room
ALTER TABLE public.room
  RENAME CONSTRAINT room_id_not_null TO nn_apdrykpj;
-- [24] (ACCESS EXCLUSIVE) Rename constraint room_category_id_not_null1 to nn_fdvlgmpk on room
ALTER TABLE public.room
  RENAME CONSTRAINT room_category_id_not_null1 TO nn_fdvlgmpk;
-- [25] (ACCESS EXCLUSIVE) Rename constraint room_pkey to pk_firfkjph on room
ALTER TABLE public.room
  RENAME CONSTRAINT room_pkey TO pk_firfkjph;
-- [26] (ACCESS EXCLUSIVE) Rename constraint room_category_id_fkey to fk_bychcyoy on room
ALTER TABLE public.room
  RENAME CONSTRAINT room_category_id_fkey TO fk_bychcyoy;
-- [27] (ACCESS EXCLUSIVE) Rename constraint room_dormitory_id_fkey to fk_jwckuaya on room
ALTER TABLE public.room
  RENAME CONSTRAINT room_dormitory_id_fkey TO fk_jwckuaya;
-- [28] (ACCESS EXCLUSIVE) Drop default on room_amenity.room_amenity_id
ALTER TABLE public.room_amenity
  ALTER COLUMN room_amenity_id DROP DEFAULT;
-- [29] (ACCESS EXCLUSIVE) Add identity on room_amenity.room_amenity_id
ALTER TABLE public.room_amenity
  ALTER COLUMN room_amenity_id ADD GENERATED BY DEFAULT AS IDENTITY (START WITH 2 INCREMENT BY 1 MINVALUE 1 MAXVALUE 2147483647 CACHE 1 NO CYCLE);
-- [30] (ACCESS EXCLUSIVE) Drop sequence public.room_amenity_id_seq
DROP SEQUENCE IF EXISTS public.room_amenity_id_seq;
-- [31] (ACCESS EXCLUSIVE) Rename constraint room_amenity_id_not_null to nn_emgftkft on room_amenity
ALTER TABLE public.room_amenity
  RENAME CONSTRAINT room_amenity_id_not_null TO nn_emgftkft;
-- [32] (ACCESS EXCLUSIVE) Rename constraint room_amenity_pkey to pk_xudslugu on room_amenity
ALTER TABLE public.room_amenity
  RENAME CONSTRAINT room_amenity_pkey TO pk_xudslugu;
-- [33] (ACCESS EXCLUSIVE) Rename constraint room_amenity_amenity_id_fkey to fk_vuwedsry on room_amenity
ALTER TABLE public.room_amenity
  RENAME CONSTRAINT room_amenity_amenity_id_fkey TO fk_vuwedsry;
-- [34] (ACCESS EXCLUSIVE) Rename constraint room_amenity_room_id_fkey to fk_oghwrars on room_amenity
ALTER TABLE public.room_amenity
  RENAME CONSTRAINT room_amenity_room_id_fkey TO fk_oghwrars;
-- [35] (ACCESS EXCLUSIVE) Rename constraint room_amenity_room_id_amenity_id_key to uq_wqgooyto on room_amenity
ALTER TABLE public.room_amenity
  RENAME CONSTRAINT room_amenity_room_id_amenity_id_key TO uq_wqgooyto;
-- [36] (ACCESS EXCLUSIVE) Drop default on room_category_type.room_category_type_id
ALTER TABLE public.room_category_type
  ALTER COLUMN room_category_type_id DROP DEFAULT;
-- [37] (ACCESS EXCLUSIVE) Rename constraint room_category_id_not_null to nn_wadehbrx on room_category_type
ALTER TABLE public.room_category_type
  RENAME CONSTRAINT room_category_id_not_null TO nn_wadehbrx;
-- [38] (ACCESS EXCLUSIVE) Alter column type room_category_type.code -> text
ALTER TABLE public.room_category_type
  ALTER COLUMN code TYPE TEXT;
-- [39] (ACCESS EXCLUSIVE) Rename constraint room_category_code_not_null to nn_tcluijbm on room_category_type
ALTER TABLE public.room_category_type
  RENAME CONSTRAINT room_category_code_not_null TO nn_tcluijbm;
-- [40] (ACCESS EXCLUSIVE) Rename constraint room_category_pkey to pk_isqnmxfy on room_category_type
ALTER TABLE public.room_category_type
  RENAME CONSTRAINT room_category_pkey TO pk_isqnmxfy;
-- [41] (ACCESS EXCLUSIVE) Rename constraint room_category_code_key to uq_wzwrddnw on room_category_type
ALTER TABLE public.room_category_type
  RENAME CONSTRAINT room_category_code_key TO uq_wzwrddnw;

COMMIT;

-- ===========================================================================
-- PHASE 4 (POST-COMMIT ONLINE / AUTOCOMMIT): CONCURRENTLY & VALIDATE steps
-- Run outside any BEGIN ... COMMIT block (or call pgm.finalize_external()).
-- ===========================================================================
-- [post-1] (SHARE UPDATE EXCLUSIVE) Create index ix_ahydnlmb on room
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_ahydnlmb
  ON public.room (dormitory_id);
-- [post-2] (SHARE UPDATE EXCLUSIVE) Create index ix_hmmggazq on room
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_hmmggazq
  ON public.room (room_category_type_id);
-- [post-3] (SHARE UPDATE EXCLUSIVE) Create index ix_eadqxiwf on room_amenity
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_eadqxiwf
  ON public.room_amenity (amenity_id);
-- [post-4] (NONE) Seed new TypeTable rows for room_category_type
-- (Parameterized query executed automatically by pgm.finalize_external())
INSERT INTO public.room_category_type (room_category_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6)
ON CONFLICT (room_category_type_id) DO NOTHING;
```
<!-- /dorm:assimilation-case -->

## 4. Apply directly with `upgrade_schema()`

With zero unmanaged view dependencies, apply `ap.plan.ops` via `pgm.Migration` + `pgm.upgrade_schema(..., allow_breaking=True, allow_destructive=True, ignore_tables=APP.ignore_tables)` (same pattern as [SQLAlchemy Step 4](sqlalchemy.md#4-apply-directly-with-upgrade_schema)), then verify zero drift with `pgdorm ... status`.

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Tortoise ORM](tortoise.md) | [Peewee →](peewee.md) |
<!-- /dorm:nav -->
