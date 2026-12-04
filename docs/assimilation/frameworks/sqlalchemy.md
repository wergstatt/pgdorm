# Assimilating SQLAlchemy 2

[← Assimilation hub](../index.md) · **Live test fixture:** [`frameworks/02_sqlalchemy/`](../../../tests/integration/migrations/onboarding/frameworks/02_sqlalchemy/schema.sql)

SQLAlchemy 2 + Alembic projects typically share four recognizable patterns in PostgreSQL:

1. An `alembic_version` metadata table that must stay untouched during cutover (`--ignore-table alembic_version`).
2. Plural table names with bare `id BIGSERIAL` primary keys and `ForeignKey(...)` columns **without** `index=True` (SQLAlchemy does not auto-index foreign keys by default).
3. Bare secondary association tables (`Table("order_tags", ..., primary_key=True)`) using a composite primary key instead of a surrogate key.
4. Lookup tables (`order_statuses`) modeled as ordinary tables with `String(32)` codes.

## 1. Before & After — Table-by-Table Schema Comparison

Run `pgdorm scaffold` against the live database to emit compliant `pgdorm` models alongside `ADOPTION_MAP` and `APP` while keeping `alembic_version` untouched:

```bash
pgdorm --dsn "$DATABASE_URL" --ignore-table alembic_version \
  scaffold --type-table order_statuses --out app/models.py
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
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>order_statuses</code> → <code>order_status_type</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--ok">TypeTable + IntEnum</span><span class="dorm-pill dorm-pill--primary">id → order_status_type_id</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · SQLAlchemy 2</div>

```python
class OrderStatus(Base):
    __tablename__ = "order_statuses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
```

</div>
<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">After · pgdorm (scaffolded)</div>

```python
class OrderStatusType(pg.TypeTable):
    PENDING = 1
    PAID = 2
    CANCELLED = 3
```

</div>
</div>

<div class="dorm-compare__row" markdown="1">
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>accounts</code> → <code>account</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--ok">SERIAL → IDENTITY</span><span class="dorm-pill dorm-pill--primary">id → account_id</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · SQLAlchemy 2</div>

```python
class Account(Base):
    __tablename__ = "accounts"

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
class Account(pg.Table):
    account_id: pg.Col[int] = pg.pk(default=pg.identity())
    email: pg.Col[str] = pg.col(max_len=120, unique=True)
    is_active: pg.Col[bool] = pg.col(default=True)
    created_at: pg.Col[datetime] = pg.col(default=pg.now())
```

</div>
</div>

<div class="dorm-compare__row" markdown="1">
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>orders</code> → <code>order_record</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--ok">SERIAL → IDENTITY</span><span class="dorm-pill dorm-pill--primary">id → order_record_id</span><span class="dorm-pill dorm-pill--primary">status_id → order_status_type_id</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · SQLAlchemy 2</div>

```python
class Order(Base):
    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False
    )
    status_id: Mapped[int] = mapped_column(ForeignKey("order_statuses.id"), nullable=False)
    total_eur: Mapped[Decimal] = mapped_column(
        Numeric(10, 2), server_default=text("0.00"), nullable=False
    )
    placed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    tags: Mapped[list[Tag]] = relationship(secondary=order_tags)
```

</div>
<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">After · pgdorm (scaffolded)</div>

```python
class OrderRecord(pg.Table):
    order_record_id: pg.Col[int] = pg.pk(default=pg.identity())
    account_id: pg.Col[int] = pg.fk(Account, on_delete=pg.enums.OnDelete.CASCADE)
    order_status_type_id: pg.Col[OrderStatusType] = pg.fk(OrderStatusType, on_delete=pg.enums.OnDelete.NO_ACTION)
    total_eur: pg.Col[Decimal] = pg.col(precision=10, scale=2, default=Decimal('0.00'))
    placed_at: pg.Col[datetime] = pg.col(default=pg.now())
```

</div>
</div>

<div class="dorm-compare__row" markdown="1">
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>tags</code> → <code>tag</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--ok">SERIAL → IDENTITY</span><span class="dorm-pill dorm-pill--primary">id → tag_id</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · SQLAlchemy 2</div>

```python
class Tag(Base):
    __tablename__ = "tags"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
```

</div>
<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">After · pgdorm (scaffolded)</div>

```python
class Tag(pg.Table):
    tag_id: pg.Col[int] = pg.pk(default=pg.identity())
    name: pg.Col[str] = pg.col(max_len=64, unique=True)
```

</div>
</div>

<div class="dorm-compare__row" markdown="1">
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>order_tags</code> → <code>order_tag</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--primary">+ order_tag_id IDENTITY</span><span class="dorm-pill dorm-pill--primary">order_id → order_record_id</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · SQLAlchemy 2</div>

```python
order_tags = Table(
    "order_tags",
    Base.metadata,
    Column("order_id", ForeignKey("orders.id", ondelete="CASCADE"), primary_key=True),
    Column("tag_id", ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True),
)
```

</div>
<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">After · pgdorm (scaffolded)</div>

```python
class OrderTag(pg.Table):
    order_tag_id: pg.Col[int] = pg.pk(default=pg.identity())
    order_record_id: pg.Col[int] = pg.fk(OrderRecord, on_delete=pg.enums.OnDelete.CASCADE)
    tag_id: pg.Col[int] = pg.fk(Tag, on_delete=pg.enums.OnDelete.CASCADE)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.Unique(cls.order_record_id, cls.tag_id),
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


class OrderStatusType(pg.TypeTable):
    PENDING = 1
    PAID = 2
    CANCELLED = 3


class Account(pg.Table):
    account_id: pg.Col[int] = pg.pk(default=pg.identity())
    email: pg.Col[str] = pg.col(max_len=120, unique=True)
    is_active: pg.Col[bool] = pg.col(default=True)
    created_at: pg.Col[datetime] = pg.col(default=pg.now())


class OrderRecord(pg.Table):
    order_record_id: pg.Col[int] = pg.pk(default=pg.identity())
    account_id: pg.Col[int] = pg.fk(Account, on_delete=pg.enums.OnDelete.CASCADE)
    order_status_type_id: pg.Col[OrderStatusType] = pg.fk(OrderStatusType, on_delete=pg.enums.OnDelete.NO_ACTION)
    total_eur: pg.Col[Decimal] = pg.col(precision=10, scale=2, default=Decimal('0.00'))
    placed_at: pg.Col[datetime] = pg.col(default=pg.now())


class Tag(pg.Table):
    tag_id: pg.Col[int] = pg.pk(default=pg.identity())
    name: pg.Col[str] = pg.col(max_len=64, unique=True)


class OrderTag(pg.Table):
    order_tag_id: pg.Col[int] = pg.pk(default=pg.identity())
    order_record_id: pg.Col[int] = pg.fk(OrderRecord, on_delete=pg.enums.OnDelete.CASCADE)
    tag_id: pg.Col[int] = pg.fk(Tag, on_delete=pg.enums.OnDelete.CASCADE)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.Unique(cls.order_record_id, cls.tag_id),
        )


ADOPTION_MAP = pgm.AdoptionMap(
    tables={
        'accounts': pgm.TableMapping(target='account', columns={'id': 'account_id'}, pk_strategy=pgm.enums.PkStrategy.RENAME, migrate_serial_to_identity=True),
        'order_statuses': pgm.TableMapping(target='order_status_type', columns={'id': 'order_status_type_id'}, as_type_table=True, pk_strategy=pgm.enums.PkStrategy.RENAME),
        'order_tags': pgm.TableMapping(target='order_tag', columns={'order_id': 'order_record_id'}, pk_strategy=pgm.enums.PkStrategy.ADD_SURROGATE),
        'orders': pgm.TableMapping(target='order_record', columns={'id': 'order_record_id', 'status_id': 'order_status_type_id'}, pk_strategy=pgm.enums.PkStrategy.RENAME, migrate_serial_to_identity=True),
        'tags': pgm.TableMapping(target='tag', columns={'id': 'tag_id'}, pk_strategy=pgm.enums.PkStrategy.RENAME, migrate_serial_to_identity=True),
    },
    ignore_tables=frozenset({'alembic_version'}),
)


APP = pgm.MigrationApp(tables=(OrderStatusType, Account, OrderRecord, Tag, OrderTag), ignore_tables=frozenset({'alembic_version'}))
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


order_tags = Table(
    "order_tags",
    Base.metadata,
    Column("order_id", ForeignKey("orders.id", ondelete="CASCADE"), primary_key=True),
    Column("tag_id", ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True),
)


class OrderStatus(Base):
    __tablename__ = "order_statuses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)


class Account(Base):
    __tablename__ = "accounts"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False
    )
    status_id: Mapped[int] = mapped_column(ForeignKey("order_statuses.id"), nullable=False)
    total_eur: Mapped[Decimal] = mapped_column(
        Numeric(10, 2), server_default=text("0.00"), nullable=False
    )
    placed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    tags: Mapped[list[Tag]] = relationship(secondary=order_tags)


class Tag(Base):
    __tablename__ = "tags"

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

CREATE TABLE order_statuses (
    id INTEGER NOT NULL PRIMARY KEY,
    code VARCHAR(32) NOT NULL UNIQUE
);

CREATE TABLE accounts (
    id BIGSERIAL NOT NULL PRIMARY KEY,
    email VARCHAR(120) NOT NULL UNIQUE,
    is_active BOOLEAN NOT NULL DEFAULT true,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE orders (
    id BIGSERIAL NOT NULL PRIMARY KEY,
    account_id BIGINT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    status_id INTEGER NOT NULL REFERENCES order_statuses(id),
    total_eur NUMERIC(10, 2) NOT NULL DEFAULT 0.00,
    placed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE tags (
    id BIGSERIAL NOT NULL PRIMARY KEY,
    name VARCHAR(64) NOT NULL UNIQUE
);

CREATE TABLE order_tags (
    order_id BIGINT NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    tag_id BIGINT NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    PRIMARY KEY (order_id, tag_id)
);
```

</details>

<details class="contender" data-label="Live Seed Data (seed.sql)" markdown="1">
<summary>Live Seed Data (seed.sql)</summary>

```sql title="tests/integration/migrations/onboarding/frameworks/02_sqlalchemy/seed.sql"
INSERT INTO alembic_version (version_num) VALUES ('20261128_0001');
INSERT INTO order_statuses (id, code) VALUES (1, 'pending'), (2, 'paid'), (3, 'cancelled');
INSERT INTO accounts (email) VALUES ('alice@example.com');
INSERT INTO orders (account_id, status_id, total_eur) VALUES (1, 2, 79.00);
INSERT INTO tags (name) VALUES ('annual');
INSERT INTO order_tags (order_id, tag_id) VALUES (1, 1);
```

</details>
<!-- /dorm:assimilation-case -->

## 2. Live catalog audit

Pass `--ignore-table alembic_version` so Alembic's revision history is neither audited nor dropped. `audit-schema` immediately flags every plural table, bare `id` PK, `BIGSERIAL`, unindexed foreign key, composite PK on `order_tags`, and `order_statuses` as a `TYPE_TABLE_CANDIDATE`.

<!-- dorm:assimilation-case frameworks/02_sqlalchemy audit -->
<div class="dorm-audit">
<div class="dorm-audit__head">
<div><span class="dorm-pill dorm-pill--ok">migratable · exit 0</span></div>
<div class="dorm-audit__summary"><span class="dorm-pill dorm-pill--primary">13 migration</span><span class="dorm-pill dorm-pill--muted">6 info</span></div>
</div>
<ul class="dorm-audit__list">
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">UNINDEXED_FK</span></div><span class="dorm-audit__target">order_tags · order_tags_tag_id_fkey</span></div><div class="dorm-audit__detail">FK &#x27;order_tags_tag_id_fkey&#x27; on order_tags(tag_id) has no covering B-tree index.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">UNINDEXED_FK</span></div><span class="dorm-audit__target">orders · orders_account_id_fkey</span></div><div class="dorm-audit__detail">FK &#x27;orders_account_id_fkey&#x27; on orders(account_id) has no covering B-tree index.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">UNINDEXED_FK</span></div><span class="dorm-audit__target">orders · orders_status_id_fkey</span></div><div class="dorm-audit__detail">FK &#x27;orders_status_id_fkey&#x27; on orders(status_id) has no covering B-tree index.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">TABLE_NAME_PLURAL</span></div><span class="dorm-audit__target">accounts</span></div><div class="dorm-audit__detail">Table &#x27;accounts&#x27; appears plural; assimilate to singular snake_case.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">TABLE_NAME_PLURAL</span></div><span class="dorm-audit__target">order_statuses</span></div><div class="dorm-audit__detail">Table &#x27;order_statuses&#x27; appears plural; assimilate to singular snake_case.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">TABLE_NAME_PLURAL</span></div><span class="dorm-audit__target">order_tags</span></div><div class="dorm-audit__detail">Table &#x27;order_tags&#x27; appears plural; assimilate to singular snake_case.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">TABLE_NAME_PLURAL</span></div><span class="dorm-audit__target">orders</span></div><div class="dorm-audit__detail">Table &#x27;orders&#x27; appears plural; assimilate to singular snake_case.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">TABLE_NAME_PLURAL</span></div><span class="dorm-audit__target">tags</span></div><div class="dorm-audit__detail">Table &#x27;tags&#x27; appears plural; assimilate to singular snake_case.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_NAME_MISMATCH</span></div><span class="dorm-audit__target">accounts · id</span></div><div class="dorm-audit__detail">Table &#x27;accounts&#x27; PK is &#x27;id&#x27; instead of &#x27;accounts_id&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_NAME_MISMATCH</span></div><span class="dorm-audit__target">order_statuses · id</span></div><div class="dorm-audit__detail">Table &#x27;order_statuses&#x27; PK is &#x27;id&#x27; instead of &#x27;order_statuses_id&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_COMPOSITE</span></div><span class="dorm-audit__target">order_tags · order_id,tag_id</span></div><div class="dorm-audit__detail">Table &#x27;order_tags&#x27; uses composite PK (order_id, tag_id).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_NAME_MISMATCH</span></div><span class="dorm-audit__target">orders · id</span></div><div class="dorm-audit__detail">Table &#x27;orders&#x27; PK is &#x27;id&#x27; instead of &#x27;orders_id&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_NAME_MISMATCH</span></div><span class="dorm-audit__target">tags · id</span></div><div class="dorm-audit__detail">Table &#x27;tags&#x27; PK is &#x27;id&#x27; instead of &#x27;tags_id&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">SERIAL_COLUMN</span></div><span class="dorm-audit__target">accounts · id</span></div><div class="dorm-audit__detail">Column accounts.id uses owned SERIAL sequence default (nextval(&#x27;accounts_id_seq&#x27;::regclass)).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">SERIAL_COLUMN</span></div><span class="dorm-audit__target">orders · id</span></div><div class="dorm-audit__detail">Column orders.id uses owned SERIAL sequence default (nextval(&#x27;orders_id_seq&#x27;::regclass)).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">SERIAL_COLUMN</span></div><span class="dorm-audit__target">tags · id</span></div><div class="dorm-audit__detail">Column tags.id uses owned SERIAL sequence default (nextval(&#x27;tags_id_seq&#x27;::regclass)).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">TYPE_TABLE_CANDIDATE</span></div><span class="dorm-audit__target">accounts</span></div><div class="dorm-audit__detail">Table &#x27;accounts&#x27; looks like a lookup table (Single bigint PK + unique character varying(120) <code>email</code>, referenced by orders.)</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">TYPE_TABLE_CANDIDATE</span></div><span class="dorm-audit__target">order_statuses</span></div><div class="dorm-audit__detail">Table &#x27;order_statuses&#x27; looks like a lookup table (Single integer PK + unique character varying(32) <code>code</code>, referenced by orders.)</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">TYPE_TABLE_CANDIDATE</span></div><span class="dorm-audit__target">tags</span></div><div class="dorm-audit__detail">Table &#x27;tags&#x27; looks like a lookup table (Single bigint PK + unique character varying(64) <code>name</code>, referenced by order_tags.)</div></li>
</ul>
</div>

<details class="wire" markdown="1">
<summary>Inspect raw machine-readable audit JSON (tests/integration/migrations/onboarding/frameworks/02_sqlalchemy/__captured__/audit.json)</summary>

```json
{
  "counts": {
    "blocker": 0,
    "info": 6,
    "migration_required": 13,
    "unmanaged": 0
  },
  "findings": [
    {
      "auto_fixable": true,
      "category": "indexes",
      "code": "UNINDEXED_FK",
      "doc_anchor": "constraints-and-indexes",
      "message": "FK 'order_tags_tag_id_fkey' on order_tags(tag_id) has no covering B-tree index.",
      "object_kind": "foreign_key",
      "object_name": "order_tags_tag_id_fkey",
      "severity": "migration_required",
      "suggestion": "Assimilation plans online `CREATE INDEX CONCURRENTLY` for uncovered FKs.",
      "table": "order_tags"
    },
    {
      "auto_fixable": true,
      "category": "indexes",
      "code": "UNINDEXED_FK",
      "doc_anchor": "constraints-and-indexes",
      "message": "FK 'orders_account_id_fkey' on orders(account_id) has no covering B-tree index.",
      "object_kind": "foreign_key",
      "object_name": "orders_account_id_fkey",
      "severity": "migration_required",
      "suggestion": "Assimilation plans online `CREATE INDEX CONCURRENTLY` for uncovered FKs.",
      "table": "orders"
    },
    {
      "auto_fixable": true,
      "category": "indexes",
      "code": "UNINDEXED_FK",
      "doc_anchor": "constraints-and-indexes",
      "message": "FK 'orders_status_id_fkey' on orders(status_id) has no covering B-tree index.",
      "object_kind": "foreign_key",
      "object_name": "orders_status_id_fkey",
      "severity": "migration_required",
      "suggestion": "Assimilation plans online `CREATE INDEX CONCURRENTLY` for uncovered FKs.",
      "table": "orders"
    },
    {
      "auto_fixable": true,
      "category": "naming",
      "code": "TABLE_NAME_PLURAL",
      "doc_anchor": "table-naming",
      "message": "Table 'accounts' appears plural; assimilate to singular snake_case.",
      "object_kind": "table",
      "object_name": "accounts",
      "severity": "migration_required",
      "suggestion": "Rename table to singular snake_case via AdoptionMap.",
      "table": "accounts"
    },
    {
      "auto_fixable": true,
      "category": "naming",
      "code": "TABLE_NAME_PLURAL",
      "doc_anchor": "table-naming",
      "message": "Table 'order_statuses' appears plural; assimilate to singular snake_case.",
      "object_kind": "table",
      "object_name": "order_statuses",
      "severity": "migration_required",
      "suggestion": "Rename table to singular snake_case via AdoptionMap.",
      "table": "order_statuses"
    },
    {
      "auto_fixable": true,
      "category": "naming",
      "code": "TABLE_NAME_PLURAL",
      "doc_anchor": "table-naming",
      "message": "Table 'order_tags' appears plural; assimilate to singular snake_case.",
      "object_kind": "table",
      "object_name": "order_tags",
      "severity": "migration_required",
      "suggestion": "Rename table to singular snake_case via AdoptionMap.",
      "table": "order_tags"
    },
    {
      "auto_fixable": true,
      "category": "naming",
      "code": "TABLE_NAME_PLURAL",
      "doc_anchor": "table-naming",
      "message": "Table 'orders' appears plural; assimilate to singular snake_case.",
      "object_kind": "table",
      "object_name": "orders",
      "severity": "migration_required",
      "suggestion": "Rename table to singular snake_case via AdoptionMap.",
      "table": "orders"
    },
    {
      "auto_fixable": true,
      "category": "naming",
      "code": "TABLE_NAME_PLURAL",
      "doc_anchor": "table-naming",
      "message": "Table 'tags' appears plural; assimilate to singular snake_case.",
      "object_kind": "table",
      "object_name": "tags",
      "severity": "migration_required",
      "suggestion": "Rename table to singular snake_case via AdoptionMap.",
      "table": "tags"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "PK_NAME_MISMATCH",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Table 'accounts' PK is 'id' instead of 'accounts_id'.",
      "object_kind": "primary_key",
      "object_name": "id",
      "severity": "migration_required",
      "suggestion": "Rename single int/UUID PK to `<table_name>_id`, or add surrogate PK.",
      "table": "accounts"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "PK_NAME_MISMATCH",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Table 'order_statuses' PK is 'id' instead of 'order_statuses_id'.",
      "object_kind": "primary_key",
      "object_name": "id",
      "severity": "migration_required",
      "suggestion": "Rename single int/UUID PK to `<table_name>_id`, or add surrogate PK.",
      "table": "order_statuses"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "PK_COMPOSITE",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Table 'order_tags' uses composite PK (order_id, tag_id).",
      "object_kind": "primary_key",
      "object_name": "order_id,tag_id",
      "severity": "migration_required",
      "suggestion": "Add surrogate `<table_name>_id` PK and demote composite PK to `pg.Unique(...)`.",
      "table": "order_tags"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "PK_NAME_MISMATCH",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Table 'orders' PK is 'id' instead of 'orders_id'.",
      "object_kind": "primary_key",
      "object_name": "id",
      "severity": "migration_required",
      "suggestion": "Rename single int/UUID PK to `<table_name>_id`, or add surrogate PK.",
      "table": "orders"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "PK_NAME_MISMATCH",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Table 'tags' PK is 'id' instead of 'tags_id'.",
      "object_kind": "primary_key",
      "object_name": "id",
      "severity": "migration_required",
      "suggestion": "Rename single int/UUID PK to `<table_name>_id`, or add surrogate PK.",
      "table": "tags"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "SERIAL_COLUMN",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Column accounts.id uses owned SERIAL sequence default (nextval('accounts_id_seq'::regclass)).",
      "object_kind": "column",
      "object_name": "id",
      "severity": "info",
      "suggestion": "Assimilate upgrades SERIAL PKs to IDENTITY; bind uses `server_managed=True`.",
      "table": "accounts"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "SERIAL_COLUMN",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Column orders.id uses owned SERIAL sequence default (nextval('orders_id_seq'::regclass)).",
      "object_kind": "column",
      "object_name": "id",
      "severity": "info",
      "suggestion": "Assimilate upgrades SERIAL PKs to IDENTITY; bind uses `server_managed=True`.",
      "table": "orders"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "SERIAL_COLUMN",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Column tags.id uses owned SERIAL sequence default (nextval('tags_id_seq'::regclass)).",
      "object_kind": "column",
      "object_name": "id",
      "severity": "info",
      "suggestion": "Assimilate upgrades SERIAL PKs to IDENTITY; bind uses `server_managed=True`.",
      "table": "tags"
    },
    {
      "auto_fixable": true,
      "category": "type_table",
      "code": "TYPE_TABLE_CANDIDATE",
      "doc_anchor": "type-table-namespace",
      "message": "Table 'accounts' looks like a lookup table (Single bigint PK + unique character varying(120) `email`, referenced by orders.)",
      "object_kind": "table",
      "object_name": "accounts",
      "severity": "info",
      "suggestion": "Review candidate; pass `--type-table <table>` or `as_type_table=True` to promote.",
      "table": "accounts"
    },
    {
      "auto_fixable": true,
      "category": "type_table",
      "code": "TYPE_TABLE_CANDIDATE",
      "doc_anchor": "type-table-namespace",
      "message": "Table 'order_statuses' looks like a lookup table (Single integer PK + unique character varying(32) `code`, referenced by orders.)",
      "object_kind": "table",
      "object_name": "order_statuses",
      "severity": "info",
      "suggestion": "Review candidate; pass `--type-table <table>` or `as_type_table=True` to promote.",
      "table": "order_statuses"
    },
    {
      "auto_fixable": true,
      "category": "type_table",
      "code": "TYPE_TABLE_CANDIDATE",
      "doc_anchor": "type-table-namespace",
      "message": "Table 'tags' looks like a lookup table (Single bigint PK + unique character varying(64) `name`, referenced by order_tags.)",
      "object_kind": "table",
      "object_name": "tags",
      "severity": "info",
      "suggestion": "Review candidate; pass `--type-table <table>` or `as_type_table=True` to promote.",
      "table": "tags"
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
      "code_column": "email",
      "code_pg_type": "character varying(120)",
      "confidence": "medium",
      "pk_column": "id",
      "pk_pg_type": "bigint",
      "reason": "Single bigint PK + unique character varying(120) `email`, referenced by orders.",
      "referencing_tables": [
        "orders"
      ],
      "table": "accounts"
    },
    {
      "code_column": "code",
      "code_pg_type": "character varying(32)",
      "confidence": "high",
      "pk_column": "id",
      "pk_pg_type": "integer",
      "reason": "Single integer PK + unique character varying(32) `code`, referenced by orders.",
      "referencing_tables": [
        "orders"
      ],
      "table": "order_statuses"
    },
    {
      "code_column": "name",
      "code_pg_type": "character varying(64)",
      "confidence": "high",
      "pk_column": "id",
      "pk_pg_type": "bigint",
      "reason": "Single bigint PK + unique character varying(64) `name`, referenced by order_tags.",
      "referencing_tables": [
        "order_tags"
      ],
      "table": "tags"
    }
  ],
  "unmanaged_objects": {
    "extensions": [],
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

Because no unmanaged views or routines block the renames, this entire plan can be applied straight through `pgdorm`'s online migration runner (`upgrade_schema()`), automatically creating every missing FK index `CONCURRENTLY` and promoting `order_tag` to a surrogate `BIGINT GENERATED BY DEFAULT AS IDENTITY` PK with `UNIQUE (order_id, tag_id)`.

<!-- dorm:assimilation-case frameworks/02_sqlalchemy plan -->
```sql title="Generated by pgdorm adopt-plan --format sql · tests/integration/migrations/onboarding/frameworks/02_sqlalchemy/__captured__/plan.sql"
-- pgdorm Assimilation Plan: <UTC_VER>_02_sqlalchemy (02_sqlalchemy)
-- Checksum: <CHECKSUM>
-- Ignored tables: alembic_version
-- Preserved unmanaged objects: 0

-- ===========================================================================
-- PHASE 2 (TRANSACTIONAL DDL): Atomic pgdorm compiled schema assimilation
-- ===========================================================================
BEGIN;

-- (Optional PRE-DDL hook: DROP blocking views/matviews here)

-- [1] (ACCESS EXCLUSIVE) Rename table accounts -> account
ALTER TABLE public.accounts
  RENAME TO account;
-- [2] (ACCESS EXCLUSIVE) Rename table order_statuses -> order_status_type
ALTER TABLE public.order_statuses
  RENAME TO order_status_type;
-- [3] (ACCESS EXCLUSIVE) Rename table order_tags -> order_tag
ALTER TABLE public.order_tags
  RENAME TO order_tag;
-- [4] (ACCESS EXCLUSIVE) Rename table orders -> order_record
ALTER TABLE public.orders
  RENAME TO order_record;
-- [5] (ACCESS EXCLUSIVE) Rename table tags -> tag
ALTER TABLE public.tags
  RENAME TO tag;
-- [6] (ACCESS EXCLUSIVE) Rename column account.id -> account_id
ALTER TABLE public.account
  RENAME COLUMN id TO account_id;
-- [7] (ACCESS EXCLUSIVE) Rename column order_status_type.id -> order_status_type_id
ALTER TABLE public.order_status_type
  RENAME COLUMN id TO order_status_type_id;
-- [8] (ACCESS EXCLUSIVE) Rename column order_tag.order_id -> order_record_id
ALTER TABLE public.order_tag
  RENAME COLUMN order_id TO order_record_id;
-- [9] (ACCESS EXCLUSIVE) Rename column order_record.id -> order_record_id
ALTER TABLE public.order_record
  RENAME COLUMN id TO order_record_id;
-- [10] (ACCESS EXCLUSIVE) Rename column order_record.status_id -> order_status_type_id
ALTER TABLE public.order_record
  RENAME COLUMN status_id TO order_status_type_id;
-- [11] (ACCESS EXCLUSIVE) Rename column tag.id -> tag_id
ALTER TABLE public.tag
  RENAME COLUMN id TO tag_id;
-- [12] (ACCESS EXCLUSIVE) Drop default on account.account_id
ALTER TABLE public.account
  ALTER COLUMN account_id DROP DEFAULT;
-- [13] (ACCESS EXCLUSIVE) Add identity on account.account_id
ALTER TABLE public.account
  ALTER COLUMN account_id ADD GENERATED BY DEFAULT AS IDENTITY;
-- [14] (ACCESS EXCLUSIVE) Drop default on order_record.order_record_id
ALTER TABLE public.order_record
  ALTER COLUMN order_record_id DROP DEFAULT;
-- [15] (ACCESS EXCLUSIVE) Add identity on order_record.order_record_id
ALTER TABLE public.order_record
  ALTER COLUMN order_record_id ADD GENERATED BY DEFAULT AS IDENTITY;
-- [16] (ACCESS EXCLUSIVE) Alter column type order_status_type.code -> text
ALTER TABLE public.order_status_type
  ALTER COLUMN code TYPE TEXT;
-- [17] (ACCESS EXCLUSIVE) Add column order_tag.order_tag_id
ALTER TABLE public.order_tag
  ADD COLUMN order_tag_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL;
-- [18] (ACCESS EXCLUSIVE) Drop constraint order_tags_pkey on order_tag
ALTER TABLE public.order_tag
  DROP CONSTRAINT IF EXISTS order_tags_pkey;
-- [19] (ACCESS EXCLUSIVE) Add PRIMARY KEY pk_czstclug on order_tag
ALTER TABLE public.order_tag
  ADD CONSTRAINT pk_czstclug PRIMARY KEY (order_tag_id);
-- [20] (ACCESS EXCLUSIVE) Drop default on tag.tag_id
ALTER TABLE public.tag
  ALTER COLUMN tag_id DROP DEFAULT;
-- [21] (ACCESS EXCLUSIVE) Add identity on tag.tag_id
ALTER TABLE public.tag
  ALTER COLUMN tag_id ADD GENERATED BY DEFAULT AS IDENTITY;

COMMIT;

-- ===========================================================================
-- PHASE 4 (POST-COMMIT ONLINE / AUTOCOMMIT): CONCURRENTLY & VALIDATE steps
-- Run outside any BEGIN ... COMMIT block (or call pgm.finalize_external()).
-- ===========================================================================
-- [post-1] (SHARE UPDATE EXCLUSIVE) Create index ix_actnpcqv on order_record
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_actnpcqv
  ON public.order_record (order_status_type_id);
-- [post-2] (SHARE UPDATE EXCLUSIVE) Create index ix_ltnfxexl on order_record
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_ltnfxexl
  ON public.order_record (account_id);
-- [post-3] (NONE) Seed new TypeTable rows for order_status_type
-- (Parameterized query executed automatically by pgm.finalize_external())
INSERT INTO public.order_status_type (order_status_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6)
ON CONFLICT (order_status_type_id) DO NOTHING;
-- [post-4] (SHARE UPDATE EXCLUSIVE) Build unique index CONCURRENTLY uq_zxwphvsx
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS uq_zxwphvsx
  ON public.order_tag (order_record_id, tag_id);
-- [post-5] (ACCESS EXCLUSIVE) Attach UNIQUE constraint uq_zxwphvsx via index
ALTER TABLE public.order_tag
  ADD CONSTRAINT uq_zxwphvsx UNIQUE USING INDEX uq_zxwphvsx;
-- [post-6] (SHARE UPDATE EXCLUSIVE) Create index ix_tedtbckb on order_tag
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_tedtbckb
  ON public.order_tag (tag_id);
```
<!-- /dorm:assimilation-case -->

> [!TIP]
> **Post-assimilation ergonomics:** Once assimilated, `Order.account_id` matches `Account.account_id`, so `pg.select(Order, Account).join(Account)` automatically emits `JOIN "account" USING ("account_id")` — and every foreign key is backed by an index verified by `JoinLintError`.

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
