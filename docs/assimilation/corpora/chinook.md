# Corpus 04 · Chinook (Digital Media Store)

[← All Assimilation Pathways](../index.md) · **Live test suite:** [`tests/integration/migrations/corpora/test_corpora.py`](../../../tests/integration/migrations/corpora/test_corpora.py)

Chinook (MIT License) is a classic 11-table digital media store (`album`, `artist`, `customer`, `employee`, `genre`, `invoice`, `invoice_line`, `media_type`, `playlist`, `playlist_track`, `track`). It tests three subtle real-world edge cases:

- **The `_type` suffix collision (`media_type`):** Regular `pg.Table` classes forbid `_type` suffixes to keep the `pg.TypeTable` namespace disjoint. During assimilation (`scaffold`), `media_type` is cleanly promoted to a `pg.TypeTable` or renamed.
- **Self-referential hierarchy:** `employee.reports_to → employee.employee_id`.
- **Composite-PK join table:** `playlist_track (playlist_id, track_id)`.

| Verification Rung | Mode | Result on Live PostgreSQL |
| :--- | :--- | :---: |
| Catalog audit (`audit-schema`) | Read-only | ✅ `migratable=True` |
| Full assimilation (`scaffold`) | Assimilate | ✅ Atomic 1-tx, all FKs preserved, `plan_migration().ops == ()` |

---

## 1. Source Schema

<!-- dorm:assimilation-case corpora/04_chinook source -->
<details class="contender" data-label="PostgreSQL DDL (schema.sql)" markdown="1">
<summary>PostgreSQL DDL (schema.sql)</summary>

```sql title="tests/integration/migrations/corpora/04_chinook/schema.sql"
-- Chinook digital media store schema (PostgreSQL snake_case edition).
-- Licence: MIT License (lerocha/chinook-database).
CREATE TABLE artist (
    artist_id integer PRIMARY KEY,
    name varchar(120)
);

CREATE TABLE album (
    album_id integer PRIMARY KEY,
    title varchar(160) NOT NULL,
    artist_id integer NOT NULL REFERENCES artist(artist_id)
);
CREATE INDEX album_artist_id_idx ON album (artist_id);

CREATE TABLE media_type (
    media_type_id integer PRIMARY KEY,
    name varchar(120)
);

CREATE TABLE genre (
    genre_id integer PRIMARY KEY,
    name varchar(120)
);

CREATE TABLE track (
    track_id integer PRIMARY KEY,
    name varchar(200) NOT NULL,
    album_id integer REFERENCES album(album_id),
    media_type_id integer NOT NULL REFERENCES media_type(media_type_id),
    genre_id integer REFERENCES genre(genre_id),
    composer varchar(220),
    milliseconds integer NOT NULL,
    bytes integer,
    unit_price numeric(10, 2) NOT NULL
);
CREATE INDEX track_album_id_idx ON track (album_id);
CREATE INDEX track_genre_id_idx ON track (genre_id);
CREATE INDEX track_media_type_id_idx ON track (media_type_id);

CREATE TABLE playlist (
    playlist_id integer PRIMARY KEY,
    name varchar(120)
);

CREATE TABLE playlist_track (
    playlist_id integer NOT NULL REFERENCES playlist(playlist_id),
    track_id integer NOT NULL REFERENCES track(track_id),
    PRIMARY KEY (playlist_id, track_id)
);
CREATE INDEX playlist_track_track_id_idx ON playlist_track (track_id);

CREATE TABLE employee (
    employee_id integer PRIMARY KEY,
    last_name varchar(20) NOT NULL,
    first_name varchar(20) NOT NULL,
    title varchar(30),
    reports_to integer REFERENCES employee(employee_id),
    birth_date timestamp without time zone,
    hire_date timestamp without time zone,
    address varchar(70),
    city varchar(40),
    state varchar(40),
    country varchar(40),
    postal_code varchar(10),
    phone varchar(24),
    fax varchar(24),
    email varchar(60)
);
CREATE INDEX employee_reports_to_idx ON employee (reports_to);

CREATE TABLE customer (
    customer_id integer PRIMARY KEY,
    first_name varchar(40) NOT NULL,
    last_name varchar(20) NOT NULL,
    company varchar(80),
    address varchar(70),
    city varchar(40),
    state varchar(40),
    country varchar(40),
    postal_code varchar(10),
    phone varchar(24),
    fax varchar(24),
    email varchar(60) NOT NULL,
    support_rep_id integer REFERENCES employee(employee_id)
);
CREATE INDEX customer_support_rep_id_idx ON customer (support_rep_id);

CREATE TABLE invoice (
    invoice_id integer PRIMARY KEY,
    customer_id integer NOT NULL REFERENCES customer(customer_id),
    invoice_date timestamp without time zone NOT NULL,
    billing_address varchar(70),
    billing_city varchar(40),
    billing_state varchar(40),
    billing_country varchar(40),
    billing_postal_code varchar(10),
    total numeric(10, 2) NOT NULL
);
CREATE INDEX invoice_customer_id_idx ON invoice (customer_id);

CREATE TABLE invoice_line (
    invoice_line_id integer PRIMARY KEY,
    invoice_id integer NOT NULL REFERENCES invoice(invoice_id),
    track_id integer NOT NULL REFERENCES track(track_id),
    unit_price numeric(10, 2) NOT NULL,
    quantity integer NOT NULL
);
CREATE INDEX invoice_line_invoice_id_idx ON invoice_line (invoice_id);
CREATE INDEX invoice_line_track_id_idx ON invoice_line (track_id);
```

</details>
<!-- /dorm:assimilation-case -->

## 2. Live Catalog Audit

<!-- dorm:assimilation-case corpora/04_chinook audit -->
<div class="dorm-audit">
<div class="dorm-audit__head">
<div><span class="dorm-pill dorm-pill--ok">migratable · exit 0</span></div>
<div class="dorm-audit__summary"><span class="dorm-pill dorm-pill--primary">2 migration</span><span class="dorm-pill dorm-pill--muted">3 info</span></div>
</div>
<ul class="dorm-audit__list">
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">NON_TYPE_TABLE_ENDS_WITH_TYPE</span></div><span class="dorm-audit__target">media_type</span></div><div class="dorm-audit__detail">Table &#x27;media_type&#x27; ends with <code>_type</code> (reserved for pg.TypeTable).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_COMPOSITE</span></div><span class="dorm-audit__target">playlist_track · playlist_id,track_id</span></div><div class="dorm-audit__detail">Table &#x27;playlist_track&#x27; uses composite PK (playlist_id, track_id).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">TIMESTAMP_WITHOUT_TZ</span></div><span class="dorm-audit__target">employee · birth_date</span></div><div class="dorm-audit__detail">Column employee.birth_date uses TIMESTAMP WITHOUT TIME ZONE.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">TIMESTAMP_WITHOUT_TZ</span></div><span class="dorm-audit__target">employee · hire_date</span></div><div class="dorm-audit__detail">Column employee.hire_date uses TIMESTAMP WITHOUT TIME ZONE.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--muted">INFO</span><span class="dorm-audit__code">TIMESTAMP_WITHOUT_TZ</span></div><span class="dorm-audit__target">invoice · invoice_date</span></div><div class="dorm-audit__detail">Column invoice.invoice_date uses TIMESTAMP WITHOUT TIME ZONE.</div></li>
</ul>
</div>

<details class="wire" markdown="1">
<summary>Inspect raw machine-readable audit JSON (tests/integration/migrations/corpora/04_chinook/__captured__/audit.json)</summary>

```json
{
  "counts": {
    "blocker": 0,
    "info": 3,
    "migration_required": 2,
    "unmanaged": 0
  },
  "findings": [
    {
      "auto_fixable": true,
      "category": "naming",
      "code": "NON_TYPE_TABLE_ENDS_WITH_TYPE",
      "doc_anchor": "type-table-namespace",
      "message": "Table 'media_type' ends with `_type` (reserved for pg.TypeTable).",
      "object_kind": "table",
      "object_name": "media_type",
      "severity": "migration_required",
      "suggestion": "Either promote to `pg.TypeTable` or rename the entity table (e.g. `*_kind`).",
      "table": "media_type"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "PK_COMPOSITE",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Table 'playlist_track' uses composite PK (playlist_id, track_id).",
      "object_kind": "primary_key",
      "object_name": "playlist_id,track_id",
      "severity": "migration_required",
      "suggestion": "Add surrogate `<table_name>_id` PK and demote composite PK to `pg.Unique(...)`.",
      "table": "playlist_track"
    },
    {
      "auto_fixable": false,
      "category": "types",
      "code": "TIMESTAMP_WITHOUT_TZ",
      "doc_anchor": "column-types",
      "message": "Column employee.birth_date uses TIMESTAMP WITHOUT TIME ZONE.",
      "object_kind": "column",
      "object_name": "birth_date",
      "severity": "info",
      "suggestion": "Scaffold emits `pg.Col[pg.Timestamp]` automatically.",
      "table": "employee"
    },
    {
      "auto_fixable": false,
      "category": "types",
      "code": "TIMESTAMP_WITHOUT_TZ",
      "doc_anchor": "column-types",
      "message": "Column employee.hire_date uses TIMESTAMP WITHOUT TIME ZONE.",
      "object_kind": "column",
      "object_name": "hire_date",
      "severity": "info",
      "suggestion": "Scaffold emits `pg.Col[pg.Timestamp]` automatically.",
      "table": "employee"
    },
    {
      "auto_fixable": false,
      "category": "types",
      "code": "TIMESTAMP_WITHOUT_TZ",
      "doc_anchor": "column-types",
      "message": "Column invoice.invoice_date uses TIMESTAMP WITHOUT TIME ZONE.",
      "object_kind": "column",
      "object_name": "invoice_date",
      "severity": "info",
      "suggestion": "Scaffold emits `pg.Col[pg.Timestamp]` automatically.",
      "table": "invoice"
    }
  ],
  "ignored_tables": [],
  "migratable": true,
  "schema": "public",
  "table_count": 11,
  "type_table_candidates": [],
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

## 3. Zero-DDL Bind Models (`pgdorm scaffold --mode bind`)

<!-- dorm:assimilation-case corpora/04_chinook scaffold -->
```python title="Generated by pgdorm scaffold · tests/integration/migrations/corpora/04_chinook/__captured__/scaffold.py.txt"
from decimal import Decimal

import pgdorm as pg
import pgdorm.migrate as pgm


class Artist(pg.Table):
    artist_id: pg.Col[pg.Int4] = pg.pk()
    name: pg.Col[str | None] = pg.col(max_len=120, default=None)


class Album(pg.Table):
    album_id: pg.Col[pg.Int4] = pg.pk()
    title: pg.Col[str] = pg.col(max_len=160)
    artist_id: pg.Col[pg.Int4] = pg.fk(Artist, on_delete=pg.enums.OnDelete.NO_ACTION)


class Employee(pg.Table):
    employee_id: pg.Col[pg.Int4] = pg.pk()
    last_name: pg.Col[str] = pg.col(max_len=20)
    first_name: pg.Col[str] = pg.col(max_len=20)
    title: pg.Col[str | None] = pg.col(max_len=30, default=None)
    reports_to_employee_id: pg.Col[pg.Int4 | None] = pg.self_fk(on_delete=pg.enums.OnDelete.NO_ACTION, default=None)
    birth_date: pg.Col[pg.Timestamp | None] = pg.col(default=None)
    hire_date: pg.Col[pg.Timestamp | None] = pg.col(default=None)
    address: pg.Col[str | None] = pg.col(max_len=70, default=None)
    city: pg.Col[str | None] = pg.col(max_len=40, default=None)
    state: pg.Col[str | None] = pg.col(max_len=40, default=None)
    country: pg.Col[str | None] = pg.col(max_len=40, default=None)
    postal_code: pg.Col[str | None] = pg.col(max_len=10, default=None)
    phone: pg.Col[str | None] = pg.col(max_len=24, default=None)
    fax: pg.Col[str | None] = pg.col(max_len=24, default=None)
    email: pg.Col[str | None] = pg.col(max_len=60, default=None)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.Index(cls.reports_to_employee_id),
        )


class Customer(pg.Table):
    customer_id: pg.Col[pg.Int4] = pg.pk()
    first_name: pg.Col[str] = pg.col(max_len=40)
    last_name: pg.Col[str] = pg.col(max_len=20)
    company: pg.Col[str | None] = pg.col(max_len=80, default=None)
    address: pg.Col[str | None] = pg.col(max_len=70, default=None)
    city: pg.Col[str | None] = pg.col(max_len=40, default=None)
    state: pg.Col[str | None] = pg.col(max_len=40, default=None)
    country: pg.Col[str | None] = pg.col(max_len=40, default=None)
    postal_code: pg.Col[str | None] = pg.col(max_len=10, default=None)
    phone: pg.Col[str | None] = pg.col(max_len=24, default=None)
    fax: pg.Col[str | None] = pg.col(max_len=24, default=None)
    email: pg.Col[str] = pg.col(max_len=60)
    support_rep_employee_id: pg.Col[pg.Int4 | None] = pg.fk(Employee, on_delete=pg.enums.OnDelete.NO_ACTION, default=None)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.Index(cls.support_rep_employee_id),
        )


class Genre(pg.Table):
    genre_id: pg.Col[pg.Int4] = pg.pk()
    name: pg.Col[str | None] = pg.col(max_len=120, default=None)


class Invoice(pg.Table):
    invoice_id: pg.Col[pg.Int4] = pg.pk()
    customer_id: pg.Col[pg.Int4] = pg.fk(Customer, on_delete=pg.enums.OnDelete.NO_ACTION)
    invoice_date: pg.Col[pg.Timestamp]
    billing_address: pg.Col[str | None] = pg.col(max_len=70, default=None)
    billing_city: pg.Col[str | None] = pg.col(max_len=40, default=None)
    billing_state: pg.Col[str | None] = pg.col(max_len=40, default=None)
    billing_country: pg.Col[str | None] = pg.col(max_len=40, default=None)
    billing_postal_code: pg.Col[str | None] = pg.col(max_len=10, default=None)
    total: pg.Col[Decimal] = pg.col(precision=10, scale=2)


class MediaKind(pg.Table):
    media_kind_id: pg.Col[pg.Int4] = pg.pk()
    name: pg.Col[str | None] = pg.col(max_len=120, default=None)


class Playlist(pg.Table):
    playlist_id: pg.Col[pg.Int4] = pg.pk()
    name: pg.Col[str | None] = pg.col(max_len=120, default=None)


class Track(pg.Table):
    track_id: pg.Col[pg.Int4] = pg.pk()
    name: pg.Col[str] = pg.col(max_len=200)
    album_id: pg.Col[pg.Int4 | None] = pg.fk(Album, on_delete=pg.enums.OnDelete.NO_ACTION, default=None)
    media_kind_id: pg.Col[pg.Int4] = pg.fk(MediaKind, on_delete=pg.enums.OnDelete.NO_ACTION)
    genre_id: pg.Col[pg.Int4 | None] = pg.fk(Genre, on_delete=pg.enums.OnDelete.NO_ACTION, default=None)
    composer: pg.Col[str | None] = pg.col(max_len=220, default=None)
    milliseconds: pg.Col[pg.Int4]
    bytes: pg.Col[pg.Int4 | None] = pg.col(default=None)
    unit_price: pg.Col[Decimal] = pg.col(precision=10, scale=2)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.Index(cls.album_id),
            pg.Index(cls.genre_id),
        )


class InvoiceLine(pg.Table):
    invoice_line_id: pg.Col[pg.Int4] = pg.pk()
    invoice_id: pg.Col[pg.Int4] = pg.fk(Invoice, on_delete=pg.enums.OnDelete.NO_ACTION)
    track_id: pg.Col[pg.Int4] = pg.fk(Track, on_delete=pg.enums.OnDelete.NO_ACTION)
    unit_price: pg.Col[Decimal] = pg.col(precision=10, scale=2)
    quantity: pg.Col[pg.Int4]


class PlaylistTrack(pg.Table):
    playlist_track_id: pg.Col[int] = pg.pk(default=pg.identity())
    playlist_id: pg.Col[pg.Int4] = pg.fk(Playlist, on_delete=pg.enums.OnDelete.NO_ACTION)
    track_id: pg.Col[pg.Int4] = pg.fk(Track, on_delete=pg.enums.OnDelete.NO_ACTION)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.Unique(cls.playlist_id, cls.track_id),
        )


ADOPTION_MAP = pgm.AdoptionMap(
    tables={
        'customer': pgm.TableMapping(target='customer', columns={'support_rep_id': 'support_rep_employee_id'}, pk_strategy=pgm.enums.PkStrategy.RENAME),
        'employee': pgm.TableMapping(target='employee', columns={'reports_to': 'reports_to_employee_id'}, pk_strategy=pgm.enums.PkStrategy.RENAME),
        'media_type': pgm.TableMapping(target='media_kind', columns={'media_type_id': 'media_kind_id'}, pk_strategy=pgm.enums.PkStrategy.RENAME),
        'playlist_track': pgm.TableMapping(target='playlist_track', pk_strategy=pgm.enums.PkStrategy.ADD_SURROGATE),
        'track': pgm.TableMapping(target='track', columns={'media_type_id': 'media_kind_id'}, pk_strategy=pgm.enums.PkStrategy.RENAME),
    },
)


APP = pgm.MigrationApp(tables=(Artist, Album, Employee, Customer, Genre, Invoice, MediaKind, Playlist, Track, InvoiceLine, PlaylistTrack))
```
<!-- /dorm:assimilation-case -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Pagila (DVD Rental)](pagila.md) | [Benchmarks →](../../benchmarks/index.md) |
<!-- /dorm:nav -->
