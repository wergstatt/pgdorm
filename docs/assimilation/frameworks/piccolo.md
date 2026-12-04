# Assimilating Piccolo ORM

[← Assimilation hub](../index.md) · **Live test fixture:** [`frameworks/06_piccolo/`](../../../tests/integration/migrations/onboarding/frameworks/06_piccolo/schema.sql)

Piccolo ORM schemas are already halfway to `pgdorm`'s conventions — with four distinct traits worth knowing before cutover:

1. **Already-singular `snake_case` table names**: Piccolo derives singular table names (`account`, `order`, `tag`, `order_tag`) automatically, so **zero** ordinary entity tables need renaming — only `order_status` renames to `order_status_type` when promoted to a `pg.TypeTable`.
2. **Piccolo migration table (`migration`)**: Pass `--ignore-table migration` so Piccolo's migration ledger stays completely untouched.
3. **Naive `TIMESTAMP WITHOUT TIME ZONE` by default**: Piccolo's `Timestamp()` column maps to `TIMESTAMP WITHOUT TIME ZONE` (whereas `Timestamptz()` opts into timezone-aware timestamps). `audit-schema` flags `TIMESTAMP_WITHOUT_TZ` and `pgdorm scaffold` binds those columns cleanly to `pg.Timestamp` with zero column rewrites.
4. **Implicit `id SERIAL` PKs & unindexed FKs**: Every Piccolo table carries an implicit `id SERIAL PRIMARY KEY`, and `ForeignKey(...)` omits indexes unless `index=True` is set. `pgdorm` renames `id` → `<table_name>_id` (preserving `INT4 SERIAL`) and adds every missing FK index online `CONCURRENTLY`.

## 1. Before & After — Table-by-Table Schema Comparison

Run `pgdorm scaffold` while ignoring Piccolo's `migration` table:

```bash
pgdorm --dsn "$DATABASE_URL" --ignore-table migration \
  scaffold --type-table order_status --out app/models.py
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
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>order_status</code> → <code>order_status_type</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--ok">TypeTable + IntEnum</span><span class="dorm-pill dorm-pill--primary">id → order_status_type_id</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · Piccolo ORM</div>

```python
class OrderStatus(Table, tablename="order_status"):
    code = Varchar(length=32, unique=True)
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
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>account</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--ok">SERIAL → IDENTITY</span><span class="dorm-pill dorm-pill--primary">id → account_id</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · Piccolo ORM</div>

```python
class Account(Table, tablename="account"):
    email = Varchar(length=120, unique=True)
    is_active = Boolean(default=True)
    created_at = Timestamp()
```

</div>
<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">After · pgdorm (scaffolded)</div>

```python
class Account(pg.Table):
    account_id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
    email: pg.Col[str] = pg.col(max_len=120, unique=True)
    is_active: pg.Col[bool] = pg.col(default=True)
    created_at: pg.Col[pg.Timestamp] = pg.col(default=pg.now())
```

</div>
</div>

<div class="dorm-compare__row" markdown="1">
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>order</code> → <code>order_record</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--ok">SERIAL → IDENTITY</span><span class="dorm-pill dorm-pill--primary">id → order_record_id</span><span class="dorm-pill dorm-pill--primary">status_id → order_status_type_id</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · Piccolo ORM</div>

```python
class Order(Table, tablename="order"):
    account_id = ForeignKey(references=Account)
    status_id = ForeignKey(references=OrderStatus)
    total_eur = Numeric(digits=(10, 2), default=0)
    placed_at = Timestamp()
```

</div>
<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">After · pgdorm (scaffolded)</div>

```python
class OrderRecord(pg.Table):
    order_record_id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
    account_id: pg.Col[pg.Int4] = pg.fk(Account, on_delete=pg.enums.OnDelete.CASCADE)
    order_status_type_id: pg.Col[OrderStatusType] = pg.fk(OrderStatusType, on_delete=pg.enums.OnDelete.NO_ACTION)
    total_eur: pg.Col[Decimal] = pg.col(precision=10, scale=2, default=Decimal('0.00'))
    placed_at: pg.Col[pg.Timestamp] = pg.col(default=pg.now())
```

</div>
</div>

<div class="dorm-compare__row" markdown="1">
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>tag</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--ok">SERIAL → IDENTITY</span><span class="dorm-pill dorm-pill--primary">id → tag_id</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · Piccolo ORM</div>

```python
class Tag(Table, tablename="tag"):
    name = Varchar(length=64, unique=True)
```

</div>
<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">After · pgdorm (scaffolded)</div>

```python
class Tag(pg.Table):
    tag_id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
    name: pg.Col[str] = pg.col(max_len=64, unique=True)
```

</div>
</div>

<div class="dorm-compare__row" markdown="1">
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>order_tag</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--ok">SERIAL → IDENTITY</span><span class="dorm-pill dorm-pill--primary">id → order_tag_id</span><span class="dorm-pill dorm-pill--primary">order_id → order_record_id</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · Piccolo ORM</div>

```python
class OrderTag(Table, tablename="order_tag"):
    order_id = ForeignKey(references=Order)
    tag_id = ForeignKey(references=Tag)
```

</div>
<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">After · pgdorm (scaffolded)</div>

```python
class OrderTag(pg.Table):
    order_tag_id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
    order_record_id: pg.Col[pg.Int4] = pg.fk(OrderRecord, on_delete=pg.enums.OnDelete.CASCADE)
    tag_id: pg.Col[pg.Int4] = pg.fk(Tag, on_delete=pg.enums.OnDelete.CASCADE)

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


class OrderStatusType(pg.TypeTable):
    PENDING = 1
    PAID = 2
    CANCELLED = 3


class Account(pg.Table):
    account_id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
    email: pg.Col[str] = pg.col(max_len=120, unique=True)
    is_active: pg.Col[bool] = pg.col(default=True)
    created_at: pg.Col[pg.Timestamp] = pg.col(default=pg.now())


class OrderRecord(pg.Table):
    order_record_id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
    account_id: pg.Col[pg.Int4] = pg.fk(Account, on_delete=pg.enums.OnDelete.CASCADE)
    order_status_type_id: pg.Col[OrderStatusType] = pg.fk(OrderStatusType, on_delete=pg.enums.OnDelete.NO_ACTION)
    total_eur: pg.Col[Decimal] = pg.col(precision=10, scale=2, default=Decimal('0.00'))
    placed_at: pg.Col[pg.Timestamp] = pg.col(default=pg.now())


class Tag(pg.Table):
    tag_id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
    name: pg.Col[str] = pg.col(max_len=64, unique=True)


class OrderTag(pg.Table):
    order_tag_id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
    order_record_id: pg.Col[pg.Int4] = pg.fk(OrderRecord, on_delete=pg.enums.OnDelete.CASCADE)
    tag_id: pg.Col[pg.Int4] = pg.fk(Tag, on_delete=pg.enums.OnDelete.CASCADE)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.Unique(cls.order_record_id, cls.tag_id),
        )


ADOPTION_MAP = pgm.AdoptionMap(
    tables={
        'account': pgm.TableMapping(target='account', columns={'id': 'account_id'}, pk_strategy=pgm.enums.PkStrategy.RENAME, migrate_serial_to_identity=True),
        'order': pgm.TableMapping(target='order_record', columns={'id': 'order_record_id', 'status_id': 'order_status_type_id'}, pk_strategy=pgm.enums.PkStrategy.RENAME, migrate_serial_to_identity=True),
        'order_status': pgm.TableMapping(target='order_status_type', columns={'id': 'order_status_type_id'}, as_type_table=True, pk_strategy=pgm.enums.PkStrategy.RENAME),
        'order_tag': pgm.TableMapping(target='order_tag', columns={'id': 'order_tag_id', 'order_id': 'order_record_id'}, pk_strategy=pgm.enums.PkStrategy.RENAME, migrate_serial_to_identity=True),
        'tag': pgm.TableMapping(target='tag', columns={'id': 'tag_id'}, pk_strategy=pgm.enums.PkStrategy.RENAME, migrate_serial_to_identity=True),
    },
    ignore_tables=frozenset({'migration'}),
)


APP = pgm.MigrationApp(tables=(OrderStatusType, Account, OrderRecord, Tag, OrderTag), ignore_tables=frozenset({'migration'}))
```

</details>

<details class="contender" data-label="Complete Original Models (Piccolo ORM)" markdown="1">
<summary>Complete Original Models (Piccolo ORM)</summary>

```python title="tests/integration/migrations/onboarding/frameworks/06_piccolo/source.py.txt"
from piccolo.columns import Boolean, ForeignKey, Numeric, Timestamp, Varchar
from piccolo.table import Table


class OrderStatus(Table, tablename="order_status"):
    code = Varchar(length=32, unique=True)


class Account(Table, tablename="account"):
    email = Varchar(length=120, unique=True)
    is_active = Boolean(default=True)
    created_at = Timestamp()


class Tag(Table, tablename="tag"):
    name = Varchar(length=64, unique=True)


class Order(Table, tablename="order"):
    account_id = ForeignKey(references=Account)
    status_id = ForeignKey(references=OrderStatus)
    total_eur = Numeric(digits=(10, 2), default=0)
    placed_at = Timestamp()


class OrderTag(Table, tablename="order_tag"):
    order_id = ForeignKey(references=Order)
    tag_id = ForeignKey(references=Tag)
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

CREATE TABLE order_status (
    id SERIAL NOT NULL PRIMARY KEY,
    code VARCHAR(32) NOT NULL UNIQUE
);

CREATE TABLE account (
    id SERIAL NOT NULL PRIMARY KEY,
    email VARCHAR(120) NOT NULL UNIQUE,
    is_active BOOLEAN NOT NULL DEFAULT true,
    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT now()
);

CREATE TABLE tag (
    id SERIAL NOT NULL PRIMARY KEY,
    name VARCHAR(64) NOT NULL UNIQUE
);

CREATE TABLE "order" (
    id SERIAL NOT NULL PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES account(id) ON DELETE CASCADE,
    status_id INTEGER NOT NULL REFERENCES order_status(id),
    total_eur NUMERIC(10, 2) NOT NULL DEFAULT 0.00,
    placed_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT now()
);

CREATE TABLE order_tag (
    id SERIAL NOT NULL PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES "order"(id) ON DELETE CASCADE,
    tag_id INTEGER NOT NULL REFERENCES tag(id) ON DELETE CASCADE,
    UNIQUE (order_id, tag_id)
);
```

</details>

<details class="contender" data-label="Live Seed Data (seed.sql)" markdown="1">
<summary>Live Seed Data (seed.sql)</summary>

```sql title="tests/integration/migrations/onboarding/frameworks/06_piccolo/seed.sql"
INSERT INTO migration (name) VALUES ('2026-11-28T12:00:00:000000');
INSERT INTO order_status (id, code) VALUES (1, 'pending'), (2, 'paid'), (3, 'cancelled');
INSERT INTO account (email) VALUES ('fiona@example.com');
INSERT INTO tag (name) VALUES ('piccolo');
INSERT INTO "order" (account_id, status_id, total_eur) VALUES (1, 1, 64.00);
INSERT INTO order_tag (order_id, tag_id) VALUES (1, 1);
```

</details>
<!-- /dorm:assimilation-case -->

## 2. Live catalog audit

Notice zero `TABLE_NAME_PLURAL` findings — only PK renames, `SERIAL` metadata, naive `TIMESTAMP_WITHOUT_TZ` info notices, and unindexed FKs.

<!-- dorm:assimilation-case frameworks/06_piccolo audit -->
<div class="dorm-audit">
<div class="dorm-audit__head">
<div><span class="dorm-pill dorm-pill--ok">migratable · exit 0</span></div>
<div class="dorm-audit__summary"><span class="dorm-pill dorm-pill--primary">8 migration</span><span class="dorm-pill dorm-pill--muted">10 info</span></div>
</div>
<ul class="dorm-audit__list">
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">UNINDEXED_FK</span></div><span class="dorm-audit__target">order · order_account_id_fkey</span></div><div class="dorm-audit__detail">FK &#x27;order_account_id_fkey&#x27; on order(account_id) has no covering B-tree index.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">UNINDEXED_FK</span></div><span class="dorm-audit__target">order · order_status_id_fkey</span></div><div class="dorm-audit__detail">FK &#x27;order_status_id_fkey&#x27; on order(status_id) has no covering B-tree index.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">UNINDEXED_FK</span></div><span class="dorm-audit__target">order_tag · order_tag_tag_id_fkey</span></div><div class="dorm-audit__detail">FK &#x27;order_tag_tag_id_fkey&#x27; on order_tag(tag_id) has no covering B-tree index.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_NAME_MISMATCH</span></div><span class="dorm-audit__target">account · id</span></div><div class="dorm-audit__detail">Table &#x27;account&#x27; PK is &#x27;id&#x27; instead of &#x27;account_id&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_NAME_MISMATCH</span></div><span class="dorm-audit__target">order · id</span></div><div class="dorm-audit__detail">Table &#x27;order&#x27; PK is &#x27;id&#x27; instead of &#x27;order_id&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_NAME_MISMATCH</span></div><span class="dorm-audit__target">order_status · id</span></div><div class="dorm-audit__detail">Table &#x27;order_status&#x27; PK is &#x27;id&#x27; instead of &#x27;order_status_id&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_NAME_MISMATCH</span></div><span class="dorm-audit__target">order_tag · id</span></div><div class="dorm-audit__detail">Table &#x27;order_tag&#x27; PK is &#x27;id&#x27; instead of &#x27;order_tag_id&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_NAME_MISMATCH</span></div><span class="dorm-audit__target">tag · id</span></div><div class="dorm-audit__detail">Table &#x27;tag&#x27; PK is &#x27;id&#x27; instead of &#x27;tag_id&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">SERIAL_COLUMN</span></div><span class="dorm-audit__target">account · id</span></div><div class="dorm-audit__detail">Column account.id uses owned SERIAL sequence default (nextval(&#x27;account_id_seq&#x27;::regclass)).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">SERIAL_COLUMN</span></div><span class="dorm-audit__target">order · id</span></div><div class="dorm-audit__detail">Column order.id uses owned SERIAL sequence default (nextval(&#x27;order_id_seq&#x27;::regclass)).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">SERIAL_COLUMN</span></div><span class="dorm-audit__target">order_status · id</span></div><div class="dorm-audit__detail">Column order_status.id uses owned SERIAL sequence default (nextval(&#x27;order_status_id_seq&#x27;::regclass)).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">SERIAL_COLUMN</span></div><span class="dorm-audit__target">order_tag · id</span></div><div class="dorm-audit__detail">Column order_tag.id uses owned SERIAL sequence default (nextval(&#x27;order_tag_id_seq&#x27;::regclass)).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">SERIAL_COLUMN</span></div><span class="dorm-audit__target">tag · id</span></div><div class="dorm-audit__detail">Column tag.id uses owned SERIAL sequence default (nextval(&#x27;tag_id_seq&#x27;::regclass)).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">TYPE_TABLE_CANDIDATE</span></div><span class="dorm-audit__target">account</span></div><div class="dorm-audit__detail">Table &#x27;account&#x27; looks like a lookup table (Single integer PK + unique character varying(120) <code>email</code>, referenced by order.)</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">TYPE_TABLE_CANDIDATE</span></div><span class="dorm-audit__target">order_status</span></div><div class="dorm-audit__detail">Table &#x27;order_status&#x27; looks like a lookup table (Single integer PK + unique character varying(32) <code>code</code>, referenced by order.)</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">TYPE_TABLE_CANDIDATE</span></div><span class="dorm-audit__target">tag</span></div><div class="dorm-audit__detail">Table &#x27;tag&#x27; looks like a lookup table (Single integer PK + unique character varying(64) <code>name</code>, referenced by order_tag.)</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">TIMESTAMP_WITHOUT_TZ</span></div><span class="dorm-audit__target">account · created_at</span></div><div class="dorm-audit__detail">Column account.created_at uses TIMESTAMP WITHOUT TIME ZONE.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">TIMESTAMP_WITHOUT_TZ</span></div><span class="dorm-audit__target">order · placed_at</span></div><div class="dorm-audit__detail">Column order.placed_at uses TIMESTAMP WITHOUT TIME ZONE.</div></li>
</ul>
</div>

<details class="wire" markdown="1">
<summary>Inspect raw machine-readable audit JSON (tests/integration/migrations/onboarding/frameworks/06_piccolo/__captured__/audit.json)</summary>

```json
{
  "counts": {
    "blocker": 0,
    "info": 10,
    "migration_required": 8,
    "unmanaged": 0
  },
  "findings": [
    {
      "auto_fixable": true,
      "category": "indexes",
      "code": "UNINDEXED_FK",
      "doc_anchor": "constraints-and-indexes",
      "message": "FK 'order_account_id_fkey' on order(account_id) has no covering B-tree index.",
      "object_kind": "foreign_key",
      "object_name": "order_account_id_fkey",
      "severity": "migration_required",
      "suggestion": "Assimilation plans online `CREATE INDEX CONCURRENTLY` for uncovered FKs.",
      "table": "order"
    },
    {
      "auto_fixable": true,
      "category": "indexes",
      "code": "UNINDEXED_FK",
      "doc_anchor": "constraints-and-indexes",
      "message": "FK 'order_status_id_fkey' on order(status_id) has no covering B-tree index.",
      "object_kind": "foreign_key",
      "object_name": "order_status_id_fkey",
      "severity": "migration_required",
      "suggestion": "Assimilation plans online `CREATE INDEX CONCURRENTLY` for uncovered FKs.",
      "table": "order"
    },
    {
      "auto_fixable": true,
      "category": "indexes",
      "code": "UNINDEXED_FK",
      "doc_anchor": "constraints-and-indexes",
      "message": "FK 'order_tag_tag_id_fkey' on order_tag(tag_id) has no covering B-tree index.",
      "object_kind": "foreign_key",
      "object_name": "order_tag_tag_id_fkey",
      "severity": "migration_required",
      "suggestion": "Assimilation plans online `CREATE INDEX CONCURRENTLY` for uncovered FKs.",
      "table": "order_tag"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "PK_NAME_MISMATCH",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Table 'account' PK is 'id' instead of 'account_id'.",
      "object_kind": "primary_key",
      "object_name": "id",
      "severity": "migration_required",
      "suggestion": "Rename single int/UUID PK to `<table_name>_id`, or add surrogate PK.",
      "table": "account"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "PK_NAME_MISMATCH",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Table 'order' PK is 'id' instead of 'order_id'.",
      "object_kind": "primary_key",
      "object_name": "id",
      "severity": "migration_required",
      "suggestion": "Rename single int/UUID PK to `<table_name>_id`, or add surrogate PK.",
      "table": "order"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "PK_NAME_MISMATCH",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Table 'order_status' PK is 'id' instead of 'order_status_id'.",
      "object_kind": "primary_key",
      "object_name": "id",
      "severity": "migration_required",
      "suggestion": "Rename single int/UUID PK to `<table_name>_id`, or add surrogate PK.",
      "table": "order_status"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "PK_NAME_MISMATCH",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Table 'order_tag' PK is 'id' instead of 'order_tag_id'.",
      "object_kind": "primary_key",
      "object_name": "id",
      "severity": "migration_required",
      "suggestion": "Rename single int/UUID PK to `<table_name>_id`, or add surrogate PK.",
      "table": "order_tag"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "PK_NAME_MISMATCH",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Table 'tag' PK is 'id' instead of 'tag_id'.",
      "object_kind": "primary_key",
      "object_name": "id",
      "severity": "migration_required",
      "suggestion": "Rename single int/UUID PK to `<table_name>_id`, or add surrogate PK.",
      "table": "tag"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "SERIAL_COLUMN",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Column account.id uses owned SERIAL sequence default (nextval('account_id_seq'::regclass)).",
      "object_kind": "column",
      "object_name": "id",
      "severity": "info",
      "suggestion": "Assimilate upgrades SERIAL PKs to IDENTITY; bind uses `server_managed=True`.",
      "table": "account"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "SERIAL_COLUMN",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Column order.id uses owned SERIAL sequence default (nextval('order_id_seq'::regclass)).",
      "object_kind": "column",
      "object_name": "id",
      "severity": "info",
      "suggestion": "Assimilate upgrades SERIAL PKs to IDENTITY; bind uses `server_managed=True`.",
      "table": "order"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "SERIAL_COLUMN",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Column order_status.id uses owned SERIAL sequence default (nextval('order_status_id_seq'::regclass)).",
      "object_kind": "column",
      "object_name": "id",
      "severity": "info",
      "suggestion": "Assimilate upgrades SERIAL PKs to IDENTITY; bind uses `server_managed=True`.",
      "table": "order_status"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "SERIAL_COLUMN",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Column order_tag.id uses owned SERIAL sequence default (nextval('order_tag_id_seq'::regclass)).",
      "object_kind": "column",
      "object_name": "id",
      "severity": "info",
      "suggestion": "Assimilate upgrades SERIAL PKs to IDENTITY; bind uses `server_managed=True`.",
      "table": "order_tag"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "SERIAL_COLUMN",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Column tag.id uses owned SERIAL sequence default (nextval('tag_id_seq'::regclass)).",
      "object_kind": "column",
      "object_name": "id",
      "severity": "info",
      "suggestion": "Assimilate upgrades SERIAL PKs to IDENTITY; bind uses `server_managed=True`.",
      "table": "tag"
    },
    {
      "auto_fixable": true,
      "category": "type_table",
      "code": "TYPE_TABLE_CANDIDATE",
      "doc_anchor": "type-table-namespace",
      "message": "Table 'account' looks like a lookup table (Single integer PK + unique character varying(120) `email`, referenced by order.)",
      "object_kind": "table",
      "object_name": "account",
      "severity": "info",
      "suggestion": "Review candidate; pass `--type-table <table>` or `as_type_table=True` to promote.",
      "table": "account"
    },
    {
      "auto_fixable": true,
      "category": "type_table",
      "code": "TYPE_TABLE_CANDIDATE",
      "doc_anchor": "type-table-namespace",
      "message": "Table 'order_status' looks like a lookup table (Single integer PK + unique character varying(32) `code`, referenced by order.)",
      "object_kind": "table",
      "object_name": "order_status",
      "severity": "info",
      "suggestion": "Review candidate; pass `--type-table <table>` or `as_type_table=True` to promote.",
      "table": "order_status"
    },
    {
      "auto_fixable": true,
      "category": "type_table",
      "code": "TYPE_TABLE_CANDIDATE",
      "doc_anchor": "type-table-namespace",
      "message": "Table 'tag' looks like a lookup table (Single integer PK + unique character varying(64) `name`, referenced by order_tag.)",
      "object_kind": "table",
      "object_name": "tag",
      "severity": "info",
      "suggestion": "Review candidate; pass `--type-table <table>` or `as_type_table=True` to promote.",
      "table": "tag"
    },
    {
      "auto_fixable": false,
      "category": "types",
      "code": "TIMESTAMP_WITHOUT_TZ",
      "doc_anchor": "column-types",
      "message": "Column account.created_at uses TIMESTAMP WITHOUT TIME ZONE.",
      "object_kind": "column",
      "object_name": "created_at",
      "severity": "info",
      "suggestion": "Scaffold emits `pg.Col[pg.Timestamp]` automatically.",
      "table": "account"
    },
    {
      "auto_fixable": false,
      "category": "types",
      "code": "TIMESTAMP_WITHOUT_TZ",
      "doc_anchor": "column-types",
      "message": "Column order.placed_at uses TIMESTAMP WITHOUT TIME ZONE.",
      "object_kind": "column",
      "object_name": "placed_at",
      "severity": "info",
      "suggestion": "Scaffold emits `pg.Col[pg.Timestamp]` automatically.",
      "table": "order"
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
      "code_column": "email",
      "code_pg_type": "character varying(120)",
      "confidence": "medium",
      "pk_column": "id",
      "pk_pg_type": "integer",
      "reason": "Single integer PK + unique character varying(120) `email`, referenced by order.",
      "referencing_tables": [
        "order"
      ],
      "table": "account"
    },
    {
      "code_column": "code",
      "code_pg_type": "character varying(32)",
      "confidence": "high",
      "pk_column": "id",
      "pk_pg_type": "integer",
      "reason": "Single integer PK + unique character varying(32) `code`, referenced by order.",
      "referencing_tables": [
        "order"
      ],
      "table": "order_status"
    },
    {
      "code_column": "name",
      "code_pg_type": "character varying(64)",
      "confidence": "high",
      "pk_column": "id",
      "pk_pg_type": "integer",
      "reason": "Single integer PK + unique character varying(64) `name`, referenced by order_tag.",
      "referencing_tables": [
        "order_tag"
      ],
      "table": "tag"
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

Because `account`, `order`, `tag`, and `order_tag` already use singular names, Phase 2 is remarkably compact (only 7 metadata-only statements) and Phase 4 builds the three missing FK indexes `CONCURRENTLY`.

<!-- dorm:assimilation-case frameworks/06_piccolo plan -->
```sql title="Generated by pgdorm adopt-plan --format sql · tests/integration/migrations/onboarding/frameworks/06_piccolo/__captured__/plan.sql"
-- pgdorm Assimilation Plan: <UTC_VER>_06_piccolo (06_piccolo)
-- Checksum: <CHECKSUM>
-- Ignored tables: migration
-- Preserved unmanaged objects: 0

-- ===========================================================================
-- PHASE 2 (TRANSACTIONAL DDL): Atomic pgdorm compiled schema assimilation
-- ===========================================================================
BEGIN;

-- (Optional PRE-DDL hook: DROP blocking views/matviews here)

-- [1] (ACCESS EXCLUSIVE) Rename table order -> order_record
ALTER TABLE public."order"
  RENAME TO order_record;
-- [2] (ACCESS EXCLUSIVE) Rename table order_status -> order_status_type
ALTER TABLE public.order_status
  RENAME TO order_status_type;
-- [3] (ACCESS EXCLUSIVE) Rename column account.id -> account_id
ALTER TABLE public.account
  RENAME COLUMN id TO account_id;
-- [4] (ACCESS EXCLUSIVE) Rename column order_record.id -> order_record_id
ALTER TABLE public.order_record
  RENAME COLUMN id TO order_record_id;
-- [5] (ACCESS EXCLUSIVE) Rename column order_record.status_id -> order_status_type_id
ALTER TABLE public.order_record
  RENAME COLUMN status_id TO order_status_type_id;
-- [6] (ACCESS EXCLUSIVE) Rename column order_status_type.id -> order_status_type_id
ALTER TABLE public.order_status_type
  RENAME COLUMN id TO order_status_type_id;
-- [7] (ACCESS EXCLUSIVE) Rename column order_tag.id -> order_tag_id
ALTER TABLE public.order_tag
  RENAME COLUMN id TO order_tag_id;
-- [8] (ACCESS EXCLUSIVE) Rename column order_tag.order_id -> order_record_id
ALTER TABLE public.order_tag
  RENAME COLUMN order_id TO order_record_id;
-- [9] (ACCESS EXCLUSIVE) Rename column tag.id -> tag_id
ALTER TABLE public.tag
  RENAME COLUMN id TO tag_id;
-- [10] (ACCESS EXCLUSIVE) Drop default on account.account_id
ALTER TABLE public.account
  ALTER COLUMN account_id DROP DEFAULT;
-- [11] (ACCESS EXCLUSIVE) Add identity on account.account_id
ALTER TABLE public.account
  ALTER COLUMN account_id ADD GENERATED BY DEFAULT AS IDENTITY;
-- [12] (ACCESS EXCLUSIVE) Drop default on order_record.order_record_id
ALTER TABLE public.order_record
  ALTER COLUMN order_record_id DROP DEFAULT;
-- [13] (ACCESS EXCLUSIVE) Add identity on order_record.order_record_id
ALTER TABLE public.order_record
  ALTER COLUMN order_record_id ADD GENERATED BY DEFAULT AS IDENTITY;
-- [14] (ACCESS EXCLUSIVE) Drop default on order_status_type.order_status_type_id
ALTER TABLE public.order_status_type
  ALTER COLUMN order_status_type_id DROP DEFAULT;
-- [15] (ACCESS EXCLUSIVE) Alter column type order_status_type.code -> text
ALTER TABLE public.order_status_type
  ALTER COLUMN code TYPE TEXT;
-- [16] (ACCESS EXCLUSIVE) Drop default on order_tag.order_tag_id
ALTER TABLE public.order_tag
  ALTER COLUMN order_tag_id DROP DEFAULT;
-- [17] (ACCESS EXCLUSIVE) Add identity on order_tag.order_tag_id
ALTER TABLE public.order_tag
  ALTER COLUMN order_tag_id ADD GENERATED BY DEFAULT AS IDENTITY;
-- [18] (ACCESS EXCLUSIVE) Drop default on tag.tag_id
ALTER TABLE public.tag
  ALTER COLUMN tag_id DROP DEFAULT;
-- [19] (ACCESS EXCLUSIVE) Add identity on tag.tag_id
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
-- [post-4] (SHARE UPDATE EXCLUSIVE) Create index ix_tedtbckb on order_tag
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_tedtbckb
  ON public.order_tag (tag_id);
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
