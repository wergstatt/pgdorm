# Pattern 6 — Renaming Concatenated Table Names

[← Assimilation hub](../index.md) · **Live test fixture:** [`cases/07_concatenated_table_names/`](../../../tests/integration/migrations/onboarding/cases/07_concatenated_table_names/schema.sql)

Some frameworks derive a table name by lowercasing the model class and dropping the word boundaries. Peewee is the best-known case: `class OrderTag` becomes the table `ordertag`, and `ShippingAddress` becomes `shippingaddress`. `pgdorm` derives the table name from the class name instead (`OrderTag` ↔ `order_tag`), so a scaffold taken as-is gives you classes called `Ordertag` and `Shippingaddress`.

`pgdorm` cannot guess where the words were: `ordertag` could just as well be `orderta_g`. The scaffold therefore keeps the name it finds, and **you name the target once, in the `AdoptionMap`**. Everything else follows from that one edit.

## What this pattern demonstrates

- **One edit per table**: set `TableMapping(target="order_tag", ...)` for each concatenated source table. For a renamed lookup table, rename its primary-key column along with it (`columns={"id": "order_status_type_id"}`), because a table's own key is always `<table_name>_id`.
- **Scaffold again with your map**: `pgm.scaffold_from_db(pool, adoption=my_map, ...)` emits the matching classes (`OrderTag`, `ShippingAddress`, `OrderStatusType`) and keeps your targets in its `ADOPTION_MAP`.
- **Renames are plain `ALTER TABLE ... RENAME TO`**: they run in the transactional phase with the rest of the assimilation, rewrite no data, and keep every foreign key, index, and sequence attached. Existing index names such as `ordertag_order_id` are left as they are.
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
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>orderstatus</code> → <code>order_status_type</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--ok">TypeTable + IntEnum</span><span class="dorm-pill dorm-pill--primary">id → order_status_type_id</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · Pure SQL DDL</div>

```sql
CREATE TABLE orderstatus (
    id SERIAL NOT NULL PRIMARY KEY,
    code VARCHAR(32) NOT NULL UNIQUE
);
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
<div class="dorm-compare__pane-label" aria-hidden="true">Before · Pure SQL DDL</div>

```sql
CREATE TABLE account (
    id SERIAL NOT NULL PRIMARY KEY,
    email VARCHAR(120) NOT NULL UNIQUE
);
```

</div>
<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">After · pgdorm (scaffolded)</div>

```python
class Account(pg.Table):
    account_id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
    email: pg.Col[str] = pg.col(max_len=120, unique=True)
```

</div>
</div>

<div class="dorm-compare__row" markdown="1">
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>order</code> → <code>order_record</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--ok">SERIAL → IDENTITY</span><span class="dorm-pill dorm-pill--primary">id → order_record_id</span><span class="dorm-pill dorm-pill--primary">status_id → order_status_type_id</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · Pure SQL DDL</div>

```sql
CREATE TABLE "order" (
    id SERIAL NOT NULL PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES account(id) ON DELETE CASCADE,
    status_id INTEGER NOT NULL REFERENCES orderstatus(id)
);

CREATE INDEX order_account_id ON "order" (account_id);

CREATE INDEX order_status_id ON "order" (status_id);
```

</div>
<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">After · pgdorm (scaffolded)</div>

```python
class OrderRecord(pg.Table):
    order_record_id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
    account_id: pg.Col[pg.Int4] = pg.fk(Account, on_delete=pg.enums.OnDelete.CASCADE)
    order_status_type_id: pg.Col[OrderStatusType] = pg.fk(OrderStatusType, on_delete=pg.enums.OnDelete.NO_ACTION)
```

</div>
</div>

<div class="dorm-compare__row" markdown="1">
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>shippingaddress</code> → <code>shipping_address</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--ok">SERIAL → IDENTITY</span><span class="dorm-pill dorm-pill--primary">id → shipping_address_id</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · Pure SQL DDL</div>

```sql
CREATE TABLE shippingaddress (
    id SERIAL NOT NULL PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES account(id) ON DELETE CASCADE,
    city VARCHAR(80) NOT NULL
);

CREATE INDEX shippingaddress_account_id ON shippingaddress (account_id);
```

</div>
<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">After · pgdorm (scaffolded)</div>

```python
class ShippingAddress(pg.Table):
    shipping_address_id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
    account_id: pg.Col[pg.Int4] = pg.fk(Account, on_delete=pg.enums.OnDelete.CASCADE)
    city: pg.Col[str] = pg.col(max_len=80)
```

</div>
</div>

<div class="dorm-compare__row" markdown="1">
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>tag</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--ok">SERIAL → IDENTITY</span><span class="dorm-pill dorm-pill--primary">id → tag_id</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · Pure SQL DDL</div>

```sql
CREATE TABLE tag (
    id SERIAL NOT NULL PRIMARY KEY,
    name VARCHAR(64) NOT NULL UNIQUE
);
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
<div class="dorm-compare__bar"><span class="dorm-compare__title"><code>ordertag</code> → <code>order_tag</code></span><div class="dorm-compare__pills"><span class="dorm-pill dorm-pill--primary">+ order_tag_id IDENTITY</span><span class="dorm-pill dorm-pill--primary">order_id → order_record_id</span></div></div>
<div class="dorm-compare__pane dorm-compare__pane--before" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">Before · Pure SQL DDL</div>

```sql
CREATE TABLE ordertag (
    order_id INTEGER NOT NULL REFERENCES "order"(id) ON DELETE CASCADE,
    tag_id INTEGER NOT NULL REFERENCES tag(id) ON DELETE CASCADE,
    PRIMARY KEY (order_id, tag_id)
);

CREATE INDEX ordertag_order_id ON ordertag (order_id);

CREATE INDEX ordertag_tag_id ON ordertag (tag_id);
```

</div>
<div class="dorm-compare__pane dorm-compare__pane--after" markdown="1">
<div class="dorm-compare__pane-label" aria-hidden="true">After · pgdorm (scaffolded)</div>

```python
class OrderTag(pg.Table):
    order_tag_id: pg.Col[int] = pg.pk(default=pg.identity())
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

</div>

<details class="contender" data-label="Complete app/models.py (with ADOPTION_MAP & APP)" markdown="1">
<summary>Complete app/models.py (with ADOPTION_MAP & APP)</summary>

```python title="Generated by pgdorm scaffold · tests/integration/migrations/onboarding/cases/07_concatenated_table_names/__captured__/scaffold.py.txt"
import pgdorm as pg
import pgdorm.migrate as pgm


class OrderStatusType(pg.TypeTable):
    PENDING = 1
    PAID = 2
    CANCELLED = 3


class Account(pg.Table):
    account_id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
    email: pg.Col[str] = pg.col(max_len=120, unique=True)


class OrderRecord(pg.Table):
    order_record_id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
    account_id: pg.Col[pg.Int4] = pg.fk(Account, on_delete=pg.enums.OnDelete.CASCADE)
    order_status_type_id: pg.Col[OrderStatusType] = pg.fk(OrderStatusType, on_delete=pg.enums.OnDelete.NO_ACTION)


class ShippingAddress(pg.Table):
    shipping_address_id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
    account_id: pg.Col[pg.Int4] = pg.fk(Account, on_delete=pg.enums.OnDelete.CASCADE)
    city: pg.Col[str] = pg.col(max_len=80)


class Tag(pg.Table):
    tag_id: pg.Col[pg.Int4] = pg.pk(default=pg.identity())
    name: pg.Col[str] = pg.col(max_len=64, unique=True)


class OrderTag(pg.Table):
    order_tag_id: pg.Col[int] = pg.pk(default=pg.identity())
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
        'orderstatus': pgm.TableMapping(target='order_status_type', columns={'id': 'order_status_type_id'}, as_type_table=True, pk_strategy=pgm.enums.PkStrategy.RENAME),
        'ordertag': pgm.TableMapping(target='order_tag', columns={'order_id': 'order_record_id'}, pk_strategy=pgm.enums.PkStrategy.ADD_SURROGATE),
        'shippingaddress': pgm.TableMapping(target='shipping_address', columns={'id': 'shipping_address_id'}, pk_strategy=pgm.enums.PkStrategy.RENAME, migrate_serial_to_identity=True),
        'tag': pgm.TableMapping(target='tag', columns={'id': 'tag_id'}, pk_strategy=pgm.enums.PkStrategy.RENAME, migrate_serial_to_identity=True),
    },
)


APP = pgm.MigrationApp(tables=(OrderStatusType, Account, OrderRecord, ShippingAddress, Tag, OrderTag))
```

</details>

<details class="contender" data-label="PostgreSQL DDL (schema.sql)" markdown="1">
<summary>PostgreSQL DDL (schema.sql)</summary>

```sql title="tests/integration/migrations/onboarding/cases/07_concatenated_table_names/schema.sql"
CREATE TABLE orderstatus (
    id SERIAL NOT NULL PRIMARY KEY,
    code VARCHAR(32) NOT NULL UNIQUE
);

CREATE TABLE account (
    id SERIAL NOT NULL PRIMARY KEY,
    email VARCHAR(120) NOT NULL UNIQUE
);

CREATE TABLE shippingaddress (
    id SERIAL NOT NULL PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES account(id) ON DELETE CASCADE,
    city VARCHAR(80) NOT NULL
);
CREATE INDEX shippingaddress_account_id ON shippingaddress (account_id);

CREATE TABLE tag (
    id SERIAL NOT NULL PRIMARY KEY,
    name VARCHAR(64) NOT NULL UNIQUE
);

CREATE TABLE "order" (
    id SERIAL NOT NULL PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES account(id) ON DELETE CASCADE,
    status_id INTEGER NOT NULL REFERENCES orderstatus(id)
);
CREATE INDEX order_account_id ON "order" (account_id);
CREATE INDEX order_status_id ON "order" (status_id);

CREATE TABLE ordertag (
    order_id INTEGER NOT NULL REFERENCES "order"(id) ON DELETE CASCADE,
    tag_id INTEGER NOT NULL REFERENCES tag(id) ON DELETE CASCADE,
    PRIMARY KEY (order_id, tag_id)
);
CREATE INDEX ordertag_order_id ON ordertag (order_id);
CREATE INDEX ordertag_tag_id ON ordertag (tag_id);
```

</details>

<details class="contender" data-label="Live Seed Data (seed.sql)" markdown="1">
<summary>Live Seed Data (seed.sql)</summary>

```sql title="tests/integration/migrations/onboarding/cases/07_concatenated_table_names/seed.sql"
INSERT INTO orderstatus (id, code) VALUES (1, 'pending'), (2, 'paid'), (3, 'cancelled');
INSERT INTO account (email) VALUES ('gus@example.com');
INSERT INTO shippingaddress (account_id, city) VALUES (1, 'Leipzig');
INSERT INTO tag (name) VALUES ('sync');
INSERT INTO "order" (account_id, status_id) VALUES (1, 2);
INSERT INTO ordertag (order_id, tag_id) VALUES (1, 1);
```

</details>
<!-- /dorm:assimilation-case -->

## Live Audit Report

<!-- dorm:assimilation-case cases/07_concatenated_table_names audit -->
<div class="dorm-audit">
<div class="dorm-audit__head">
<div><span class="dorm-pill dorm-pill--ok">migratable · exit 0</span></div>
<div class="dorm-audit__summary"><span class="dorm-pill dorm-pill--primary">6 migration</span><span class="dorm-pill dorm-pill--muted">8 info</span></div>
</div>
<ul class="dorm-audit__list">
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_NAME_MISMATCH</span></div><span class="dorm-audit__target">account · id</span></div><div class="dorm-audit__detail">Table &#x27;account&#x27; PK is &#x27;id&#x27; instead of &#x27;account_id&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_NAME_MISMATCH</span></div><span class="dorm-audit__target">order · id</span></div><div class="dorm-audit__detail">Table &#x27;order&#x27; PK is &#x27;id&#x27; instead of &#x27;order_id&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_NAME_MISMATCH</span></div><span class="dorm-audit__target">orderstatus · id</span></div><div class="dorm-audit__detail">Table &#x27;orderstatus&#x27; PK is &#x27;id&#x27; instead of &#x27;orderstatus_id&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_COMPOSITE</span></div><span class="dorm-audit__target">ordertag · order_id,tag_id</span></div><div class="dorm-audit__detail">Table &#x27;ordertag&#x27; uses composite PK (order_id, tag_id).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_NAME_MISMATCH</span></div><span class="dorm-audit__target">shippingaddress · id</span></div><div class="dorm-audit__detail">Table &#x27;shippingaddress&#x27; PK is &#x27;id&#x27; instead of &#x27;shippingaddress_id&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_NAME_MISMATCH</span></div><span class="dorm-audit__target">tag · id</span></div><div class="dorm-audit__detail">Table &#x27;tag&#x27; PK is &#x27;id&#x27; instead of &#x27;tag_id&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">SERIAL_COLUMN</span></div><span class="dorm-audit__target">account · id</span></div><div class="dorm-audit__detail">Column account.id uses owned SERIAL sequence default (nextval(&#x27;account_id_seq&#x27;::regclass)).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">SERIAL_COLUMN</span></div><span class="dorm-audit__target">order · id</span></div><div class="dorm-audit__detail">Column order.id uses owned SERIAL sequence default (nextval(&#x27;order_id_seq&#x27;::regclass)).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">SERIAL_COLUMN</span></div><span class="dorm-audit__target">orderstatus · id</span></div><div class="dorm-audit__detail">Column orderstatus.id uses owned SERIAL sequence default (nextval(&#x27;orderstatus_id_seq&#x27;::regclass)).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">SERIAL_COLUMN</span></div><span class="dorm-audit__target">shippingaddress · id</span></div><div class="dorm-audit__detail">Column shippingaddress.id uses owned SERIAL sequence default (nextval(&#x27;shippingaddress_id_seq&#x27;::regclass)).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">SERIAL_COLUMN</span></div><span class="dorm-audit__target">tag · id</span></div><div class="dorm-audit__detail">Column tag.id uses owned SERIAL sequence default (nextval(&#x27;tag_id_seq&#x27;::regclass)).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">TYPE_TABLE_CANDIDATE</span></div><span class="dorm-audit__target">account</span></div><div class="dorm-audit__detail">Table &#x27;account&#x27; looks like a lookup table (Single integer PK + unique character varying(120) <code>email</code>, referenced by order, shippingaddress.)</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">TYPE_TABLE_CANDIDATE</span></div><span class="dorm-audit__target">orderstatus</span></div><div class="dorm-audit__detail">Table &#x27;orderstatus&#x27; looks like a lookup table (Single integer PK + unique character varying(32) <code>code</code>, referenced by order.)</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">TYPE_TABLE_CANDIDATE</span></div><span class="dorm-audit__target">tag</span></div><div class="dorm-audit__detail">Table &#x27;tag&#x27; looks like a lookup table (Single integer PK + unique character varying(64) <code>name</code>, referenced by ordertag.)</div></li>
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
    "unmanaged": 0
  },
  "findings": [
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
      "message": "Table 'orderstatus' PK is 'id' instead of 'orderstatus_id'.",
      "object_kind": "primary_key",
      "object_name": "id",
      "severity": "migration_required",
      "suggestion": "Rename single int/UUID PK to `<table_name>_id`, or add surrogate PK.",
      "table": "orderstatus"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "PK_COMPOSITE",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Table 'ordertag' uses composite PK (order_id, tag_id).",
      "object_kind": "primary_key",
      "object_name": "order_id,tag_id",
      "severity": "migration_required",
      "suggestion": "Add surrogate `<table_name>_id` PK and demote composite PK to `pg.Unique(...)`.",
      "table": "ordertag"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "PK_NAME_MISMATCH",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Table 'shippingaddress' PK is 'id' instead of 'shippingaddress_id'.",
      "object_kind": "primary_key",
      "object_name": "id",
      "severity": "migration_required",
      "suggestion": "Rename single int/UUID PK to `<table_name>_id`, or add surrogate PK.",
      "table": "shippingaddress"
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
      "message": "Column orderstatus.id uses owned SERIAL sequence default (nextval('orderstatus_id_seq'::regclass)).",
      "object_kind": "column",
      "object_name": "id",
      "severity": "info",
      "suggestion": "Assimilate upgrades SERIAL PKs to IDENTITY; bind uses `server_managed=True`.",
      "table": "orderstatus"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "SERIAL_COLUMN",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Column shippingaddress.id uses owned SERIAL sequence default (nextval('shippingaddress_id_seq'::regclass)).",
      "object_kind": "column",
      "object_name": "id",
      "severity": "info",
      "suggestion": "Assimilate upgrades SERIAL PKs to IDENTITY; bind uses `server_managed=True`.",
      "table": "shippingaddress"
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
      "message": "Table 'account' looks like a lookup table (Single integer PK + unique character varying(120) `email`, referenced by order, shippingaddress.)",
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
      "message": "Table 'orderstatus' looks like a lookup table (Single integer PK + unique character varying(32) `code`, referenced by order.)",
      "object_kind": "table",
      "object_name": "orderstatus",
      "severity": "info",
      "suggestion": "Review candidate; pass `--type-table <table>` or `as_type_table=True` to promote.",
      "table": "orderstatus"
    },
    {
      "auto_fixable": true,
      "category": "type_table",
      "code": "TYPE_TABLE_CANDIDATE",
      "doc_anchor": "type-table-namespace",
      "message": "Table 'tag' looks like a lookup table (Single integer PK + unique character varying(64) `name`, referenced by ordertag.)",
      "object_kind": "table",
      "object_name": "tag",
      "severity": "info",
      "suggestion": "Review candidate; pass `--type-table <table>` or `as_type_table=True` to promote.",
      "table": "tag"
    }
  ],
  "ignored_tables": [],
  "migratable": true,
  "schema": "public",
  "table_count": 6,
  "type_table_candidates": [
    {
      "code_column": "email",
      "code_pg_type": "character varying(120)",
      "confidence": "medium",
      "pk_column": "id",
      "pk_pg_type": "integer",
      "reason": "Single integer PK + unique character varying(120) `email`, referenced by order, shippingaddress.",
      "referencing_tables": [
        "order",
        "shippingaddress"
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
      "table": "orderstatus"
    },
    {
      "code_column": "name",
      "code_pg_type": "character varying(64)",
      "confidence": "high",
      "pk_column": "id",
      "pk_pg_type": "integer",
      "reason": "Single integer PK + unique character varying(64) `name`, referenced by ordertag.",
      "referencing_tables": [
        "ordertag"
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

## Phased Assimilation Plan

<!-- dorm:assimilation-case cases/07_concatenated_table_names plan -->
```sql title="Generated by pgdorm adopt-plan --format sql · tests/integration/migrations/onboarding/cases/07_concatenated_table_names/__captured__/plan.sql"
-- pgdorm Assimilation Plan: <UTC_VER>_07_concatenated_table_names (07_concatenated_table_names)
-- Checksum: <CHECKSUM>
-- Ignored tables: (none)
-- Preserved unmanaged objects: 0

-- ===========================================================================
-- PHASE 2 (TRANSACTIONAL DDL): Atomic pgdorm compiled schema assimilation
-- ===========================================================================
BEGIN;

-- (Optional PRE-DDL hook: DROP blocking views/matviews here)

-- [1] (ACCESS EXCLUSIVE) Rename table order -> order_record
ALTER TABLE public."order"
  RENAME TO order_record;
-- [2] (ACCESS EXCLUSIVE) Rename table orderstatus -> order_status_type
ALTER TABLE public.orderstatus
  RENAME TO order_status_type;
-- [3] (ACCESS EXCLUSIVE) Rename table ordertag -> order_tag
ALTER TABLE public.ordertag
  RENAME TO order_tag;
-- [4] (ACCESS EXCLUSIVE) Rename table shippingaddress -> shipping_address
ALTER TABLE public.shippingaddress
  RENAME TO shipping_address;
-- [5] (ACCESS EXCLUSIVE) Rename column account.id -> account_id
ALTER TABLE public.account
  RENAME COLUMN id TO account_id;
-- [6] (ACCESS EXCLUSIVE) Rename column order_record.id -> order_record_id
ALTER TABLE public.order_record
  RENAME COLUMN id TO order_record_id;
-- [7] (ACCESS EXCLUSIVE) Rename column order_record.status_id -> order_status_type_id
ALTER TABLE public.order_record
  RENAME COLUMN status_id TO order_status_type_id;
-- [8] (ACCESS EXCLUSIVE) Rename column order_status_type.id -> order_status_type_id
ALTER TABLE public.order_status_type
  RENAME COLUMN id TO order_status_type_id;
-- [9] (ACCESS EXCLUSIVE) Rename column order_tag.order_id -> order_record_id
ALTER TABLE public.order_tag
  RENAME COLUMN order_id TO order_record_id;
-- [10] (ACCESS EXCLUSIVE) Rename column shipping_address.id -> shipping_address_id
ALTER TABLE public.shipping_address
  RENAME COLUMN id TO shipping_address_id;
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
-- [16] (ACCESS EXCLUSIVE) Drop default on order_status_type.order_status_type_id
ALTER TABLE public.order_status_type
  ALTER COLUMN order_status_type_id DROP DEFAULT;
-- [17] (ACCESS EXCLUSIVE) Alter column type order_status_type.code -> text
ALTER TABLE public.order_status_type
  ALTER COLUMN code TYPE TEXT;
-- [18] (ACCESS EXCLUSIVE) Add column order_tag.order_tag_id
ALTER TABLE public.order_tag
  ADD COLUMN order_tag_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL;
-- [19] (ACCESS EXCLUSIVE) Drop constraint ordertag_pkey on order_tag
ALTER TABLE public.order_tag
  DROP CONSTRAINT IF EXISTS ordertag_pkey;
-- [20] (ACCESS EXCLUSIVE) Add PRIMARY KEY pk_czstclug on order_tag
ALTER TABLE public.order_tag
  ADD CONSTRAINT pk_czstclug PRIMARY KEY (order_tag_id);
-- [21] (ACCESS EXCLUSIVE) Drop default on shipping_address.shipping_address_id
ALTER TABLE public.shipping_address
  ALTER COLUMN shipping_address_id DROP DEFAULT;
-- [22] (ACCESS EXCLUSIVE) Add identity on shipping_address.shipping_address_id
ALTER TABLE public.shipping_address
  ALTER COLUMN shipping_address_id ADD GENERATED BY DEFAULT AS IDENTITY;
-- [23] (ACCESS EXCLUSIVE) Drop default on tag.tag_id
ALTER TABLE public.tag
  ALTER COLUMN tag_id DROP DEFAULT;
-- [24] (ACCESS EXCLUSIVE) Add identity on tag.tag_id
ALTER TABLE public.tag
  ALTER COLUMN tag_id ADD GENERATED BY DEFAULT AS IDENTITY;

COMMIT;

-- ===========================================================================
-- PHASE 4 (POST-COMMIT ONLINE / AUTOCOMMIT): CONCURRENTLY & VALIDATE steps
-- Run outside any BEGIN ... COMMIT block (or call pgm.finalize_external()).
-- ===========================================================================
-- [post-1] (NONE) Seed new TypeTable rows for order_status_type
-- (Parameterized query executed automatically by pgm.finalize_external())
INSERT INTO public.order_status_type (order_status_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6)
ON CONFLICT (order_status_type_id) DO NOTHING;
-- [post-2] (SHARE UPDATE EXCLUSIVE) Build unique index CONCURRENTLY uq_zxwphvsx
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS uq_zxwphvsx
  ON public.order_tag (order_record_id, tag_id);
-- [post-3] (ACCESS EXCLUSIVE) Attach UNIQUE constraint uq_zxwphvsx via index
ALTER TABLE public.order_tag
  ADD CONSTRAINT uq_zxwphvsx UNIQUE USING INDEX uq_zxwphvsx;
-- [post-4] (SHARE UPDATE EXCLUSIVE) Drop index ordertag_order_id
DROP INDEX CONCURRENTLY IF EXISTS public.ordertag_order_id;
```
<!-- /dorm:assimilation-case -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Composite & Natural PKs](composite-and-natural-pks.md) | [Deal Breakers & Matrix →](../deal-breakers.md) |
<!-- /dorm:nav -->
