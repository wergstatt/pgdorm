# Brownfield Open-Source Assimilation Case Studies

Microbenchmarks show what 1-RTT pipelining and a Rust binary wire protocol do on isolated queries. To test whether those gains hold up on **real, brownfield open-source Python applications** — with existing schemas, migration histories, sync WSGI handlers, and full upstream test suites — we assimilated **10 real-world PostgreSQL applications** spanning **7 ORM/migration stacks** (SQLAlchemy 2.0 sync & async, Advanced-Alchemy, SQLModel, Tortoise + Aerich, Django 6.x + `django-pgtrigger`/`pglock`, and raw `psycopg2` SQL-first) and **5 web frameworks** (FastAPI, Litestar, Flask, Django + DRF, Channels).

Every project ran inside an isolated clone against live **PostgreSQL 18** on **CPython 3.15.2**, executing real preparational migrations in the upstream framework first, establishing `pgm.baseline_schema(...)` + `pgm.check_drift(...)` (`in_sync=True`, zero drift), and running the upstream `pytest` suites end-to-end.

---

## Headline Results

- **10 / 10 applications assimilated cleanly** with verified `baseline_schema()` + `check_drift()` (`in_sync=True`) and live PostgreSQL 18 test suites.
- **3 full 100% end-to-end cutovers delivered dramatic wall-time speedups** on their real upstream test suites:
  - **Alerta** (Flask + raw `psycopg2` → `pgdorm` via sync thread bridge): **2.94× faster** (`9.91s` vs `29.15s` on `test_alerts.py` + `test_blackouts.py`; **67/67** upstream tests green, zero `psycopg2` imports, zero raw SQL).
  - **AudioBookRequest** (FastAPI + sync SQLModel/`NullPool` → native async `pgdorm`): **2.56× faster** (`32s` vs `82s` across **104/104** DB/API/page/migration tests; zero `sqlmodel`/`sqlalchemy` imports across all 16 internal modules and all 35 routers).
  - **gooseBit** (FastAPI + async Tortoise/Aerich → `pgdorm`): **33% faster** (`39.48s` for **261 passed** vs `59.35s` for 258 passed on Tortoise + `asyncpg`; zero raw SQL across all routes).
- **75+ real upstream schema bugs & unindexed foreign keys caught** automatically by `pgdorm`'s compile-time guardrails:
  - **Papermerge Core**: **61 unindexed foreign keys → 0**, plus PostgreSQL 18 `VIRTUAL` generated-column UDF incompatibility caught early.
  - **Litestar Fullstack**: **7 unindexed foreign keys** fixed.
  - **gooseBit**: **7 unindexed foreign keys** + legacy SQLite `JSON`/`INTEGER` column types fixed.
  - **AudioBookRequest**, **Alerta**, **Argilla**: naive `datetime` bugs caught by strict `TIMESTAMPTZ` enforcement and unfiltered `DELETE` safety caught by `UnsafeDmlError`.

---

## Tier A — Full Brownfield Assimilations (7 Production OSS Apps)

| # | Project | Upstream Stack | Assimilated Scope | Baseline & Drift | Upstream Pytest Wall-Time (Live PG 18) | Key Findings |
| :-: | :--- | :--- | :--- | :-: | :--- | :--- |
| 1 | **Alerta** (`alerta/alerta`) | Sync `psycopg2` SQL-first + Flask | **100%** (10/10 tables, zero raw SQL, Lucene parser → `pg.Expr[bool]`) | `in_sync=True` | `29.15s` → **`9.91s` (2.94× faster)**, 67/67 green | Sync WSGI thread bridge (`AsyncPoolBridge`); entire dynamic Lucene syntax compiled with zero raw SQL |
| 2 | **AudioBookRequest** (`markbeep/AudioBookRequest`) | Hybrid SQLModel + Alembic + FastAPI | **100%** (11/11 tables, 16 modules + 35 routers, 0 `sqlmodel` imports) | `in_sync=True` (29+1 Alembic → `pgdorm`) | `82s` → **`32s` (2.56× faster)**, 104/104 green | Eliminated `NullPool` + sync `psycopg2`; Rust Tokio runtime eliminated `Event loop is closed` across AnyIO fixtures |
| 3 | **gooseBit** (`UpstreamDataInc/goosebit`) | Async Tortoise + Aerich + FastAPI | **100%** (9/9 tables, ~253 ORM calls + raw SQL removed) | `in_sync=True` (14+2 Aerich → `pgdorm`) | `59.35s` → **`39.48s` (33% faster)**, 261/261 green | Indexed 7 unindexed FKs; replaced N+1 M2M prefetches with 1-RTT `Select.include().into()` |
| 4 | **Papermerge Core** (`papermerge/papermerge-core`) | Async SQLAlchemy 2 + Alembic + FastAPI | **33/33 tables** (26 domain + 7 `TypeTable`), `recursive_cte` + RBAC | `in_sync=True` | 378 baseline → **382 passed**, 17 skipped | Fixed **61 unindexed FKs → 0**; 1-RTT ancestor & subtree traversals via `pg.recursive_cte()` |
| 5 | **linkding** (`sissbruecker/linkding`) | Sync Django 6.1 + DRF | **100% domain** (22-table Registry: 10 domain + 11 `TypeTable` + `read_only` `AuthUser`) | `in_sync=True` (54+2 Django → `pgdorm`) | 273 baseline → **280/280 green** (`10.56s`) | Native `tsvector`/`websearch_to_tsquery`/`ts_headline`; Django `db_column` rename trick preserved zero-breakage prep |
| 6 | **Litestar Fullstack** (`litestar-org/litestar-fullstack`) | Async Advanced-Alchemy + Litestar | **11/11 core tables** + `TypeTable`, 6 repositories wired live | `in_sync=True` | 71/77 baseline → **35/35 cutover green** (`21.69s`) | Indexed 7 unindexed FKs; validated `pg.jsonb()` with `@dataclass` DTOs |
| 7 | **Argilla** (`argilla-io/argilla`) | Async SQLAlchemy 2 + Alembic + FastAPI | **14/14 tables** + 5 `TypeTable`, 9 upstream routes | `in_sync=True` | 82 baseline → **76/76 upstream + 4/4 green** | Verified `pg.jsonb()` alongside 1-RTT `Select.include().into()` nested hydration |

---

## Tier B — Mega-App Vertical Slices & Full Schema Gap Maps (3)

| # | Project | Upstream Stack | Vertical Slice & Gap Map | Baseline & Drift | Slice Verification (Live PG 18) | Key Takeaways |
| :-: | :--- | :--- | :--- | :-: | :--- | :--- |
| 8 | **Apache Airflow** (`apache/airflow`) | Hybrid sync SQLAlchemy 2 + 163 Alembic + FastAPI v3 | **10 flagship tables + 3 `TypeTable`** + 58-table / 163-migration Gap Map | `in_sync=True` + live `Migration` | **9/9 green** (`1.84s`) | `FOR UPDATE SKIP LOCKED`, `ON CONFLICT`, `= ANY($1)`, `BYTEA`, and `insert_many` (`UNNEST`) fit FastAPI v3 naturally; ~25 composite/natural PK tables require staged expand/contract prep |
| 9 | **Prefect** (`PrefectHQ/prefect`) | Async SQLAlchemy 2 + 121 PG Alembic + FastAPI | **12/35 flagship tables + 4 `TypeTable`** (`schema="prefect"`) + 35-table Gap Map | `in_sync=True` + `MigrationApp.upgrade` | **10/10 green** (`1.77s`) | Cleanest mega-app fit (already 100% async + Python 3.15-ready); high-churn `events`/`log` tables benefit from `PartitionBy` + streaming Arrow `COPY`; watch PG `pg_type` collisions when replacing `ENUM` types with `*_type` tables |
| 10 | **Authentik** (`goauthentik/authentik`) | Hybrid Django + `pgtrigger`/`pglock` + DRF | **25-table slice** (15 core + 10 `TypeTable`) + 81-file / 245-model Gap Map | **`in_sync=True` with live `pgtrigger` triggers** | **14/14 green** | `baseline_schema()` + `check_drift()` coexisted cleanly with active PL/pgSQL `pgtrigger` triggers and zero-raw-SQL `pg_try_advisory_xact_lock`; 60+ Django MTI subtypes drove our composite-FK 1:1 extension & `MERGE ... ON FALSE` cookbook |

---

## Recurring Brownfield Patterns Discovered

Across all 10 repositories, six recurring preparational steps appeared before retiring upstream migration tools with `pgm.baseline_schema(...)`:

1. **UUID / Natural / Composite PKs → `BIGINT` `<table_name>_id` + `pg.public_id(server_managed=False)`** *(9 / 10 apps)*:
   - Keep external API UUIDs stable with `pg.public_id(version=7, server_managed=False)` while introducing `BIGINT GENERATED BY DEFAULT AS IDENTITY` internal primary keys during expand/contract.
2. **Plural / Prefixed Tables & PostgreSQL Reserved Keywords (`user`, `group`, `order`, `key`, `type`)** *(10 / 10 apps)*:
   - Rename via preparational migrations (e.g., Django's `db_column` keeps upstream Python models green during the transition).
3. **String Discriminators & PG `ENUM`s → `pg.TypeTable` (`*_type`)** *(9 / 10 apps)*:
   - Watch for `pg_type` name collisions when creating `TABLE state_type` while `TYPE state_type AS ENUM` still exists (`DuplicateObjectError`) — use a distinct table name during expand/contract.
4. **Unindexed Foreign Keys** *(7 / 10 apps, 75+ fixed)*:
   - `pgdorm`'s `auto_index_fk = True` and compile-time `JoinLintError` surface missing FK indexes immediately before queries ever hit production.
5. **Untyped JSON/JSONB → `pg.jsonb()` / `TEXT[]` / Normalized Child Tables** *(8 / 10 apps)*:
   - String lists move to native `TEXT[]`; structured payloads use Pydantic/`@dataclass`-validated `pg.jsonb()`.
6. **Joined-Table / Multi-Table Inheritance → Composite-FK 1:1 Extension Tables** *(2 / 10 apps)*:
   - Replace shared-PK inheritance hierarchies with own-PK 1:1 extension tables enforced by composite `(entry_id, entry_type_id)` foreign keys and 1-RTT bulk `MERGE ... ON FALSE` CTEs — see [Composite-FK 1:1 Subtype Composition](../cookbook/composite-fk-subtypes.md).

For step-by-step migration playbooks, see [Adopting Existing Databases](../assimilation/index.md) and [Coming From Another ORM?](../guide/coming-from-other-orms.md).

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Package & Wheel Footprint](package-footprint.md) | [Adopting Existing Databases →](../assimilation/index.md) |
<!-- /dorm:nav -->
