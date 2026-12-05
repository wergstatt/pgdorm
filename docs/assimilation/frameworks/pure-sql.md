# Assimilating Pure SQL

[← Assimilation hub](../index.md) · **Live test fixture:** [`frameworks/01_pure_sql/`](../../../tests/integration/migrations/onboarding/frameworks/01_pure_sql/schema.sql)

Hand-written PostgreSQL schemas often combine everything at once: plural table names, bare `id BIGSERIAL` primary keys, unindexed foreign keys, composite-PK join tables, specialized `GIN` indexes on `JSONB`, and reporting views. Here is how `pgdorm` assimilates our shared **Elephant Dormitory** schema while keeping the `GIN` index intact and updating `v_open_rooms` atomically inside one transaction.

## 1. Before & After — Table-by-Table Schema Comparison

Running `pgdorm --dsn "$DATABASE_URL" scaffold --type-table room_categories` reads the live `(id, code)` rows from `room_categories` over a zero-raw-SQL query and emits compliant Python models, `ADOPTION_MAP`, and `APP`. Every original PostgreSQL table lines up directly beside its scaffolded `pgdorm` class below:

<!-- dorm:assimilation-case frameworks/01_pure_sql compare -->
<div class="dorm-compare" markdown="1">
<div class="dorm-compare__head" aria-hidden="true">
<div class="dorm-compare__col-head dorm-compare__col-head--before">Before · Pure SQL</div>
<div class="dorm-compare__col-head dorm-compare__col-head--after">After · pgdorm (scaffolded)</div>
</div>

<div class="dorm-compare__row" markdown="1">
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>room_categories</code> → <code>room_category_type</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--ok">TypeTable + IntEnum</span><span class="dorm-pill dorm-pill--primary">id → room_category_type_id</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · Pure SQL</div>

```sql
CREATE TABLE room_categories (
    id INTEGER PRIMARY KEY,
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
    PRIVATE = 3
```

</div>
</div>

<div class="dorm-compare__row" markdown="1">
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>amenities</code> → <code>amenity</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--ok">SERIAL → IDENTITY</span><span class="dorm-pill dorm-pill--primary">id → amenity_id</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · Pure SQL</div>

```sql
CREATE TABLE amenities (
    id BIGSERIAL PRIMARY KEY,
    name VARCHAR(64) NOT NULL UNIQUE
);
```

</div>
<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">After · pgdorm (scaffolded)</div>

```python
class Amenity(pg.Table, schema='public'):
    amenity_id: pg.Col[int] = pg.pk(default=pg.identity())
    name: pg.Col[str] = pg.col(max_len=64, unique=True)
```

</div>
</div>

<div class="dorm-compare__row" markdown="1">
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>dormitories</code> → <code>dormitory</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--ok">SERIAL → IDENTITY</span><span class="dorm-pill dorm-pill--primary">id → dormitory_id</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · Pure SQL</div>

```sql
CREATE TABLE dormitories (
    id BIGSERIAL PRIMARY KEY,
    email VARCHAR(120) NOT NULL UNIQUE,
    is_active BOOLEAN NOT NULL DEFAULT true,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
```

</div>
<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">After · pgdorm (scaffolded)</div>

```python
class Dormitory(pg.Table, schema='public'):
    dormitory_id: pg.Col[int] = pg.pk(default=pg.identity())
    email: pg.Col[str] = pg.col(max_len=120, unique=True)
    is_active: pg.Col[bool] = pg.col(default=True)
    created_at: pg.Col[datetime] = pg.created_at()
```

</div>
</div>

<div class="dorm-compare__row" markdown="1">
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>rooms</code> → <code>room</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--ok">SERIAL → IDENTITY</span><span class="dorm-pill dorm-pill--primary">category_id → room_category_type_id</span><span class="dorm-pill dorm-pill--primary">id → room_id</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · Pure SQL</div>

```sql
CREATE TABLE rooms (
    id BIGSERIAL PRIMARY KEY,
    dormitory_id BIGINT NOT NULL REFERENCES dormitories(id) ON DELETE CASCADE,
    category_id INTEGER NOT NULL REFERENCES room_categories(id),
    nightly_eur NUMERIC(10, 2) NOT NULL DEFAULT 0.00,
    meta JSONB NOT NULL DEFAULT '{}'::jsonb,
    placed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_rooms_meta_gin ON rooms USING gin (meta);
```

</div>
<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">After · pgdorm (scaffolded)</div>

```python
class Room(pg.Table, schema='public'):
    room_id: pg.Col[int] = pg.pk(default=pg.identity())
    dormitory_id: pg.Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    room_category_type_id: pg.Col[RoomCategoryType] = pg.fk(RoomCategoryType, on_delete=pg.enums.OnDelete.NO_ACTION)
    nightly_eur: pg.Col[Decimal] = pg.col(precision=10, scale=2, default=Decimal('0.00'))
    meta: pg.Col[pg.Jsonb[pg.JsonValue]] = pg.col(index=True, default={})
    placed_at: pg.Col[datetime] = pg.col(default=pg.now())
```

</div>
</div>

<div class="dorm-compare__row" markdown="1">
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>room_amenities</code> → <code>room_amenity</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--primary">+ room_amenity_id IDENTITY</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · Pure SQL</div>

```sql
CREATE TABLE room_amenities (
    room_id BIGINT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    amenity_id BIGINT NOT NULL REFERENCES amenities(id) ON DELETE CASCADE,
    PRIMARY KEY (room_id, amenity_id)
);
```

</div>
<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">After · pgdorm (scaffolded)</div>

```python
class RoomAmenity(pg.Table, schema='public'):
    room_amenity_id: pg.Col[int] = pg.pk(default=pg.identity())
    room_id: pg.Col[int] = pg.fk(Room, on_delete=pg.enums.OnDelete.CASCADE)
    amenity_id: pg.Col[int] = pg.fk(Amenity, on_delete=pg.enums.OnDelete.CASCADE)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.Unique(cls.room_id, cls.amenity_id),
        )
```

</div>
</div>

<div class="dorm-compare__row" markdown="1">
<div class="dorm-compare__bar"><span class="dorm-compare__title">Unmanaged PostgreSQL objects</span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--warn">Preserved outside pgdorm</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · PostgreSQL DDL</div>

```sql
CREATE VIEW v_open_rooms AS
SELECT r.id, a.email, r.nightly_eur
FROM rooms r
JOIN dormitories a ON a.id = r.dormitory_id
JOIN room_categories s ON s.id = r.category_id
WHERE s.code = 'bunk';
```

</div>
<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">After · pgdorm (scaffolded)</div>

<div class="dorm-compare__note dorm-compare__note--warn"><p><strong>Preserved untouched</strong> outside <code>_pgdorm</code>. Live definitions are exported in <code>audit-schema --json</code>; views referencing renamed tables are dropped and recreated atomically inside Phase 3 via <code>execute_plan_tx()</code>.</p></div>

</div>
</div>

</div>

<details class="contender" data-label="Complete app/models.py (with ADOPTION_MAP & APP)" markdown="1">
<summary>Complete app/models.py (with ADOPTION_MAP & APP)</summary>

```python title="Generated by pgdorm scaffold · tests/integration/migrations/onboarding/frameworks/01_pure_sql/__captured__/scaffold.py.txt"
from datetime import datetime
from decimal import Decimal

import pgdorm as pg
import pgdorm.migrate as pgm


class RoomCategoryType(pg.TypeTable, schema='public'):
    BUNK = 1
    POD = 2
    PRIVATE = 3


class Amenity(pg.Table, schema='public'):
    amenity_id: pg.Col[int] = pg.pk(default=pg.identity())
    name: pg.Col[str] = pg.col(max_len=64, unique=True)


class Dormitory(pg.Table, schema='public'):
    dormitory_id: pg.Col[int] = pg.pk(default=pg.identity())
    email: pg.Col[str] = pg.col(max_len=120, unique=True)
    is_active: pg.Col[bool] = pg.col(default=True)
    created_at: pg.Col[datetime] = pg.created_at()


class Room(pg.Table, schema='public'):
    room_id: pg.Col[int] = pg.pk(default=pg.identity())
    dormitory_id: pg.Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    room_category_type_id: pg.Col[RoomCategoryType] = pg.fk(RoomCategoryType, on_delete=pg.enums.OnDelete.NO_ACTION)
    nightly_eur: pg.Col[Decimal] = pg.col(precision=10, scale=2, default=Decimal('0.00'))
    meta: pg.Col[pg.Jsonb[pg.JsonValue]] = pg.col(index=True, default={})
    placed_at: pg.Col[datetime] = pg.col(default=pg.now())


class RoomAmenity(pg.Table, schema='public'):
    room_amenity_id: pg.Col[int] = pg.pk(default=pg.identity())
    room_id: pg.Col[int] = pg.fk(Room, on_delete=pg.enums.OnDelete.CASCADE)
    amenity_id: pg.Col[int] = pg.fk(Amenity, on_delete=pg.enums.OnDelete.CASCADE)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.Unique(cls.room_id, cls.amenity_id),
        )


ADOPTION_MAP = pgm.AdoptionMap(
    tables={
        'amenities': pgm.TableMapping(target='amenity', columns={'id': 'amenity_id'}, pk_strategy=pgm.enums.PkStrategy.RENAME, migrate_serial_to_identity=True),
        'dormitories': pgm.TableMapping(target='dormitory', columns={'id': 'dormitory_id'}, pk_strategy=pgm.enums.PkStrategy.RENAME, migrate_serial_to_identity=True),
        'room_amenities': pgm.TableMapping(target='room_amenity', pk_strategy=pgm.enums.PkStrategy.ADD_SURROGATE),
        'room_categories': pgm.TableMapping(target='room_category_type', columns={'id': 'room_category_type_id'}, as_type_table=True, pk_strategy=pgm.enums.PkStrategy.RENAME),
        'rooms': pgm.TableMapping(target='room', columns={'category_id': 'room_category_type_id', 'id': 'room_id'}, pk_strategy=pgm.enums.PkStrategy.RENAME, migrate_serial_to_identity=True),
    },
)


APP = pgm.MigrationApp(tables=(RoomCategoryType, Amenity, Dormitory, Room, RoomAmenity))
```

</details>

<details class="contender" data-label="PostgreSQL DDL (schema.sql)" markdown="1">
<summary>PostgreSQL DDL (schema.sql)</summary>

```sql title="tests/integration/migrations/onboarding/frameworks/01_pure_sql/schema.sql"
CREATE TABLE room_categories (
    id INTEGER PRIMARY KEY,
    code VARCHAR(32) NOT NULL UNIQUE
);

CREATE TABLE dormitories (
    id BIGSERIAL PRIMARY KEY,
    email VARCHAR(120) NOT NULL UNIQUE,
    is_active BOOLEAN NOT NULL DEFAULT true,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE rooms (
    id BIGSERIAL PRIMARY KEY,
    dormitory_id BIGINT NOT NULL REFERENCES dormitories(id) ON DELETE CASCADE,
    category_id INTEGER NOT NULL REFERENCES room_categories(id),
    nightly_eur NUMERIC(10, 2) NOT NULL DEFAULT 0.00,
    meta JSONB NOT NULL DEFAULT '{}'::jsonb,
    placed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_rooms_meta_gin ON rooms USING gin (meta);

CREATE TABLE amenities (
    id BIGSERIAL PRIMARY KEY,
    name VARCHAR(64) NOT NULL UNIQUE
);

CREATE TABLE room_amenities (
    room_id BIGINT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    amenity_id BIGINT NOT NULL REFERENCES amenities(id) ON DELETE CASCADE,
    PRIMARY KEY (room_id, amenity_id)
);

CREATE VIEW v_open_rooms AS
SELECT r.id, a.email, r.nightly_eur
FROM rooms r
JOIN dormitories a ON a.id = r.dormitory_id
JOIN room_categories s ON s.id = r.category_id
WHERE s.code = 'bunk';
```

</details>

<details class="contender" data-label="Live Seed Data (seed.sql)" markdown="1">
<summary>Live Seed Data (seed.sql)</summary>

```sql title="tests/integration/migrations/onboarding/frameworks/01_pure_sql/seed.sql"
INSERT INTO room_categories (id, code) VALUES (1, 'bunk'), (2, 'pod'), (3, 'private');
INSERT INTO dormitories (email) VALUES ('lisbon@dorm.example'), ('porto@dorm.example');
INSERT INTO rooms (dormitory_id, category_id, nightly_eur, meta)
VALUES (1, 1, 49.90, '{"channel": "web"}'), (2, 2, 120.00, '{"channel": "api"}');
INSERT INTO amenities (name) VALUES ('mud-spa'), ('heated-floor');
INSERT INTO room_amenities (room_id, amenity_id) VALUES (1, 1), (1, 2), (2, 2);
```

</details>
<!-- /dorm:assimilation-case -->

## 2. Live catalog audit (`pgdorm audit-schema`)

Notice how `audit-schema` simultaneously identifies every naming/key delta, surfaces `room_categories` as a `TYPE_TABLE_CANDIDATE`, classifies `idx_rooms_meta_gin` as an **unmanaged index** (protected from drops), and captures the live `pg_get_viewdef` SQL for `v_open_rooms`.

<!-- dorm:assimilation-case frameworks/01_pure_sql audit -->
<div class="dorm-audit">
<div class="dorm-audit__head">
<div><span class="dorm-pill dorm-pill--ok">migratable · exit 0</span></div>
<div class="dorm-audit__summary"><span class="dorm-pill dorm-pill--primary">10 migration</span><span class="dorm-pill dorm-pill--warn">4 unmanaged</span><span class="dorm-pill dorm-pill--muted">8 info</span></div>
</div>
<ul class="dorm-audit__list">
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">TABLE_NAME_PLURAL</span></div><span class="dorm-audit__target">amenities</span></div><div class="dorm-audit__detail">Table &#x27;amenities&#x27; appears plural; assimilate to singular snake_case.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">TABLE_NAME_PLURAL</span></div><span class="dorm-audit__target">dormitories</span></div><div class="dorm-audit__detail">Table &#x27;dormitories&#x27; appears plural; assimilate to singular snake_case.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">TABLE_NAME_PLURAL</span></div><span class="dorm-audit__target">room_amenities</span></div><div class="dorm-audit__detail">Table &#x27;room_amenities&#x27; appears plural; assimilate to singular snake_case.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">TABLE_NAME_PLURAL</span></div><span class="dorm-audit__target">room_categories</span></div><div class="dorm-audit__detail">Table &#x27;room_categories&#x27; appears plural; assimilate to singular snake_case.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">TABLE_NAME_PLURAL</span></div><span class="dorm-audit__target">rooms</span></div><div class="dorm-audit__detail">Table &#x27;rooms&#x27; appears plural; assimilate to singular snake_case.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_NAME_MISMATCH</span></div><span class="dorm-audit__target">amenities · id</span></div><div class="dorm-audit__detail">Table &#x27;amenities&#x27; PK is &#x27;id&#x27; instead of &#x27;amenities_id&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_NAME_MISMATCH</span></div><span class="dorm-audit__target">dormitories · id</span></div><div class="dorm-audit__detail">Table &#x27;dormitories&#x27; PK is &#x27;id&#x27; instead of &#x27;dormitories_id&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_COMPOSITE</span></div><span class="dorm-audit__target">room_amenities · room_id,amenity_id</span></div><div class="dorm-audit__detail">Table &#x27;room_amenities&#x27; uses composite PK (room_id, amenity_id).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_NAME_MISMATCH</span></div><span class="dorm-audit__target">room_categories · id</span></div><div class="dorm-audit__detail">Table &#x27;room_categories&#x27; PK is &#x27;id&#x27; instead of &#x27;room_categories_id&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_NAME_MISMATCH</span></div><span class="dorm-audit__target">rooms · id</span></div><div class="dorm-audit__detail">Table &#x27;rooms&#x27; PK is &#x27;id&#x27; instead of &#x27;rooms_id&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--warn">UNMANAGED</span><span class="dorm-audit__code">EXTENSION_PRESENT</span></div><span class="dorm-audit__target">btree_gist</span></div><div class="dorm-audit__detail">Extension &#x27;btree_gist&#x27; is installed in schema &#x27;public&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--warn">UNMANAGED</span><span class="dorm-audit__code">EXTENSION_PRESENT</span></div><span class="dorm-audit__target">pg_stat_statements</span></div><div class="dorm-audit__detail">Extension &#x27;pg_stat_statements&#x27; is installed in schema &#x27;public&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--warn">UNMANAGED</span><span class="dorm-audit__code">EXTENSION_PRESENT</span></div><span class="dorm-audit__target">pg_trgm</span></div><div class="dorm-audit__detail">Extension &#x27;pg_trgm&#x27; is installed in schema &#x27;public&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--warn">UNMANAGED</span><span class="dorm-audit__code">VIEW_PRESENT</span></div><span class="dorm-audit__target">v_open_rooms</span></div><div class="dorm-audit__detail">View &#x27;v_open_rooms&#x27; (depends on: dormitories, room_categories, rooms) is unmanaged by pgdorm.migrate.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">UNINDEXED_FK</span></div><span class="dorm-audit__target">room_amenities · room_amenities_amenity_id_fkey</span></div><div class="dorm-audit__detail">1 FK(s) on room_amenities ((amenity_id)) lack a covering B-tree index; adoption adds FK indexes automatically.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">UNINDEXED_FK</span></div><span class="dorm-audit__target">rooms · rooms_category_id_fkey, rooms_dormitory_id_fkey</span></div><div class="dorm-audit__detail">2 FK(s) on rooms ((category_id), (dormitory_id)) lack a covering B-tree index; adoption adds FK indexes automatically.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">SERIAL_COLUMN</span></div><span class="dorm-audit__target">amenities · id</span></div><div class="dorm-audit__detail">Column amenities.id uses owned SERIAL sequence default (nextval(&#x27;amenities_id_seq&#x27;::regclass)).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">SERIAL_COLUMN</span></div><span class="dorm-audit__target">dormitories · id</span></div><div class="dorm-audit__detail">Column dormitories.id uses owned SERIAL sequence default (nextval(&#x27;dormitories_id_seq&#x27;::regclass)).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">SERIAL_COLUMN</span></div><span class="dorm-audit__target">rooms · id</span></div><div class="dorm-audit__detail">Column rooms.id uses owned SERIAL sequence default (nextval(&#x27;rooms_id_seq&#x27;::regclass)).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">TYPE_TABLE_CANDIDATE</span></div><span class="dorm-audit__target">amenities</span></div><div class="dorm-audit__detail">Table &#x27;amenities&#x27; looks like a lookup table (Single bigint PK + unique character varying(64) <code>name</code>, referenced by room_amenities.)</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">TYPE_TABLE_CANDIDATE</span></div><span class="dorm-audit__target">dormitories</span></div><div class="dorm-audit__detail">Table &#x27;dormitories&#x27; looks like a lookup table (Single bigint PK + unique character varying(120) <code>email</code>, referenced by rooms.)</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">TYPE_TABLE_CANDIDATE</span></div><span class="dorm-audit__target">room_categories</span></div><div class="dorm-audit__detail">Table &#x27;room_categories&#x27; looks like a lookup table (Single integer PK + unique character varying(32) <code>code</code>, referenced by rooms.)</div></li>
</ul>
</div>

<details class="wire" markdown="1">
<summary>Inspect raw machine-readable audit JSON (tests/integration/migrations/onboarding/frameworks/01_pure_sql/__captured__/audit.json)</summary>

```json
{
  "counts": {
    "blocker": 0,
    "info": 8,
    "migration_required": 10,
    "unmanaged": 4
  },
  "findings": [
    {
      "auto_fixable": true,
      "category": "naming",
      "code": "TABLE_NAME_PLURAL",
      "doc_anchor": "table-naming",
      "message": "Table 'amenities' appears plural; assimilate to singular snake_case.",
      "object_kind": "table",
      "object_name": "amenities",
      "severity": "migration_required",
      "suggestion": "Rename table to singular snake_case via AdoptionMap.",
      "table": "amenities"
    },
    {
      "auto_fixable": true,
      "category": "naming",
      "code": "TABLE_NAME_PLURAL",
      "doc_anchor": "table-naming",
      "message": "Table 'dormitories' appears plural; assimilate to singular snake_case.",
      "object_kind": "table",
      "object_name": "dormitories",
      "severity": "migration_required",
      "suggestion": "Rename table to singular snake_case via AdoptionMap.",
      "table": "dormitories"
    },
    {
      "auto_fixable": true,
      "category": "naming",
      "code": "TABLE_NAME_PLURAL",
      "doc_anchor": "table-naming",
      "message": "Table 'room_amenities' appears plural; assimilate to singular snake_case.",
      "object_kind": "table",
      "object_name": "room_amenities",
      "severity": "migration_required",
      "suggestion": "Rename table to singular snake_case via AdoptionMap.",
      "table": "room_amenities"
    },
    {
      "auto_fixable": true,
      "category": "naming",
      "code": "TABLE_NAME_PLURAL",
      "doc_anchor": "table-naming",
      "message": "Table 'room_categories' appears plural; assimilate to singular snake_case.",
      "object_kind": "table",
      "object_name": "room_categories",
      "severity": "migration_required",
      "suggestion": "Rename table to singular snake_case via AdoptionMap.",
      "table": "room_categories"
    },
    {
      "auto_fixable": true,
      "category": "naming",
      "code": "TABLE_NAME_PLURAL",
      "doc_anchor": "table-naming",
      "message": "Table 'rooms' appears plural; assimilate to singular snake_case.",
      "object_kind": "table",
      "object_name": "rooms",
      "severity": "migration_required",
      "suggestion": "Rename table to singular snake_case via AdoptionMap.",
      "table": "rooms"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "PK_NAME_MISMATCH",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Table 'amenities' PK is 'id' instead of 'amenities_id'.",
      "object_kind": "primary_key",
      "object_name": "id",
      "severity": "migration_required",
      "suggestion": "Rename single int/UUID PK to `<table_name>_id`, or add surrogate PK.",
      "table": "amenities"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "PK_NAME_MISMATCH",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Table 'dormitories' PK is 'id' instead of 'dormitories_id'.",
      "object_kind": "primary_key",
      "object_name": "id",
      "severity": "migration_required",
      "suggestion": "Rename single int/UUID PK to `<table_name>_id`, or add surrogate PK.",
      "table": "dormitories"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "PK_COMPOSITE",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Table 'room_amenities' uses composite PK (room_id, amenity_id).",
      "object_kind": "primary_key",
      "object_name": "room_id,amenity_id",
      "severity": "migration_required",
      "suggestion": "Add surrogate `<table_name>_id` PK and demote composite PK to `pg.Unique(...)`.",
      "table": "room_amenities"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "PK_NAME_MISMATCH",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Table 'room_categories' PK is 'id' instead of 'room_categories_id'.",
      "object_kind": "primary_key",
      "object_name": "id",
      "severity": "migration_required",
      "suggestion": "Rename single int/UUID PK to `<table_name>_id`, or add surrogate PK.",
      "table": "room_categories"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "PK_NAME_MISMATCH",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Table 'rooms' PK is 'id' instead of 'rooms_id'.",
      "object_kind": "primary_key",
      "object_name": "id",
      "severity": "migration_required",
      "suggestion": "Rename single int/UUID PK to `<table_name>_id`, or add surrogate PK.",
      "table": "rooms"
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
      "auto_fixable": false,
      "category": "unmanaged",
      "code": "VIEW_PRESENT",
      "doc_anchor": "unmanaged-objects",
      "message": "View 'v_open_rooms' (depends on: dormitories, room_categories, rooms) is unmanaged by pgdorm.migrate.",
      "object_kind": "view",
      "object_name": "v_open_rooms",
      "severity": "unmanaged",
      "suggestion": "Use the external-TX bridge (`psycopg3`) to recreate impacted views atomically.",
      "table": null
    },
    {
      "auto_fixable": true,
      "category": "indexes",
      "code": "UNINDEXED_FK",
      "doc_anchor": "constraints-and-indexes",
      "message": "1 FK(s) on room_amenities ((amenity_id)) lack a covering B-tree index; adoption adds FK indexes automatically.",
      "object_kind": "foreign_key",
      "object_name": "room_amenities_amenity_id_fkey",
      "severity": "info",
      "suggestion": "Assimilation plans online `CREATE INDEX CONCURRENTLY` for uncovered FKs.",
      "table": "room_amenities"
    },
    {
      "auto_fixable": true,
      "category": "indexes",
      "code": "UNINDEXED_FK",
      "doc_anchor": "constraints-and-indexes",
      "message": "2 FK(s) on rooms ((category_id), (dormitory_id)) lack a covering B-tree index; adoption adds FK indexes automatically.",
      "object_kind": "foreign_key",
      "object_name": "rooms_category_id_fkey, rooms_dormitory_id_fkey",
      "severity": "info",
      "suggestion": "Assimilation plans online `CREATE INDEX CONCURRENTLY` for uncovered FKs.",
      "table": "rooms"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "SERIAL_COLUMN",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Column amenities.id uses owned SERIAL sequence default (nextval('amenities_id_seq'::regclass)).",
      "object_kind": "column",
      "object_name": "id",
      "severity": "info",
      "suggestion": "Assimilate upgrades SERIAL PKs to IDENTITY without rewriting the table.",
      "table": "amenities"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "SERIAL_COLUMN",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Column dormitories.id uses owned SERIAL sequence default (nextval('dormitories_id_seq'::regclass)).",
      "object_kind": "column",
      "object_name": "id",
      "severity": "info",
      "suggestion": "Assimilate upgrades SERIAL PKs to IDENTITY without rewriting the table.",
      "table": "dormitories"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "SERIAL_COLUMN",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Column rooms.id uses owned SERIAL sequence default (nextval('rooms_id_seq'::regclass)).",
      "object_kind": "column",
      "object_name": "id",
      "severity": "info",
      "suggestion": "Assimilate upgrades SERIAL PKs to IDENTITY without rewriting the table.",
      "table": "rooms"
    },
    {
      "auto_fixable": true,
      "category": "type_table",
      "code": "TYPE_TABLE_CANDIDATE",
      "doc_anchor": "type-table-namespace",
      "message": "Table 'amenities' looks like a lookup table (Single bigint PK + unique character varying(64) `name`, referenced by room_amenities.)",
      "object_kind": "table",
      "object_name": "amenities",
      "severity": "info",
      "suggestion": "Review candidate; pass `--type-table <table>` or `as_type_table=True` to promote.",
      "table": "amenities"
    },
    {
      "auto_fixable": true,
      "category": "type_table",
      "code": "TYPE_TABLE_CANDIDATE",
      "doc_anchor": "type-table-namespace",
      "message": "Table 'dormitories' looks like a lookup table (Single bigint PK + unique character varying(120) `email`, referenced by rooms.)",
      "object_kind": "table",
      "object_name": "dormitories",
      "severity": "info",
      "suggestion": "Review candidate; pass `--type-table <table>` or `as_type_table=True` to promote.",
      "table": "dormitories"
    },
    {
      "auto_fixable": true,
      "category": "type_table",
      "code": "TYPE_TABLE_CANDIDATE",
      "doc_anchor": "type-table-namespace",
      "message": "Table 'room_categories' looks like a lookup table (Single integer PK + unique character varying(32) `code`, referenced by rooms.)",
      "object_kind": "table",
      "object_name": "room_categories",
      "severity": "info",
      "suggestion": "Review candidate; pass `--type-table <table>` or `as_type_table=True` to promote.",
      "table": "room_categories"
    }
  ],
  "ignored_tables": [],
  "migratable": true,
  "schema": "public",
  "table_count": 5,
  "type_table_candidates": [
    {
      "code_column": "name",
      "code_pg_type": "character varying(64)",
      "confidence": "high",
      "pk_column": "id",
      "pk_pg_type": "bigint",
      "reason": "Single bigint PK + unique character varying(64) `name`, referenced by room_amenities.",
      "referencing_tables": [
        "room_amenities"
      ],
      "table": "amenities"
    },
    {
      "code_column": "email",
      "code_pg_type": "character varying(120)",
      "confidence": "medium",
      "pk_column": "id",
      "pk_pg_type": "bigint",
      "reason": "Single bigint PK + unique character varying(120) `email`, referenced by rooms.",
      "referencing_tables": [
        "rooms"
      ],
      "table": "dormitories"
    },
    {
      "code_column": "code",
      "code_pg_type": "character varying(32)",
      "confidence": "high",
      "pk_column": "id",
      "pk_pg_type": "integer",
      "reason": "Single integer PK + unique character varying(32) `code`, referenced by rooms.",
      "referencing_tables": [
        "rooms"
      ],
      "table": "room_categories"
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
    "views": [
      {
        "definition": " SELECT r.id,\n    a.email,\n    r.nightly_eur\n   FROM rooms r\n     JOIN dormitories a ON a.id = r.dormitory_id\n     JOIN room_categories s ON s.id = r.category_id\n  WHERE s.code::text = 'bunk'::text;",
        "depends_on_tables": [
          "dormitories",
          "room_categories",
          "rooms"
        ],
        "materialized": false,
        "name": "v_open_rooms"
      }
    ]
  },
  "workflow_steps": [
    {
      "detail": "Review 1 view(s), 0 trigger(s), and 0 routine(s); drop blocking views inside an external TX if altering columns.",
      "order": 1,
      "phase": "pre_ddl",
      "summary": "Inspect unmanaged views, triggers, and routines"
    },
    {
      "detail": "Run `pgdorm scaffold` and `pgdorm adopt-plan` (use `execute_plan_tx` inside a psycopg3 transaction when recreating views/functions atomically).",
      "order": 2,
      "phase": "ddl",
      "summary": "Scaffold models, review AdoptionMap, and execute transactional DDL"
    },
    {
      "detail": "Update SQL bodies to target assimilated table/column names before committing the external TX.",
      "order": 3,
      "phase": "post_ddl",
      "summary": "Recreate adjusted views, materialized views, and routines"
    },
    {
      "detail": "Run `finalize_external()` or `pgdorm upgrade`, then verify `pgdorm drift`.",
      "order": 4,
      "phase": "post_commit",
      "summary": "Run CONCURRENTLY indexes, VALIDATE constraints, and record ledger"
    }
  ]
}
```

</details>
<!-- /dorm:assimilation-case -->

## 3. Compiled 4-phase assimilation SQL (`pgdorm adopt-plan --format sql`)

Look closely at the 4 phases:

- **Phase 1** warns that `v_open_rooms` references `rooms`, `dormitories`, and `room_categories` and prints its live SQL definition.
- **Phase 2** runs all transactional table/column renames, `room_category_type.code` widening (`VARCHAR(32)` → `TEXT`), and surrogate PK addition on `room_amenity`.
- **Phase 3** marks the exact spot inside the same transaction to recreate `v_open_rooms`.
- **Phase 4** runs outside the transaction via `finalize_external()`: `SyncTypeTable`, `CREATE INDEX CONCURRENTLY` for the missing FK indexes, and online 2-phase `UNIQUE USING INDEX` for `room_amenity(order_id, amenity_id)`. Notice `idx_rooms_meta_gin` is **never dropped**.

<!-- dorm:assimilation-case frameworks/01_pure_sql plan -->
```sql title="Generated by pgdorm adopt-plan --format sql · tests/integration/migrations/onboarding/frameworks/01_pure_sql/__captured__/plan.sql"
-- pgdorm Assimilation Plan: <UTC_VER>_01_pure_sql (01_pure_sql)
-- Checksum: <CHECKSUM>
-- Ignored tables: (none)
-- Preserved unmanaged objects: 4

-- ===========================================================================
-- PHASE 1 (PRE-DDL): Review impacted unmanaged views, triggers, and routines
-- Drop any blocking views/matviews inside the transaction below before DDL.
-- ===========================================================================
-- [VIEW] v_open_rooms: View 'v_open_rooms' depends on renamed table(s) dormitories, room_categories, rooms; recreate in external TX if column types or definitions change.
--   SELECT r.id,
--       a.email,
--       r.nightly_eur
--      FROM rooms r
--        JOIN dormitories a ON a.id = r.dormitory_id
--        JOIN room_categories s ON s.id = r.category_id
--     WHERE s.code::text = 'bunk'::text;
-- [VIEW] v_open_rooms: Skipped cosmetic character varying(32) -> text widening on room_category_type.code because dependent view(s) v_open_rooms reference it; recreate views to widen.

-- ===========================================================================
-- PHASE 2 (TRANSACTIONAL DDL): Atomic pgdorm compiled schema assimilation
-- ===========================================================================
BEGIN;

-- (Optional PRE-DDL hook: DROP blocking views/matviews here)

-- [1] (ACCESS EXCLUSIVE) Rename table amenities -> amenity
ALTER TABLE public.amenities
  RENAME TO amenity;
-- [2] (ACCESS EXCLUSIVE) Rename table dormitories -> dormitory
ALTER TABLE public.dormitories
  RENAME TO dormitory;
-- [3] (ACCESS EXCLUSIVE) Rename table room_amenities -> room_amenity
ALTER TABLE public.room_amenities
  RENAME TO room_amenity;
-- [4] (ACCESS EXCLUSIVE) Rename table room_categories -> room_category_type
ALTER TABLE public.room_categories
  RENAME TO room_category_type;
-- [5] (ACCESS EXCLUSIVE) Rename table rooms -> room
ALTER TABLE public.rooms
  RENAME TO room;
-- [6] (ACCESS EXCLUSIVE) Rename column amenity.id -> amenity_id
ALTER TABLE public.amenity
  RENAME COLUMN id TO amenity_id;
-- [7] (ACCESS EXCLUSIVE) Rename column dormitory.id -> dormitory_id
ALTER TABLE public.dormitory
  RENAME COLUMN id TO dormitory_id;
-- [8] (ACCESS EXCLUSIVE) Rename column room_category_type.id -> room_category_type_id
ALTER TABLE public.room_category_type
  RENAME COLUMN id TO room_category_type_id;
-- [9] (ACCESS EXCLUSIVE) Rename column room.category_id -> room_category_type_id
ALTER TABLE public.room
  RENAME COLUMN category_id TO room_category_type_id;
-- [10] (ACCESS EXCLUSIVE) Rename column room.id -> room_id
ALTER TABLE public.room
  RENAME COLUMN id TO room_id;
-- [11] (ACCESS EXCLUSIVE) Drop default on amenity.amenity_id
ALTER TABLE public.amenity
  ALTER COLUMN amenity_id DROP DEFAULT;
-- [12] (ACCESS EXCLUSIVE) Add identity on amenity.amenity_id
ALTER TABLE public.amenity
  ALTER COLUMN amenity_id ADD GENERATED BY DEFAULT AS IDENTITY (START WITH 3 INCREMENT BY 1 MINVALUE 1 MAXVALUE 9223372036854775807 CACHE 1 NO CYCLE);
-- [13] (ACCESS EXCLUSIVE) Drop sequence public.amenities_id_seq
DROP SEQUENCE IF EXISTS public.amenities_id_seq;
-- [14] (ACCESS EXCLUSIVE) Rename constraint amenities_id_not_null to nn_elzgpafq on amenity
ALTER TABLE public.amenity
  RENAME CONSTRAINT amenities_id_not_null TO nn_elzgpafq;
-- [15] (ACCESS EXCLUSIVE) Rename constraint amenities_name_not_null to nn_vhpfobpe on amenity
ALTER TABLE public.amenity
  RENAME CONSTRAINT amenities_name_not_null TO nn_vhpfobpe;
-- [16] (ACCESS EXCLUSIVE) Rename constraint amenities_pkey to pk_aqquxojc on amenity
ALTER TABLE public.amenity
  RENAME CONSTRAINT amenities_pkey TO pk_aqquxojc;
-- [17] (ACCESS EXCLUSIVE) Rename constraint amenities_name_key to uq_fpcztxdw on amenity
ALTER TABLE public.amenity
  RENAME CONSTRAINT amenities_name_key TO uq_fpcztxdw;
-- [18] (ACCESS EXCLUSIVE) Drop default on dormitory.dormitory_id
ALTER TABLE public.dormitory
  ALTER COLUMN dormitory_id DROP DEFAULT;
-- [19] (ACCESS EXCLUSIVE) Add identity on dormitory.dormitory_id
ALTER TABLE public.dormitory
  ALTER COLUMN dormitory_id ADD GENERATED BY DEFAULT AS IDENTITY (START WITH 3 INCREMENT BY 1 MINVALUE 1 MAXVALUE 9223372036854775807 CACHE 1 NO CYCLE);
-- [20] (ACCESS EXCLUSIVE) Drop sequence public.dormitories_id_seq
DROP SEQUENCE IF EXISTS public.dormitories_id_seq;
-- [21] (ACCESS EXCLUSIVE) Rename constraint dormitories_id_not_null to nn_awafyvcn on dormitory
ALTER TABLE public.dormitory
  RENAME CONSTRAINT dormitories_id_not_null TO nn_awafyvcn;
-- [22] (ACCESS EXCLUSIVE) Rename constraint dormitories_email_not_null to nn_mmwvqtul on dormitory
ALTER TABLE public.dormitory
  RENAME CONSTRAINT dormitories_email_not_null TO nn_mmwvqtul;
-- [23] (ACCESS EXCLUSIVE) Rename constraint dormitories_is_active_not_null to nn_zxdawqrx on dormitory
ALTER TABLE public.dormitory
  RENAME CONSTRAINT dormitories_is_active_not_null TO nn_zxdawqrx;
-- [24] (ACCESS EXCLUSIVE) Rename constraint dormitories_created_at_not_null to nn_bkcahhxt on dormitory
ALTER TABLE public.dormitory
  RENAME CONSTRAINT dormitories_created_at_not_null TO nn_bkcahhxt;
-- [25] (ACCESS EXCLUSIVE) Rename constraint dormitories_pkey to pk_urpuwojh on dormitory
ALTER TABLE public.dormitory
  RENAME CONSTRAINT dormitories_pkey TO pk_urpuwojh;
-- [26] (ACCESS EXCLUSIVE) Rename constraint dormitories_email_key to uq_vramphnt on dormitory
ALTER TABLE public.dormitory
  RENAME CONSTRAINT dormitories_email_key TO uq_vramphnt;
-- [27] (ACCESS EXCLUSIVE) Drop default on room.room_id
ALTER TABLE public.room
  ALTER COLUMN room_id DROP DEFAULT;
-- [28] (ACCESS EXCLUSIVE) Add identity on room.room_id
ALTER TABLE public.room
  ALTER COLUMN room_id ADD GENERATED BY DEFAULT AS IDENTITY (START WITH 3 INCREMENT BY 1 MINVALUE 1 MAXVALUE 9223372036854775807 CACHE 1 NO CYCLE);
-- [29] (ACCESS EXCLUSIVE) Drop sequence public.rooms_id_seq
DROP SEQUENCE IF EXISTS public.rooms_id_seq;
-- [30] (ACCESS EXCLUSIVE) Rename constraint rooms_id_not_null to nn_apdrykpj on room
ALTER TABLE public.room
  RENAME CONSTRAINT rooms_id_not_null TO nn_apdrykpj;
-- [31] (ACCESS EXCLUSIVE) Rename constraint rooms_dormitory_id_not_null to nn_xyyuotaf on room
ALTER TABLE public.room
  RENAME CONSTRAINT rooms_dormitory_id_not_null TO nn_xyyuotaf;
-- [32] (ACCESS EXCLUSIVE) Rename constraint rooms_category_id_not_null to nn_fdvlgmpk on room
ALTER TABLE public.room
  RENAME CONSTRAINT rooms_category_id_not_null TO nn_fdvlgmpk;
-- [33] (ACCESS EXCLUSIVE) Rename constraint rooms_nightly_eur_not_null to nn_nqfuvhaj on room
ALTER TABLE public.room
  RENAME CONSTRAINT rooms_nightly_eur_not_null TO nn_nqfuvhaj;
-- [34] (ACCESS EXCLUSIVE) Rename constraint rooms_meta_not_null to nn_hlpmskqq on room
ALTER TABLE public.room
  RENAME CONSTRAINT rooms_meta_not_null TO nn_hlpmskqq;
-- [35] (ACCESS EXCLUSIVE) Rename constraint rooms_placed_at_not_null to nn_zlginmcy on room
ALTER TABLE public.room
  RENAME CONSTRAINT rooms_placed_at_not_null TO nn_zlginmcy;
-- [36] (ACCESS EXCLUSIVE) Rename constraint rooms_pkey to pk_firfkjph on room
ALTER TABLE public.room
  RENAME CONSTRAINT rooms_pkey TO pk_firfkjph;
-- [37] (ACCESS EXCLUSIVE) Rename constraint rooms_category_id_fkey to fk_bychcyoy on room
ALTER TABLE public.room
  RENAME CONSTRAINT rooms_category_id_fkey TO fk_bychcyoy;
-- [38] (ACCESS EXCLUSIVE) Rename constraint rooms_dormitory_id_fkey to fk_jwckuaya on room
ALTER TABLE public.room
  RENAME CONSTRAINT rooms_dormitory_id_fkey TO fk_jwckuaya;
-- [39] (ACCESS EXCLUSIVE) Rename index idx_rooms_meta_gin to ix_bmvjehho on room
ALTER INDEX public.idx_rooms_meta_gin
  RENAME TO ix_bmvjehho;
-- [40] (ACCESS EXCLUSIVE) Add column room_amenity.room_amenity_id
ALTER TABLE public.room_amenity
  ADD COLUMN room_amenity_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL;
-- [41] (ACCESS EXCLUSIVE) Rename constraint room_amenities_room_id_not_null to nn_qcmpgrsp on room_amenity
ALTER TABLE public.room_amenity
  RENAME CONSTRAINT room_amenities_room_id_not_null TO nn_qcmpgrsp;
-- [42] (ACCESS EXCLUSIVE) Rename constraint room_amenities_amenity_id_not_null to nn_kryyflle on room_amenity
ALTER TABLE public.room_amenity
  RENAME CONSTRAINT room_amenities_amenity_id_not_null TO nn_kryyflle;
-- [43] (ACCESS EXCLUSIVE) Drop constraint room_amenities_pkey on room_amenity
ALTER TABLE public.room_amenity
  DROP CONSTRAINT IF EXISTS room_amenities_pkey;
-- [44] (ACCESS EXCLUSIVE) Add PRIMARY KEY pk_xudslugu on room_amenity
ALTER TABLE public.room_amenity
  ADD CONSTRAINT pk_xudslugu PRIMARY KEY (room_amenity_id);
-- [45] (ACCESS EXCLUSIVE) Rename constraint room_amenities_amenity_id_fkey to fk_vuwedsry on room_amenity
ALTER TABLE public.room_amenity
  RENAME CONSTRAINT room_amenities_amenity_id_fkey TO fk_vuwedsry;
-- [46] (ACCESS EXCLUSIVE) Rename constraint room_amenities_room_id_fkey to fk_oghwrars on room_amenity
ALTER TABLE public.room_amenity
  RENAME CONSTRAINT room_amenities_room_id_fkey TO fk_oghwrars;
-- [47] (ACCESS EXCLUSIVE) Rename constraint room_categories_id_not_null to nn_wadehbrx on room_category_type
ALTER TABLE public.room_category_type
  RENAME CONSTRAINT room_categories_id_not_null TO nn_wadehbrx;
-- [48] (ACCESS EXCLUSIVE) Rename constraint room_categories_code_not_null to nn_tcluijbm on room_category_type
ALTER TABLE public.room_category_type
  RENAME CONSTRAINT room_categories_code_not_null TO nn_tcluijbm;
-- [49] (ACCESS EXCLUSIVE) Rename constraint room_categories_pkey to pk_isqnmxfy on room_category_type
ALTER TABLE public.room_category_type
  RENAME CONSTRAINT room_categories_pkey TO pk_isqnmxfy;
-- [50] (ACCESS EXCLUSIVE) Rename constraint room_categories_code_key to uq_wzwrddnw on room_category_type
ALTER TABLE public.room_category_type
  RENAME CONSTRAINT room_categories_code_key TO uq_wzwrddnw;

-- ===========================================================================
-- PHASE 3 (POST-DDL): Recreate adjusted views, matviews, and routines here
-- ===========================================================================
-- TODO: Verify/recreate view v_open_rooms
-- TODO: Verify/recreate view v_open_rooms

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
-- [post-3] (SHARE UPDATE EXCLUSIVE) Build unique index CONCURRENTLY uq_wqgooyto
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS uq_wqgooyto
  ON public.room_amenity (room_id, amenity_id);
-- [post-4] (ACCESS EXCLUSIVE) Attach UNIQUE constraint uq_wqgooyto via index
ALTER TABLE public.room_amenity
  ADD CONSTRAINT uq_wqgooyto UNIQUE USING INDEX uq_wqgooyto;
-- [post-5] (SHARE UPDATE EXCLUSIVE) Create index ix_eadqxiwf on room_amenity
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_eadqxiwf
  ON public.room_amenity (amenity_id);
-- [post-6] (NONE) Seed new TypeTable rows for room_category_type
-- (Parameterized query executed automatically by pgm.finalize_external())
INSERT INTO public.room_category_type (room_category_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6)
ON CONFLICT (room_category_type_id) DO NOTHING;
```
<!-- /dorm:assimilation-case -->

## 4. Atomic execution with the external transaction bridge

Run `plan_adoption()` **once** before executing Phase 2 DDL, then execute Phases 1–3 atomically via either `psycopg` or `psql --single-transaction` (zero extra Python dependencies) and pass that **same** `ap.plan` into `finalize_external()`:

<details class="contender" data-label="psycopg (async)" markdown="1">
<summary>psycopg (async)</summary>

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#assimilate_pure_sql_psycopg -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · assimilate_pure_sql_psycopg"
async def assimilate_pure_sql(
    dsn: str,
    app: pgm.MigrationApp,
    adoption_map: pgm.AdoptionMap,
    connect_ext: Callable[[str], AbstractAsyncContextManager[_AsyncExtConn]],
    schema: str = "public",
) -> None:
    async with await pg.Pool.connect(dsn, search_path=schema) as pool:
        ap = await pgm.plan_adoption(
            pool,
            app.tables,
            adoption=adoption_map,
            schema=schema,
            title="pure_sql_billing",
        )

    # Phases 1-3: DROP VIEW + pgdorm transactional DDL + recreated VIEW in ONE atomic TX.
    async with connect_ext(dsn) as ext_conn, ext_conn.transaction():
        await ext_conn.execute(f'SET LOCAL search_path TO "{schema}", public')
        await ext_conn.execute("DROP VIEW v_open_orders")
        await pgm.execute_plan_tx(ap.plan, ext_conn.execute)
        await ext_conn.execute(
            """
            CREATE VIEW v_open_orders AS
            SELECT o.order_id, a.email, o.total_eur
            FROM "order" o
            JOIN account a USING (account_id)
            JOIN order_status_type s ON s.order_status_type_id = o.status_id
            WHERE s.code = 'pending'
            """
        )

    # Phase 4: run SyncTypeTable + CONCURRENTLY indexes + UNIQUE attach and record ledger.
    async with await pg.Pool.connect(dsn, search_path=schema) as pool:
        await pgm.finalize_external(
            pool, ap.plan, tables=app.tables, schema=schema, ignore_tables=app.ignore_tables
        )
        drift = await pgm.check_drift(
            pool, schema=schema, tables=app.tables, ignore_tables=app.ignore_tables
        )
        assert drift.in_sync
```
<!-- /dorm:test-code -->

</details>

<details class="contender" data-label="psql --single-transaction (zero extra Python deps)" markdown="1">
<summary>psql --single-transaction (zero extra Python deps)</summary>

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#assimilate_pure_sql_psql -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · assimilate_pure_sql_psql"
async def assimilate_via_psql(
    dsn: str,
    app: pgm.MigrationApp,
    adoption_map: pgm.AdoptionMap,
    schema: str = "public",
) -> None:
    async with await pg.Pool.connect(dsn, search_path=schema) as pool:
        ap = await pgm.plan_adoption(
            pool,
            app.tables,
            adoption=adoption_map,
            schema=schema,
            title="pure_sql_billing",
        )

        tx_sql: list[str] = []

        async def _collect(stmt: str) -> None:
            tx_sql.append(stmt)

        await pgm.execute_plan_tx(ap.plan, _collect)
        script = (
            ";\n".join(
                [
                    f'SET search_path TO "{schema}", public',
                    "DROP VIEW v_open_orders",
                    *tx_sql,
                    """CREATE VIEW v_open_orders AS
                    SELECT o.order_id, a.email, o.total_eur
                    FROM "order" o
                    JOIN account a USING (account_id)
                    JOIN order_status_type s ON s.order_status_type_id = o.status_id
                    WHERE s.code = 'pending'""",
                ]
            )
            + ";\n"
        )

        subprocess.run(
            ["psql", dsn, "-v", "ON_ERROR_STOP=1", "--single-transaction"],
            input=script,
            text=True,
            check=True,
        )

        # Pass the SAME ap.plan into finalize_external() for Phase 4 online steps + ledger.
        await pgm.finalize_external(
            pool, ap.plan, tables=app.tables, schema=schema, ignore_tables=app.ignore_tables
        )
```
<!-- /dorm:test-code -->

</details>

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Assimilation](../index.md) | [SQLAlchemy 2 →](sqlalchemy.md) |
<!-- /dorm:nav -->
