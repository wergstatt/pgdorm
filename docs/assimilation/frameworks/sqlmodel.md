# Assimilating SQLModel

[← Assimilation hub](../index.md) · **Live test fixture:** [`frameworks/03_sqlmodel/`](../../../tests/integration/migrations/onboarding/frameworks/03_sqlmodel/schema.sql)

SQLModel combines SQLAlchemy and Pydantic — which means existing SQLModel databases commonly have:

1. `INT4 SERIAL` primary keys (SQLModel maps `id: int | None = Field(primary_key=True)` to PostgreSQL `SERIAL` / `INT4` unless overridden with `sa_column=Column(BigInteger)`).
2. Explicit link models (`class RoomAmenityLink(SQLModel, table=True)`) with composite primary keys.
3. Unindexed foreign keys (`Field(foreign_key=...)` does not add an index unless `index=True` is set).
4. An `alembic_version` table from Alembic migrations.

`pgdorm scaffold` preserves your existing `INT4` (`pg.Int4`) PK width and upgrades `SERIAL` PKs in place to `pg.pk(default=pg.identity())` (`migrate_serial_to_identity=True`) so zero table rewrites occur, while freeing your hot OLTP paths from Pydantic model allocation (and letting you keep `pg.Create[T]` / `pg.Patch[T]` strictly at FastAPI edges — see [Chapter 18](../../story/18_web_api_and_telemetry.md)).

## 1. Before & After — Table-by-Table Schema Comparison

Notice that `Account.dormitory_id`, `Order.order_id`, and `Tag.amenity_id` accurately keep `pg.Int4` + `pg.pk(default=pg.identity())` (`migrate_serial_to_identity=True`) so existing 32-bit foreign keys stay binary-compatible without an invasive `INT4` → `BIGINT` table rewrite:

<!-- dorm:assimilation-case frameworks/03_sqlmodel compare -->
<div class="dorm-compare" markdown="1">
<div class="dorm-compare__head" aria-hidden="true">
<div class="dorm-compare__col-head dorm-compare__col-head--before">Before · SQLModel</div>
<div class="dorm-compare__col-head dorm-compare__col-head--after">After · pgdorm (scaffolded)</div>
</div>

<div class="dorm-compare__row" markdown="1">
<div class="dorm-compare__bar"><span class="dorm-compare__title">Imports &amp; base setup</span></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · SQLModel</div>

```python
from datetime import datetime
from decimal import Decimal
from sqlalchemy import Column, DateTime, Numeric, func, text
from sqlmodel import Field, SQLModel
```

</div>
<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">After · pgdorm (scaffolded)</div>

```python
from datetime import datetime
from decimal import Decimal
import pgdorm as pg
import pgdorm.migrate as pgm
```

</div>
</div>

<div class="dorm-compare__row" markdown="1">
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>room_categories</code> → <code>room_category_type</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--ok">TypeTable + IntEnum</span><span class="dorm-pill dorm-pill--primary">id → room_category_type_id</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · SQLModel</div>

```python
class RoomCategory(SQLModel, table=True):
    __tablename__ = "room_categories"

    id: int = Field(primary_key=True)
    code: str = Field(max_length=32, unique=True)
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
<div class="dorm-compare__pane-label" aria-hidden="true">Before · SQLModel</div>

```python
class Amenity(SQLModel, table=True):
    __tablename__ = "amenities"

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(max_length=64, unique=True)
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
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>dormitories</code> → <code>dormitory</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--ok">SERIAL → IDENTITY</span><span class="dorm-pill dorm-pill--primary">id → dormitory_id</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · SQLModel</div>

```python
class Dormitory(SQLModel, table=True):
    __tablename__ = "dormitories"

    id: int | None = Field(default=None, primary_key=True)
    email: str = Field(max_length=120, unique=True)
    is_active: bool = Field(default=True, sa_column_kwargs={"server_default": text("true")})
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
```

</div>
<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">After · pgdorm (scaffolded)</div>

```python
class Dormitory(pg.Table, schema='public'):
    dormitory_id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
    email: pg.Col[str] = pg.col(max_len=120, unique=True)
    is_active: pg.Col[bool] = pg.col(default=True)
    created_at: pg.Col[datetime] = pg.created_at()
```

</div>
</div>

<div class="dorm-compare__row" markdown="1">
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>rooms</code> → <code>room</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--ok">SERIAL → IDENTITY</span><span class="dorm-pill dorm-pill--primary">category_id → room_category_type_id</span><span class="dorm-pill dorm-pill--primary">id → room_id</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · SQLModel</div>

```python
class Room(SQLModel, table=True):
    __tablename__ = "rooms"

    id: int | None = Field(default=None, primary_key=True)
    dormitory_id: int = Field(foreign_key="dormitories.id")
    category_id: int = Field(foreign_key="room_categories.id")
    nightly_eur: Decimal = Field(
        sa_column=Column(Numeric(10, 2), server_default=text("0.00"), nullable=False)
    )
    placed_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
```

</div>
<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">After · pgdorm (scaffolded)</div>

```python
class Room(pg.Table, schema='public'):
    room_id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
    dormitory_id: pg.Col[pg.Int4] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.NO_ACTION)
    room_category_type_id: pg.Col[RoomCategoryType] = pg.fk(RoomCategoryType, on_delete=pg.enums.OnDelete.NO_ACTION)
    nightly_eur: pg.Col[Decimal] = pg.col(precision=10, scale=2, default=Decimal('0.00'))
    placed_at: pg.Col[datetime] = pg.col(default=pg.now())
```

</div>
</div>

<div class="dorm-compare__row" markdown="1">
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>room_amenity_links</code> → <code>room_amenity_link</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--primary">+ room_amenity_link_id IDENTITY</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · SQLModel</div>

```python
class RoomAmenityLink(SQLModel, table=True):
    __tablename__ = "room_amenity_links"

    room_id: int = Field(foreign_key="rooms.id", primary_key=True)
    amenity_id: int = Field(foreign_key="amenities.id", primary_key=True)
```

</div>
<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">After · pgdorm (scaffolded)</div>

```python
class RoomAmenityLink(pg.Table, schema='public'):
    room_amenity_link_id: pg.Col[int] = pg.pk(default=pg.identity())
    room_id: pg.Col[pg.Int4] = pg.fk(Room, on_delete=pg.enums.OnDelete.NO_ACTION)
    amenity_id: pg.Col[pg.Int4] = pg.fk(Amenity, on_delete=pg.enums.OnDelete.NO_ACTION)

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
CREATE TABLE alembic_version (
    version_num VARCHAR(32) NOT NULL PRIMARY KEY
);
```

</div>
<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">After · pgdorm (scaffolded)</div>

<div class="dorm-compare__note"><p><strong>Left completely untouched</strong> via <code>ignore_tables</code> (<code>alembic_version</code>). Never audited, renamed, or dropped by <code>pgdorm.migrate</code> — even when a legacy table name ends in <code>_type</code>.</p></div>

</div>
</div>

</div>

<details class="contender" data-label="Complete app/models.py (with ADOPTION_MAP & APP)" markdown="1">
<summary>Complete app/models.py (with ADOPTION_MAP & APP)</summary>

```python title="Generated by pgdorm scaffold · tests/integration/migrations/onboarding/frameworks/03_sqlmodel/__captured__/scaffold.py.txt"
from datetime import datetime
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
    created_at: pg.Col[datetime] = pg.created_at()


class Room(pg.Table, schema='public'):
    room_id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
    dormitory_id: pg.Col[pg.Int4] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.NO_ACTION)
    room_category_type_id: pg.Col[RoomCategoryType] = pg.fk(RoomCategoryType, on_delete=pg.enums.OnDelete.NO_ACTION)
    nightly_eur: pg.Col[Decimal] = pg.col(precision=10, scale=2, default=Decimal('0.00'))
    placed_at: pg.Col[datetime] = pg.col(default=pg.now())


class RoomAmenityLink(pg.Table, schema='public'):
    room_amenity_link_id: pg.Col[int] = pg.pk(default=pg.identity())
    room_id: pg.Col[pg.Int4] = pg.fk(Room, on_delete=pg.enums.OnDelete.NO_ACTION)
    amenity_id: pg.Col[pg.Int4] = pg.fk(Amenity, on_delete=pg.enums.OnDelete.NO_ACTION)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.Unique(cls.room_id, cls.amenity_id),
        )


ADOPTION_MAP = pgm.AdoptionMap(
    tables={
        'amenities': pgm.TableMapping(target='amenity', columns={'id': 'amenity_id'}, pk_strategy=pgm.enums.PkStrategy.RENAME, migrate_serial_to_identity=True),
        'dormitories': pgm.TableMapping(target='dormitory', columns={'id': 'dormitory_id'}, pk_strategy=pgm.enums.PkStrategy.RENAME, migrate_serial_to_identity=True),
        'room_amenity_links': pgm.TableMapping(target='room_amenity_link', pk_strategy=pgm.enums.PkStrategy.ADD_SURROGATE),
        'room_categories': pgm.TableMapping(target='room_category_type', columns={'id': 'room_category_type_id'}, as_type_table=True, pk_strategy=pgm.enums.PkStrategy.RENAME),
        'rooms': pgm.TableMapping(target='room', columns={'category_id': 'room_category_type_id', 'id': 'room_id'}, pk_strategy=pgm.enums.PkStrategy.RENAME, migrate_serial_to_identity=True),
    },
    ignore_tables=frozenset({'alembic_version'}),
)


APP = pgm.MigrationApp(tables=(RoomCategoryType, Amenity, Dormitory, Room, RoomAmenityLink), ignore_tables=frozenset({'alembic_version'}))
```

</details>

<details class="contender" data-label="Complete Original Models (SQLModel)" markdown="1">
<summary>Complete Original Models (SQLModel)</summary>

```python title="tests/integration/migrations/onboarding/frameworks/03_sqlmodel/source.py.txt"
from datetime import datetime
from decimal import Decimal

from sqlalchemy import Column, DateTime, Numeric, func, text
from sqlmodel import Field, SQLModel


class RoomCategory(SQLModel, table=True):
    __tablename__ = "room_categories"

    id: int = Field(primary_key=True)
    code: str = Field(max_length=32, unique=True)


class Dormitory(SQLModel, table=True):
    __tablename__ = "dormitories"

    id: int | None = Field(default=None, primary_key=True)
    email: str = Field(max_length=120, unique=True)
    is_active: bool = Field(default=True, sa_column_kwargs={"server_default": text("true")})
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class Room(SQLModel, table=True):
    __tablename__ = "rooms"

    id: int | None = Field(default=None, primary_key=True)
    dormitory_id: int = Field(foreign_key="dormitories.id")
    category_id: int = Field(foreign_key="room_categories.id")
    nightly_eur: Decimal = Field(
        sa_column=Column(Numeric(10, 2), server_default=text("0.00"), nullable=False)
    )
    placed_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class Amenity(SQLModel, table=True):
    __tablename__ = "amenities"

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(max_length=64, unique=True)


class RoomAmenityLink(SQLModel, table=True):
    __tablename__ = "room_amenity_links"

    room_id: int = Field(foreign_key="rooms.id", primary_key=True)
    amenity_id: int = Field(foreign_key="amenities.id", primary_key=True)
```

</details>

<details class="contender" data-label="PostgreSQL DDL (schema.sql)" markdown="1">
<summary>PostgreSQL DDL (schema.sql)</summary>

```sql title="tests/integration/migrations/onboarding/frameworks/03_sqlmodel/schema.sql"
CREATE TABLE alembic_version (
    version_num VARCHAR(32) NOT NULL PRIMARY KEY
);

CREATE TABLE room_categories (
    id INTEGER NOT NULL PRIMARY KEY,
    code VARCHAR(32) NOT NULL UNIQUE
);

CREATE TABLE dormitories (
    id SERIAL NOT NULL PRIMARY KEY,
    email VARCHAR(120) NOT NULL UNIQUE,
    is_active BOOLEAN NOT NULL DEFAULT true,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE rooms (
    id SERIAL NOT NULL PRIMARY KEY,
    dormitory_id INTEGER NOT NULL REFERENCES dormitories(id),
    category_id INTEGER NOT NULL REFERENCES room_categories(id),
    nightly_eur NUMERIC(10, 2) NOT NULL DEFAULT 0.00,
    placed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE amenities (
    id SERIAL NOT NULL PRIMARY KEY,
    name VARCHAR(64) NOT NULL UNIQUE
);

CREATE TABLE room_amenity_links (
    room_id INTEGER NOT NULL REFERENCES rooms(id),
    amenity_id INTEGER NOT NULL REFERENCES amenities(id),
    PRIMARY KEY (room_id, amenity_id)
);
```

</details>

<details class="contender" data-label="Live Seed Data (seed.sql)" markdown="1">
<summary>Live Seed Data (seed.sql)</summary>

```sql title="tests/integration/migrations/onboarding/frameworks/03_sqlmodel/seed.sql"
INSERT INTO alembic_version (version_num) VALUES ('20261128_0001');
INSERT INTO room_categories (id, code) VALUES (1, 'bunk'), (2, 'pod'), (3, 'private');
INSERT INTO dormitories (email) VALUES ('carol@example.com');
INSERT INTO rooms (dormitory_id, category_id, nightly_eur) VALUES (1, 1, 35.50);
INSERT INTO amenities (name) VALUES ('self-serve');
INSERT INTO room_amenity_links (room_id, amenity_id) VALUES (1, 1);
```

</details>
<!-- /dorm:assimilation-case -->

## 2. Live catalog audit

<!-- dorm:assimilation-case frameworks/03_sqlmodel audit -->
<div class="dorm-audit">
<div class="dorm-audit__head">
<div><span class="dorm-pill dorm-pill--ok">migratable · exit 0</span></div>
<div class="dorm-audit__summary"><span class="dorm-pill dorm-pill--primary">10 migration</span><span class="dorm-pill dorm-pill--warn">3 unmanaged</span><span class="dorm-pill dorm-pill--muted">8 info</span></div>
</div>
<ul class="dorm-audit__list">
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">TABLE_NAME_PLURAL</span></div><span class="dorm-audit__target">amenities</span></div><div class="dorm-audit__detail">Table &#x27;amenities&#x27; appears plural; assimilate to singular snake_case.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">TABLE_NAME_PLURAL</span></div><span class="dorm-audit__target">dormitories</span></div><div class="dorm-audit__detail">Table &#x27;dormitories&#x27; appears plural; assimilate to singular snake_case.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">TABLE_NAME_PLURAL</span></div><span class="dorm-audit__target">room_amenity_links</span></div><div class="dorm-audit__detail">Table &#x27;room_amenity_links&#x27; appears plural; assimilate to singular snake_case.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">TABLE_NAME_PLURAL</span></div><span class="dorm-audit__target">room_categories</span></div><div class="dorm-audit__detail">Table &#x27;room_categories&#x27; appears plural; assimilate to singular snake_case.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">TABLE_NAME_PLURAL</span></div><span class="dorm-audit__target">rooms</span></div><div class="dorm-audit__detail">Table &#x27;rooms&#x27; appears plural; assimilate to singular snake_case.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_NAME_MISMATCH</span></div><span class="dorm-audit__target">amenities · id</span></div><div class="dorm-audit__detail">Table &#x27;amenities&#x27; PK is &#x27;id&#x27; instead of &#x27;amenities_id&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_NAME_MISMATCH</span></div><span class="dorm-audit__target">dormitories · id</span></div><div class="dorm-audit__detail">Table &#x27;dormitories&#x27; PK is &#x27;id&#x27; instead of &#x27;dormitories_id&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_COMPOSITE</span></div><span class="dorm-audit__target">room_amenity_links · room_id,amenity_id</span></div><div class="dorm-audit__detail">Table &#x27;room_amenity_links&#x27; uses composite PK (room_id, amenity_id).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_NAME_MISMATCH</span></div><span class="dorm-audit__target">room_categories · id</span></div><div class="dorm-audit__detail">Table &#x27;room_categories&#x27; PK is &#x27;id&#x27; instead of &#x27;room_categories_id&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_NAME_MISMATCH</span></div><span class="dorm-audit__target">rooms · id</span></div><div class="dorm-audit__detail">Table &#x27;rooms&#x27; PK is &#x27;id&#x27; instead of &#x27;rooms_id&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--warn">UNMANAGED</span><span class="dorm-audit__code">EXTENSION_PRESENT</span></div><span class="dorm-audit__target">btree_gist</span></div><div class="dorm-audit__detail">Extension &#x27;btree_gist&#x27; is installed in schema &#x27;public&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--warn">UNMANAGED</span><span class="dorm-audit__code">EXTENSION_PRESENT</span></div><span class="dorm-audit__target">pg_stat_statements</span></div><div class="dorm-audit__detail">Extension &#x27;pg_stat_statements&#x27; is installed in schema &#x27;public&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--warn">UNMANAGED</span><span class="dorm-audit__code">EXTENSION_PRESENT</span></div><span class="dorm-audit__target">pg_trgm</span></div><div class="dorm-audit__detail">Extension &#x27;pg_trgm&#x27; is installed in schema &#x27;public&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">UNINDEXED_FK</span></div><span class="dorm-audit__target">room_amenity_links · room_amenity_links_amenity_id_fkey</span></div><div class="dorm-audit__detail">1 FK(s) on room_amenity_links ((amenity_id)) lack a covering B-tree index; adoption adds FK indexes automatically.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">UNINDEXED_FK</span></div><span class="dorm-audit__target">rooms · rooms_category_id_fkey, rooms_dormitory_id_fkey</span></div><div class="dorm-audit__detail">2 FK(s) on rooms ((category_id), (dormitory_id)) lack a covering B-tree index; adoption adds FK indexes automatically.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">SERIAL_COLUMN</span></div><span class="dorm-audit__target">amenities · id</span></div><div class="dorm-audit__detail">Column amenities.id uses owned SERIAL sequence default (nextval(&#x27;amenities_id_seq&#x27;::regclass)).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">SERIAL_COLUMN</span></div><span class="dorm-audit__target">dormitories · id</span></div><div class="dorm-audit__detail">Column dormitories.id uses owned SERIAL sequence default (nextval(&#x27;dormitories_id_seq&#x27;::regclass)).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">SERIAL_COLUMN</span></div><span class="dorm-audit__target">rooms · id</span></div><div class="dorm-audit__detail">Column rooms.id uses owned SERIAL sequence default (nextval(&#x27;rooms_id_seq&#x27;::regclass)).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">TYPE_TABLE_CANDIDATE</span></div><span class="dorm-audit__target">amenities</span></div><div class="dorm-audit__detail">Table &#x27;amenities&#x27; looks like a lookup table (Single integer PK + unique character varying(64) <code>name</code>, referenced by room_amenity_links.)</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">TYPE_TABLE_CANDIDATE</span></div><span class="dorm-audit__target">dormitories</span></div><div class="dorm-audit__detail">Table &#x27;dormitories&#x27; looks like a lookup table (Single integer PK + unique character varying(120) <code>email</code>, referenced by rooms.)</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">TYPE_TABLE_CANDIDATE</span></div><span class="dorm-audit__target">room_categories</span></div><div class="dorm-audit__detail">Table &#x27;room_categories&#x27; looks like a lookup table (Single integer PK + unique character varying(32) <code>code</code>, referenced by rooms.)</div></li>
</ul>
</div>

<details class="wire" markdown="1">
<summary>Inspect raw machine-readable audit JSON (tests/integration/migrations/onboarding/frameworks/03_sqlmodel/__captured__/audit.json)</summary>

```json
{
  "counts": {
    "blocker": 0,
    "info": 8,
    "migration_required": 10,
    "unmanaged": 3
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
      "message": "Table 'room_amenity_links' appears plural; assimilate to singular snake_case.",
      "object_kind": "table",
      "object_name": "room_amenity_links",
      "severity": "migration_required",
      "suggestion": "Rename table to singular snake_case via AdoptionMap.",
      "table": "room_amenity_links"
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
      "message": "Table 'room_amenity_links' uses composite PK (room_id, amenity_id).",
      "object_kind": "primary_key",
      "object_name": "room_id,amenity_id",
      "severity": "migration_required",
      "suggestion": "Add surrogate `<table_name>_id` PK and demote composite PK to `pg.Unique(...)`.",
      "table": "room_amenity_links"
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
      "auto_fixable": true,
      "category": "indexes",
      "code": "UNINDEXED_FK",
      "doc_anchor": "constraints-and-indexes",
      "message": "1 FK(s) on room_amenity_links ((amenity_id)) lack a covering B-tree index; adoption adds FK indexes automatically.",
      "object_kind": "foreign_key",
      "object_name": "room_amenity_links_amenity_id_fkey",
      "severity": "info",
      "suggestion": "Assimilation plans online `CREATE INDEX CONCURRENTLY` for uncovered FKs.",
      "table": "room_amenity_links"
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
      "message": "Table 'amenities' looks like a lookup table (Single integer PK + unique character varying(64) `name`, referenced by room_amenity_links.)",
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
      "message": "Table 'dormitories' looks like a lookup table (Single integer PK + unique character varying(120) `email`, referenced by rooms.)",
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
  "ignored_tables": [
    "alembic_version"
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
      "reason": "Single integer PK + unique character varying(64) `name`, referenced by room_amenity_links.",
      "referencing_tables": [
        "room_amenity_links"
      ],
      "table": "amenities"
    },
    {
      "code_column": "email",
      "code_pg_type": "character varying(120)",
      "confidence": "medium",
      "pk_column": "id",
      "pk_pg_type": "integer",
      "reason": "Single integer PK + unique character varying(120) `email`, referenced by rooms.",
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

<!-- dorm:assimilation-case frameworks/03_sqlmodel plan -->
```sql title="Generated by pgdorm adopt-plan --format sql · tests/integration/migrations/onboarding/frameworks/03_sqlmodel/__captured__/plan.sql"
-- pgdorm Assimilation Plan: <UTC_VER>_03_sqlmodel (03_sqlmodel)
-- Checksum: <CHECKSUM>
-- Ignored tables: alembic_version
-- Preserved unmanaged objects: 3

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
-- [3] (ACCESS EXCLUSIVE) Rename table room_amenity_links -> room_amenity_link
ALTER TABLE public.room_amenity_links
  RENAME TO room_amenity_link;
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
  ALTER COLUMN amenity_id ADD GENERATED BY DEFAULT AS IDENTITY (START WITH 2 INCREMENT BY 1 MINVALUE 1 MAXVALUE 2147483647 CACHE 1 NO CYCLE);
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
  ALTER COLUMN dormitory_id ADD GENERATED BY DEFAULT AS IDENTITY (START WITH 2 INCREMENT BY 1 MINVALUE 1 MAXVALUE 2147483647 CACHE 1 NO CYCLE);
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
  ALTER COLUMN room_id ADD GENERATED BY DEFAULT AS IDENTITY (START WITH 2 INCREMENT BY 1 MINVALUE 1 MAXVALUE 2147483647 CACHE 1 NO CYCLE);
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
-- [34] (ACCESS EXCLUSIVE) Rename constraint rooms_placed_at_not_null to nn_zlginmcy on room
ALTER TABLE public.room
  RENAME CONSTRAINT rooms_placed_at_not_null TO nn_zlginmcy;
-- [35] (ACCESS EXCLUSIVE) Rename constraint rooms_pkey to pk_firfkjph on room
ALTER TABLE public.room
  RENAME CONSTRAINT rooms_pkey TO pk_firfkjph;
-- [36] (ACCESS EXCLUSIVE) Rename constraint rooms_category_id_fkey to fk_bychcyoy on room
ALTER TABLE public.room
  RENAME CONSTRAINT rooms_category_id_fkey TO fk_bychcyoy;
-- [37] (ACCESS EXCLUSIVE) Rename constraint rooms_dormitory_id_fkey to fk_jwckuaya on room
ALTER TABLE public.room
  RENAME CONSTRAINT rooms_dormitory_id_fkey TO fk_jwckuaya;
-- [38] (ACCESS EXCLUSIVE) Add column room_amenity_link.room_amenity_link_id
ALTER TABLE public.room_amenity_link
  ADD COLUMN room_amenity_link_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL;
-- [39] (ACCESS EXCLUSIVE) Rename constraint room_amenity_links_room_id_not_null to nn_mzazpfqi on room_amenity_link
ALTER TABLE public.room_amenity_link
  RENAME CONSTRAINT room_amenity_links_room_id_not_null TO nn_mzazpfqi;
-- [40] (ACCESS EXCLUSIVE) Rename constraint room_amenity_links_amenity_id_not_null to nn_ovzpcron on room_amenity_link
ALTER TABLE public.room_amenity_link
  RENAME CONSTRAINT room_amenity_links_amenity_id_not_null TO nn_ovzpcron;
-- [41] (ACCESS EXCLUSIVE) Drop constraint room_amenity_links_pkey on room_amenity_link
ALTER TABLE public.room_amenity_link
  DROP CONSTRAINT IF EXISTS room_amenity_links_pkey;
-- [42] (ACCESS EXCLUSIVE) Add PRIMARY KEY pk_cldrflgm on room_amenity_link
ALTER TABLE public.room_amenity_link
  ADD CONSTRAINT pk_cldrflgm PRIMARY KEY (room_amenity_link_id);
-- [43] (ACCESS EXCLUSIVE) Rename constraint room_amenity_links_amenity_id_fkey to fk_sdjmkpxy on room_amenity_link
ALTER TABLE public.room_amenity_link
  RENAME CONSTRAINT room_amenity_links_amenity_id_fkey TO fk_sdjmkpxy;
-- [44] (ACCESS EXCLUSIVE) Rename constraint room_amenity_links_room_id_fkey to fk_rvuwkbtr on room_amenity_link
ALTER TABLE public.room_amenity_link
  RENAME CONSTRAINT room_amenity_links_room_id_fkey TO fk_rvuwkbtr;
-- [45] (ACCESS EXCLUSIVE) Rename constraint room_categories_id_not_null to nn_wadehbrx on room_category_type
ALTER TABLE public.room_category_type
  RENAME CONSTRAINT room_categories_id_not_null TO nn_wadehbrx;
-- [46] (ACCESS EXCLUSIVE) Alter column type room_category_type.code -> text
ALTER TABLE public.room_category_type
  ALTER COLUMN code TYPE TEXT;
-- [47] (ACCESS EXCLUSIVE) Rename constraint room_categories_code_not_null to nn_tcluijbm on room_category_type
ALTER TABLE public.room_category_type
  RENAME CONSTRAINT room_categories_code_not_null TO nn_tcluijbm;
-- [48] (ACCESS EXCLUSIVE) Rename constraint room_categories_pkey to pk_isqnmxfy on room_category_type
ALTER TABLE public.room_category_type
  RENAME CONSTRAINT room_categories_pkey TO pk_isqnmxfy;
-- [49] (ACCESS EXCLUSIVE) Rename constraint room_categories_code_key to uq_wzwrddnw on room_category_type
ALTER TABLE public.room_category_type
  RENAME CONSTRAINT room_categories_code_key TO uq_wzwrddnw;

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
-- [post-3] (SHARE UPDATE EXCLUSIVE) Build unique index CONCURRENTLY uq_tsojtsia
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS uq_tsojtsia
  ON public.room_amenity_link (room_id, amenity_id);
-- [post-4] (ACCESS EXCLUSIVE) Attach UNIQUE constraint uq_tsojtsia via index
ALTER TABLE public.room_amenity_link
  ADD CONSTRAINT uq_tsojtsia UNIQUE USING INDEX uq_tsojtsia;
-- [post-5] (SHARE UPDATE EXCLUSIVE) Create index ix_bmxdtsiq on room_amenity_link
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_bmxdtsiq
  ON public.room_amenity_link (amenity_id);
-- [post-6] (NONE) Seed new TypeTable rows for room_category_type
-- (Parameterized query executed automatically by pgm.finalize_external())
INSERT INTO public.room_category_type (room_category_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6)
ON CONFLICT (room_category_type_id) DO NOTHING;
```
<!-- /dorm:assimilation-case -->

## 4. Apply directly with `upgrade_schema()`

With zero unmanaged view dependencies, apply `ap.plan.ops` directly via `pgm.Migration` + `pgm.upgrade_schema(..., allow_breaking=True, allow_destructive=True, ignore_tables=APP.ignore_tables)` (same pattern as [SQLAlchemy Step 4](sqlalchemy.md#4-apply-directly-with-upgrade_schema)), then confirm zero drift with `pgdorm ... status`.

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← SQLAlchemy 2](sqlalchemy.md) | [Django ORM →](django.md) |
<!-- /dorm:nav -->
