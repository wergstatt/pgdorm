# Assimilating SQLAlchemy 2

[← Assimilation hub](../index.md) · **Live test fixture:** [`frameworks/02_sqlalchemy/`](../../../tests/integration/migrations/onboarding/frameworks/02_sqlalchemy/schema.sql)

SQLAlchemy 2 + Alembic projects typically share four recognizable patterns in PostgreSQL:

1. An `alembic_version` metadata table that must stay untouched during cutover (`--ignore-table alembic_version`).
2. Plural table names with bare `id BIGSERIAL` primary keys and `ForeignKey(...)` columns **without** `index=True` (SQLAlchemy does not auto-index foreign keys by default).
3. Bare secondary association tables (`Table("room_amenities", ..., primary_key=True)`) using a composite primary key instead of a surrogate key.
4. Lookup tables (`room_categories`) modeled as ordinary tables with `String(32)` codes.

## 1. Before & After — Table-by-Table Schema Comparison

Run `pgdorm scaffold` against the live database to emit compliant `pgdorm` models alongside `ADOPTION_MAP` and `APP` while keeping `alembic_version` untouched:

```bash
pgdorm --dsn "$DATABASE_URL" --ignore-table alembic_version \
  scaffold --type-table room_categories --out app/models.py
```

Every original SQLAlchemy 2 model lines up directly beside its scaffolded `pgdorm` class below:

<!-- dorm:assimilation-case frameworks/02_sqlalchemy compare -->
<div class="dorm-compare" markdown="1">
<div class="dorm-compare__head" aria-hidden="true">
<div class="dorm-compare__col-head dorm-compare__col-head--before">Before · SQLAlchemy 2</div>
<div class="dorm-compare__col-head dorm-compare__col-head--after">After · pgdorm (scaffolded)</div>
</div>

<div class="dorm-compare__row" markdown="1">
<div class="dorm-compare__bar"><span class="dorm-compare__title">Imports &amp; base setup</span></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · SQLAlchemy 2</div>

```python
from datetime import datetime
from decimal import Decimal
from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Table,
    func,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

class Base(DeclarativeBase):
    pass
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
<div class="dorm-compare__pane-label" aria-hidden="true">Before · SQLAlchemy 2</div>

```python
class RoomCategory(Base):
    __tablename__ = "room_categories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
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
<div class="dorm-compare__pane-label" aria-hidden="true">Before · SQLAlchemy 2</div>

```python
class Amenity(Base):
    __tablename__ = "amenities"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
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
<div class="dorm-compare__pane-label" aria-hidden="true">Before · SQLAlchemy 2</div>

```python
class Dormitory(Base):
    __tablename__ = "dormitories"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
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
<div class="dorm-compare__pane-label" aria-hidden="true">Before · SQLAlchemy 2</div>

```python
class Room(Base):
    __tablename__ = "rooms"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    dormitory_id: Mapped[int] = mapped_column(
        ForeignKey("dormitories.id", ondelete="CASCADE"), nullable=False
    )
    category_id: Mapped[int] = mapped_column(ForeignKey("room_categories.id"), nullable=False)
    nightly_eur: Mapped[Decimal] = mapped_column(
        Numeric(10, 2), server_default=text("0.00"), nullable=False
    )
    placed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    amenities: Mapped[list[Amenity]] = relationship(secondary=room_amenities)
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
    placed_at: pg.Col[datetime] = pg.col(default=pg.now())
```

</div>
</div>

<div class="dorm-compare__row" markdown="1">
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>room_amenities</code> → <code>room_amenity</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--primary">+ room_amenity_id IDENTITY</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · SQLAlchemy 2</div>

```python
room_amenities = Table(
    "room_amenities",
    Base.metadata,
    Column("room_id", ForeignKey("rooms.id", ondelete="CASCADE"), primary_key=True),
    Column("amenity_id", ForeignKey("amenities.id", ondelete="CASCADE"), primary_key=True),
)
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

```python title="Generated by pgdorm scaffold · tests/integration/migrations/onboarding/frameworks/02_sqlalchemy/__captured__/scaffold.py.txt"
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
    ignore_tables=frozenset({'alembic_version'}),
)


APP = pgm.MigrationApp(tables=(RoomCategoryType, Amenity, Dormitory, Room, RoomAmenity), ignore_tables=frozenset({'alembic_version'}))
```

</details>

<details class="contender" data-label="Complete Original Models (SQLAlchemy 2)" markdown="1">
<summary>Complete Original Models (SQLAlchemy 2)</summary>

```python title="tests/integration/migrations/onboarding/frameworks/02_sqlalchemy/source.py.txt"
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Table,
    func,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


room_amenities = Table(
    "room_amenities",
    Base.metadata,
    Column("room_id", ForeignKey("rooms.id", ondelete="CASCADE"), primary_key=True),
    Column("amenity_id", ForeignKey("amenities.id", ondelete="CASCADE"), primary_key=True),
)


class RoomCategory(Base):
    __tablename__ = "room_categories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)


class Dormitory(Base):
    __tablename__ = "dormitories"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Room(Base):
    __tablename__ = "rooms"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    dormitory_id: Mapped[int] = mapped_column(
        ForeignKey("dormitories.id", ondelete="CASCADE"), nullable=False
    )
    category_id: Mapped[int] = mapped_column(ForeignKey("room_categories.id"), nullable=False)
    nightly_eur: Mapped[Decimal] = mapped_column(
        Numeric(10, 2), server_default=text("0.00"), nullable=False
    )
    placed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    amenities: Mapped[list[Amenity]] = relationship(secondary=room_amenities)


class Amenity(Base):
    __tablename__ = "amenities"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
```

</details>

<details class="contender" data-label="PostgreSQL DDL (schema.sql)" markdown="1">
<summary>PostgreSQL DDL (schema.sql)</summary>

```sql title="tests/integration/migrations/onboarding/frameworks/02_sqlalchemy/schema.sql"
CREATE TABLE alembic_version (
    version_num VARCHAR(32) NOT NULL PRIMARY KEY
);

CREATE TABLE room_categories (
    id INTEGER NOT NULL PRIMARY KEY,
    code VARCHAR(32) NOT NULL UNIQUE
);

CREATE TABLE dormitories (
    id BIGSERIAL NOT NULL PRIMARY KEY,
    email VARCHAR(120) NOT NULL UNIQUE,
    is_active BOOLEAN NOT NULL DEFAULT true,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE rooms (
    id BIGSERIAL NOT NULL PRIMARY KEY,
    dormitory_id BIGINT NOT NULL REFERENCES dormitories(id) ON DELETE CASCADE,
    category_id INTEGER NOT NULL REFERENCES room_categories(id),
    nightly_eur NUMERIC(10, 2) NOT NULL DEFAULT 0.00,
    placed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE amenities (
    id BIGSERIAL NOT NULL PRIMARY KEY,
    name VARCHAR(64) NOT NULL UNIQUE
);

CREATE TABLE room_amenities (
    room_id BIGINT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    amenity_id BIGINT NOT NULL REFERENCES amenities(id) ON DELETE CASCADE,
    PRIMARY KEY (room_id, amenity_id)
);
```

</details>

<details class="contender" data-label="Live Seed Data (seed.sql)" markdown="1">
<summary>Live Seed Data (seed.sql)</summary>

```sql title="tests/integration/migrations/onboarding/frameworks/02_sqlalchemy/seed.sql"
INSERT INTO alembic_version (version_num) VALUES ('20261128_0001');
INSERT INTO room_categories (id, code) VALUES (1, 'bunk'), (2, 'pod'), (3, 'private');
INSERT INTO dormitories (email) VALUES ('lisbon@dorm.example');
INSERT INTO rooms (dormitory_id, category_id, nightly_eur) VALUES (1, 2, 79.00);
INSERT INTO amenities (name) VALUES ('annual');
INSERT INTO room_amenities (room_id, amenity_id) VALUES (1, 1);
```

</details>
<!-- /dorm:assimilation-case -->

## 2. Live catalog audit

Pass `--ignore-table alembic_version` so Alembic's revision history is neither audited nor dropped. `audit-schema` immediately flags every plural table, bare `id` PK, `BIGSERIAL`, unindexed foreign key, composite PK on `room_amenities`, and `room_categories` as a `TYPE_TABLE_CANDIDATE`.

<!-- dorm:assimilation-case frameworks/02_sqlalchemy audit -->
<div class="dorm-audit">
<div class="dorm-audit__head">
<div><span class="dorm-pill dorm-pill--ok">migratable · exit 0</span></div>
<div class="dorm-audit__summary"><span class="dorm-pill dorm-pill--primary">10 migration</span><span class="dorm-pill dorm-pill--warn">3 unmanaged</span><span class="dorm-pill dorm-pill--muted">8 info</span></div>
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
<summary>Inspect raw machine-readable audit JSON (tests/integration/migrations/onboarding/frameworks/02_sqlalchemy/__captured__/audit.json)</summary>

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

Because no unmanaged views or routines block the renames, this entire plan can be applied straight through `pgdorm`'s online migration runner (`upgrade_schema()`), automatically creating every missing FK index `CONCURRENTLY` and promoting `room_amenity` to a surrogate `BIGINT GENERATED BY DEFAULT AS IDENTITY` PK with `UNIQUE (order_id, amenity_id)`.

<!-- dorm:assimilation-case frameworks/02_sqlalchemy plan -->
```sql title="Generated by pgdorm adopt-plan --format sql · tests/integration/migrations/onboarding/frameworks/02_sqlalchemy/__captured__/plan.sql"
-- pgdorm Assimilation Plan: <UTC_VER>_02_sqlalchemy (02_sqlalchemy)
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
  ALTER COLUMN amenity_id ADD GENERATED BY DEFAULT AS IDENTITY (START WITH 2 INCREMENT BY 1 MINVALUE 1 MAXVALUE 9223372036854775807 CACHE 1 NO CYCLE);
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
  ALTER COLUMN dormitory_id ADD GENERATED BY DEFAULT AS IDENTITY (START WITH 2 INCREMENT BY 1 MINVALUE 1 MAXVALUE 9223372036854775807 CACHE 1 NO CYCLE);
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
  ALTER COLUMN room_id ADD GENERATED BY DEFAULT AS IDENTITY (START WITH 2 INCREMENT BY 1 MINVALUE 1 MAXVALUE 9223372036854775807 CACHE 1 NO CYCLE);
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
-- [38] (ACCESS EXCLUSIVE) Add column room_amenity.room_amenity_id
ALTER TABLE public.room_amenity
  ADD COLUMN room_amenity_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL;
-- [39] (ACCESS EXCLUSIVE) Rename constraint room_amenities_room_id_not_null to nn_qcmpgrsp on room_amenity
ALTER TABLE public.room_amenity
  RENAME CONSTRAINT room_amenities_room_id_not_null TO nn_qcmpgrsp;
-- [40] (ACCESS EXCLUSIVE) Rename constraint room_amenities_amenity_id_not_null to nn_kryyflle on room_amenity
ALTER TABLE public.room_amenity
  RENAME CONSTRAINT room_amenities_amenity_id_not_null TO nn_kryyflle;
-- [41] (ACCESS EXCLUSIVE) Drop constraint room_amenities_pkey on room_amenity
ALTER TABLE public.room_amenity
  DROP CONSTRAINT IF EXISTS room_amenities_pkey;
-- [42] (ACCESS EXCLUSIVE) Add PRIMARY KEY pk_xudslugu on room_amenity
ALTER TABLE public.room_amenity
  ADD CONSTRAINT pk_xudslugu PRIMARY KEY (room_amenity_id);
-- [43] (ACCESS EXCLUSIVE) Rename constraint room_amenities_amenity_id_fkey to fk_vuwedsry on room_amenity
ALTER TABLE public.room_amenity
  RENAME CONSTRAINT room_amenities_amenity_id_fkey TO fk_vuwedsry;
-- [44] (ACCESS EXCLUSIVE) Rename constraint room_amenities_room_id_fkey to fk_oghwrars on room_amenity
ALTER TABLE public.room_amenity
  RENAME CONSTRAINT room_amenities_room_id_fkey TO fk_oghwrars;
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

> [!TIP]
> **Post-assimilation ergonomics:** Once assimilated, `Order.dormitory_id` matches `Account.dormitory_id`, so `pg.select(Order, Account).join(Account)` automatically emits `JOIN account USING (dormitory_id)` — and every foreign key is backed by an index verified by `JoinLintError`.

## 4. Apply directly with `upgrade_schema()`

Because no unmanaged views or routines block the renames, wrap `ap.plan.ops` in a `Migration` and apply it online (table/column renames are `BREAKING` hazards, so `allow_breaking=True` opts in explicitly):

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#assimilate_sqlalchemy -->
```python title="tests/unit/docs/test_doc_guide_snippets.py · assimilate_sqlalchemy"
async def assimilate_sqlalchemy(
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
            title="sqlalchemy_billing",
        )
        mig = pgm.Migration(
            version=ap.plan.version,
            title=ap.plan.title,
            ops=ap.plan.ops,
        )
        await pgm.upgrade_schema(
            pool,
            (mig,),
            schema=schema,
            tables=app.tables,
            online=True,
            allow_breaking=True,
            allow_destructive=True,
            ignore_tables=app.ignore_tables,
        )
        drift = await pgm.check_drift(
            pool,
            schema=schema,
            tables=app.tables,
            ignore_tables=app.ignore_tables,
        )
        assert drift.in_sync
```
<!-- /dorm:test-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Pure SQL](pure-sql.md) | [SQLModel →](sqlmodel.md) |
<!-- /dorm:nav -->
