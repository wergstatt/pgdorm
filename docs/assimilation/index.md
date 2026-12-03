# Assimilation — Switching Stacks & Onboarding Existing Databases

Coming from **Pure SQL**, **SQLAlchemy**, **SQLModel**, **Django**, **Tortoise**, **Piccolo**, or **Peewee**? Switching stacks usually fails in one of two places: translating your mental model for queries, or migrating an existing production schema without breaking live views, sequences, or indexes.

- **Translating your mental model first?** Start with the 5-minute [Coming From Another ORM?](../guide/coming-from-other-orms.md) vocabulary map (`Session` → `Pool`, `selectinload` → `split_load`, `in_` → `in_any`, Alembic → `pgdorm.migrate`).
- **Shared database or external SQL contract?** Start with **Zero-DDL Bind (`pgdorm scaffold --mode bind`)**: it generates typed `pgdorm` models that bind directly to your untouched PostgreSQL tables (`strict_pk=False`, exact `pk_order`, `preserved_constraints`, zero renames, zero DDL, `plan_migration().ops == ()`).
- **Ready to normalize onto full `pgdorm` conventions?** Use the default **Full Assimilation (`pgdorm scaffold --mode assimilate`)**: it audits your live catalog, scaffolds compliant Python models plus an exact `AdoptionMap`, compiles atomic transactional DDL + online `CONCURRENTLY` steps, coordinates unmanaged views/triggers/routines atomically, and verifies zero drift and zero FK loss.

> [!IMPORTANT]
> **Built for AI coding agents and DBAs alike.** Nobody wants to hand-translate 60 tables and rewrite every view by memory. Every command below supports `--json` and deterministic 4-phase SQL blueprints so a coding agent can inspect the gap, plan exact renames, wrap view updates in an atomic transaction, and verify `check_drift().in_sync == True` without guesswork.

---

## The legacy shop corpus

Unlike the 20-chapter [Elephant Dormitory](../story/schema_reference.md) tutorial (which starts from a greenfield `pgdorm` schema), the assimilation walkthroughs and pattern pages share a small legacy e-commerce schema: **`accounts`**, **`orders`**, **`order_statuses`**, **`tags`**, and **`order_tags`**. It is intentionally shaped like a real existing application — plural table names, bare `id` primary keys, `SERIAL` sequences, unindexed foreign keys, and an unmanaged view — so you can see how `pgdorm` audits, binds, and normalizes it across seven stacks and hard PostgreSQL edge cases.

---

## Pathway A — Start From Your Framework

All seven walkthroughs below assimilate the **same Billing & Orders domain** (`order_statuses`, `accounts`, `orders`, `tags`, and a many-to-many join table) expressed in each framework's authentic idioms — matching all six peer ORMs from our [Benchmarks](../benchmarks/index.md) plus Pure SQL, each opening with a **table-aligned side-by-side Before ↔ After comparison**. Every audit report, generated Python model file, and compiled SQL plan is **captured directly from live PostgreSQL integration tests**.

<!-- dorm:assimilation-mosaic frameworks -->
<div class="dorm-mosaic dorm-mosaic--four" markdown="1">

<article class="dorm-tile dorm-tile--ok" markdown="1">
<div class="dorm-tile__kicker">Framework 01 · Hand-Written SQL</div>

### [Pure SQL](frameworks/pure-sql.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--primary">21 audit findings</span><span class="dorm-pill dorm-pill--ok">19 TX + 6 online steps</span><span class="dorm-pill dorm-pill--ok">Atomic external TX</span></div>

<p class="dorm-tile__blurb" markdown="span">Plural tables, BIGSERIAL PKs, composite-PK join table, an unmanaged GIN index, and a live view rewritten atomically via the external transaction bridge.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open Pure SQL walkthrough →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Framework 02 · Declarative + Alembic</div>

### [SQLAlchemy 2](frameworks/sqlalchemy.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--primary">19 audit findings</span><span class="dorm-pill dorm-pill--ok">19 TX + 6 online steps</span><span class="dorm-pill dorm-pill--ok">alembic_version ignored</span></div>

<p class="dorm-tile__blurb" markdown="span">Mapped classes + secondary Table('order_tags') composite PK + unindexed FKs + alembic_version preserved untouched via --ignore-table.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open SQLAlchemy walkthrough →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Framework 03 · FastAPI / Pydantic</div>

### [SQLModel](frameworks/sqlmodel.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--primary">19 audit findings</span><span class="dorm-pill dorm-pill--ok">19 TX + 6 online steps</span><span class="dorm-pill dorm-pill--ok">INT4 SERIAL preserved</span></div>

<p class="dorm-tile__blurb" markdown="span">INT4 SERIAL PKs, VARCHAR lengths, OrderTagLink composite PK, and alembic_version assimilated into slotted pgdorm models with zero Pydantic import overhead.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open SQLModel walkthrough →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Framework 04 · App-Prefixed Models</div>

### [Django ORM](frameworks/django.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--primary">9 audit findings</span><span class="dorm-pill dorm-pill--ok">9 TX + 1 online steps</span><span class="dorm-pill dorm-pill--ok">django_content_type safe</span></div>

<p class="dorm-tile__blurb" markdown="span">billing_* app-prefixed tables, django_migrations + django_content_type (_type!) isolated safely, existing FK indexes kept, and M2M table normalized.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open Django walkthrough →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Framework 05 · Async + Aerich</div>

### [Tortoise ORM](frameworks/tortoise.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--primary">20 audit findings</span><span class="dorm-pill dorm-pill--ok">19 TX + 4 online steps</span><span class="dorm-pill dorm-pill--ok">Keyless M2M fixed</span></div>

<p class="dorm-tile__blurb" markdown="span">INT4 SERIAL PKs, aerich ledger ignored untouched, unindexed FKs indexed online, and keyless M2M table (orders_tags) promoted with a surrogate IDENTITY PK.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open Tortoise walkthrough →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Framework 06 · Singular Tables</div>

### [Piccolo ORM](frameworks/piccolo.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--primary">18 audit findings</span><span class="dorm-pill dorm-pill--ok">16 TX + 4 online steps</span><span class="dorm-pill dorm-pill--ok">Zero entity renames</span></div>

<p class="dorm-tile__blurb" markdown="span">Already-singular tables with zero entity renames, naive TIMESTAMP mapped cleanly to pg.Timestamp, migration ledger ignored, and missing FK indexes added online.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open Piccolo walkthrough →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Framework 07 · Sync + Auto-Indexed FKs</div>

### [Peewee](frameworks/peewee.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--primary">14 audit findings</span><span class="dorm-pill dorm-pill--ok">16 TX + 4 online steps</span><span class="dorm-pill dorm-pill--ok">FK indexes kept</span></div>

<p class="dorm-tile__blurb" markdown="span">Existing FK indexes preserved untouched, migratehistory ignored, naive DateTimeField mapped to pg.Timestamp, and CompositeKey M2M promoted online.</p>

<div class="dorm-tile__cta" aria-hidden="true">Open Peewee walkthrough →</div>
</article>

</div>
<!-- /dorm:assimilation-mosaic -->

---

## Agent Playbook (Copy-Paste Protocol)

Give this 5-step loop to any coding agent (or run it yourself) against a staging copy of your PostgreSQL database:

```bash
# 1. Inspect the live catalog (read-only, no --app required).
#    Exit 0 = migratable, Exit 3 = blockers present.
#    Note: global flags (--dsn, --schema, --ignore-table, --json) precede the subcommand;
#    subcommand flags (--type-table, --out, --adoption, --format) follow it.
pgdorm --dsn "$DATABASE_URL" --schema public \
  --ignore-table alembic_version --ignore-table django_migrations \
  --json audit-schema > audit.json

# 2. Check audit.json:
#    - If migratable == false, resolve or isolate every BLOCKER finding first.
#    - Inspect type_table_candidates and decide which lookup tables to promote.
#    - Inspect unmanaged_objects (views, matviews, triggers, routines, special indexes).

# 3. Scaffold Python models + APP directly from PostgreSQL.
#    Repeat the same --ignore-table flags you passed to audit-schema.
#
#    Option A — Zero-DDL Bind (shared DBs, external SQL, or phased adoption):
#      Generates models bound to your exact existing tables/columns with ZERO DDL
#      (plan_migration().ops == () on the live database immediately).
pgdorm --dsn "$DATABASE_URL" --schema public \
  --ignore-table alembic_version --ignore-table django_migrations \
  scaffold --mode bind --out app/models.py

#    Option B — Full Assimilation (default: --mode assimilate):
#      Normalizes plural tables, bare id PKs, TypeTables, and missing FK indexes.
#      Optional zero-rewrite cleanup flags:
#        --modernize              Upgrade legacy UUID PK defaults (gen_random_uuid() / uuid_generate_v4()) -> pg.uuidv7()
#        --surrogate-pk uuidv7    Use UUID DEFAULT uuidv7() (instead of BIGINT IDENTITY) for newly added surrogate PKs
pgdorm --dsn "$DATABASE_URL" --schema public \
  --ignore-table alembic_version --ignore-table django_migrations \
  scaffold --type-table order_statuses --modernize --out app/models.py

# 4. Preview the exact 4-phase SQL plan + rename impact warnings (read-only).
#    Include PYTHONPATH=. when app/models.py is not installed as a package yet.
#    (adopt-plan reads ignore_tables directly from ADOPTION_MAP.)
PYTHONPATH=. pgdorm --dsn "$DATABASE_URL" --schema public \
  --app app.models:APP adopt-plan \
  --adoption app.models:ADOPTION_MAP \
  --format sql > assimilation.sql

# 5. Execute and verify BOTH zero drift AND zero pending model diffs:
#    - Review every hazard in assimilation.sql first! Never pass blanket
#      `allow_destructive=True` blindly: table/column renames and constraint swaps
#      require `allow_breaking=True`; only enable `allow_destructive=True` if you
#      explicitly intend to drop a table or column.
#    - Zero impact warnings? Wrap `ap.plan.ops` in `pgm.Migration(...)` and call
#      `pgm.upgrade_schema(pool, (mig,), tables=APP.tables, allow_breaking=True,
#      ignore_tables=APP.ignore_tables)`.
#    - Views/matviews/triggers reference renamed tables? Call `plan_adoption()` ONCE
#      *before* running Phase 2 DDL, wrap Phase 1 (DROP VIEW) +
#      `execute_plan_tx(ap.plan, ...)` + Phase 3 (CREATE VIEW) in one atomic external
#      transaction (`psycopg` or `psql --single-transaction`), then pass that SAME
#      `ap.plan` into `finalize_external(pool, ap.plan, tables=APP.tables, ...)`.
#    - Finally assert BOTH zero drift (`drift`) AND zero pending ops (`status`):
PYTHONPATH=. pgdorm --dsn "$DATABASE_URL" --schema public --app app.models:APP drift
PYTHONPATH=. pgdorm --dsn "$DATABASE_URL" --schema public --app app.models:APP status
```

Ready-to-adapt `apply_adoption.py` template for Step 5 (when there are no view/trigger rename impacts; see [Porting Existing Apps](../guide/porting-existing-apps.md) for the full zero-downtime cutover and app-code migration guide):

<!-- dorm:test-code tests/unit/docs/test_doc_guide_snippets.py#port_apply_adoption title="apply_adoption.py" -->
```python title="apply_adoption.py"
async def apply_adoption(
    dsn: str,
    app: pgm.MigrationApp,
    adoption: pgm.AdoptionMap,
    *,
    schema: str = "public",
    version: str = "0001_assimilate",
) -> None:
    """Copy-paste template for Assimilation Playbook Step 5 (zero view-rename impacts)."""
    async with await pg.Pool.connect(dsn, search_path=schema) as pool:
        ap = await pgm.plan_adoption(pool, app.tables, adoption=adoption, schema=schema)
        if ap.impact_warnings:
            raise RuntimeError(
                f"Found {len(ap.impact_warnings)} view/trigger impact(s); "
                "use the external-transaction bridge (execute_plan_tx + finalize_external)."
            )
        mig = pgm.Migration(version=version, name="assimilate_schema", ops=ap.plan.ops)
        await pgm.upgrade_schema(
            pool,
            (mig,),
            tables=app.tables,
            schema=schema,
            allow_breaking=True,
            ignore_tables=app.ignore_tables,
        )
        drift = await pgm.check_drift(
            pool, tables=app.tables, schema=schema, ignore_tables=app.ignore_tables
        )
        assert drift.in_sync, f"Residual drift after assimilation: {drift}"
```
<!-- /dorm:test-code -->

> [!WARNING]
> **Critical invariant for external transactions:** Always call `plan_adoption(pool, APP.tables, adoption=ADOPTION_MAP, schema=...)` **once before** executing Phase 2 renames, and pass that **same** `ap.plan` to `finalize_external()`. Never re-run `plan_adoption()` after tables have already been renamed — otherwise Phase 4 post-commit steps (`CREATE INDEX CONCURRENTLY`, `UNIQUE USING INDEX`, `SyncTypeTable`) will be skipped! Always run `pgdorm ... status` afterward to verify `pending_ops == 0` in addition to `drift`.

> [!TIP]
> **Why `pgdorm` stays 100% raw-SQL-free even during complex assimilations:** `pgdorm` intentionally exposes no raw SQL execution API (`pg.Pool.connect(dsn, search_path=...)` only accepts typed queries). When unmanaged views or PL/pgSQL functions need custom SQL adjustments alongside table renames, `execute_plan_tx()` feeds `pgdorm`'s compiled transactional DDL into your external driver (`psycopg` or `psql --single-transaction`), and `finalize_external()` runs online `CONCURRENTLY` / `VALIDATE` / `SyncTypeTable` steps afterward and records the verified snapshot in `_pgdorm`. Note that `TypeTable` `code` values preserve exact enum seed casing (e.g. `'paid'`), so verify `WHERE s.code = '...'` predicates when recreating views.

---

## Pathway B — Hard Patterns & Deal Breakers (Pure SQL)

Every framework eventually meets raw PostgreSQL reality: legacy `SERIAL` sequences, tables whose names already end in `_type`, GIN and expression indexes, PL/pgSQL triggers and views, native PostgreSQL `ENUM`s, composite primary keys, and features `pgdorm` intentionally refuses to guess about. Explore each hard case directly from minimal, live-tested Pure SQL schemas:

<!-- dorm:assimilation-mosaic patterns -->
<div class="dorm-mosaic" markdown="1">

<article class="dorm-tile dorm-tile--ok" markdown="1">
<div class="dorm-tile__kicker">Pattern 01 · Naming & Serials</div>

### [Serials, Plurals & Primary Keys](patterns/serial-to-identity.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--primary">8 audit findings</span><span class="dorm-pill dorm-pill--ok">8 TX + 1 online steps</span></div>

<p class="dorm-tile__blurb" markdown="span">Rename plural tables and bare id columns to <table_name>_id, preserve BIGSERIAL or opt into IDENTITY + sync_identity_from_max(), and add missing FK indexes online.</p>

<div class="dorm-tile__cta" aria-hidden="true">Inspect pattern & SQL →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Pattern 02 · Lookup Namespace</div>

### [TypeTables & _type Clashes](patterns/type-tables.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--primary">13 audit findings</span><span class="dorm-pill dorm-pill--ok">11 TX + 4 online steps</span></div>

<p class="dorm-tile__blurb" markdown="span">Promote order_statuses into an IntEnum-backed pg.TypeTable while automatically renaming a colliding regular entity table (content_type → content_kind).</p>

<div class="dorm-tile__cta" aria-hidden="true">Inspect pattern & SQL →</div>
</article>

<article class="dorm-tile dorm-tile--warn" markdown="1">
<div class="dorm-tile__kicker">Pattern 03 · Unmanaged Objects</div>

### [Views, Triggers & GIN Indexes](patterns/unmanaged-objects.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--primary">11 audit findings</span><span class="dorm-pill dorm-pill--ok">4 TX steps</span><span class="dorm-pill dorm-pill--warn">Atomic external TX</span></div>

<p class="dorm-tile__blurb" markdown="span">Protect GIN, expression, and INCLUDE indexes from drops; export live SQL definitions for views, matviews, functions, and triggers; rewrite views atomically.</p>

<div class="dorm-tile__cta" aria-hidden="true">Inspect pattern & SQL →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Pattern 04 · Rich Types & Defaults</div>

### [Native Enums, Timestamps & Defaults](patterns/types-and-defaults.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--primary">5 audit findings</span><span class="dorm-pill dorm-pill--ok">2 TX + 1 online steps</span></div>

<p class="dorm-tile__blurb" markdown="span">Bind PostgreSQL ENUMs via CustomType, TIMESTAMP WITHOUT TIME ZONE via pg.Timestamp, declarative column defaults, and online VALIDATE CONSTRAINT for NOT VALID checks.</p>

<div class="dorm-tile__cta" aria-hidden="true">Inspect pattern & SQL →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Pattern 05 · Key Hygiene</div>

### [Composite PKs, Natural Keys & Self-Cycles](patterns/composite-and-natural-pks.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--primary">13 audit findings</span><span class="dorm-pill dorm-pill--ok">14 TX + 6 online steps</span></div>

<p class="dorm-tile__blurb" markdown="span">Promote composite-PK join tables and natural-text PKs to surrogate IDENTITY keys with pg.Unique(...), and handle self-referential parent_id foreign keys.</p>

<div class="dorm-tile__cta" aria-hidden="true">Inspect pattern & SQL →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Pattern 06 · Lost Word Boundaries</div>

### [Renaming Concatenated Table Names](patterns/table-renames.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--primary">14 audit findings</span><span class="dorm-pill dorm-pill--ok">21 TX + 4 online steps</span></div>

<p class="dorm-tile__blurb" markdown="span">Turn Peewee-style ordertag / shippingaddress into order_tag / shipping_address by naming the target in the AdoptionMap; renames, PKs and FKs follow in one plan.</p>

<div class="dorm-tile__cta" aria-hidden="true">Inspect pattern & SQL →</div>
</article>

<article class="dorm-tile dorm-tile--danger" markdown="1">
<div class="dorm-tile__kicker">Deal Breakers · Exit Code 3</div>

### [Unsupported Features & Support Matrix](deal-breakers.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--danger">1 BLOCKER findings</span><span class="dorm-pill dorm-pill--danger">CLI exit code 3</span></div>

<p class="dorm-tile__blurb" markdown="span">INHERITS table inheritance, foreign tables (FDW), non-temporal EXCLUDE constraints, multi-dimensional arrays, and composite types — plus the full rule matrix.</p>

<div class="dorm-tile__cta" aria-hidden="true">Review deal breakers & matrix →</div>
</article>

</div>
<!-- /dorm:assimilation-mosaic -->

---

## Pathway C — Real-World Benchmark Schemas

Real databases don't look like toy tutorials. Every schema below is audited and tested live against PostgreSQL in CI (`tests/integration/migrations/corpora/`) — verifying zero-DDL `--mode bind` (`plan_migration().ops == ()`) on all four corpora plus full atomic assimilation with zero FK loss where no unmanaged views block renames:

<!-- dorm:assimilation-mosaic corpora -->
<div class="dorm-mosaic dorm-mosaic--four" markdown="1">

<article class="dorm-tile dorm-tile--ok" markdown="1">
<div class="dorm-tile__kicker">Corpus 01 · PostgreSQL Built-In</div>

### [pgbench (TPC-B-Like)](corpora/pgbench.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--primary">13 audit findings</span><span class="dorm-pill dorm-pill--ok">0-DDL bind</span><span class="dorm-pill dorm-pill--ok">Bind + Assimilate</span></div>

<p class="dorm-tile__blurb" markdown="span">4 tables, fixed-width character(84) filler columns, keyless pgbench_history. Zero-DDL bind keeps external pgbench SQL compatible while running 1-RTT pipelines.</p>

<div class="dorm-tile__cta" aria-hidden="true">Inspect pgbench audit & bind models →</div>
</article>

<article class="dorm-tile dorm-tile--ok" markdown="1">
<div class="dorm-tile__kicker">Corpus 02 · Order-Entry OLTP</div>

### [Derived from TPC-C](corpora/tpcc-derived.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--primary">19 audit findings</span><span class="dorm-pill dorm-pill--ok">0-DDL bind</span><span class="dorm-pill dorm-pill--ok">0 FK drops · Atomic</span></div>

<p class="dorm-tile__blurb" markdown="span">9 tables, ordered 2- and 3-column composite PKs and composite FKs, keyless history. Zero false UNINDEXED_FK findings and atomic 1-tx assimilation with zero FK loss.</p>

<div class="dorm-tile__cta" aria-hidden="true">Inspect TPC-C-derived audit & bind →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Corpus 03 · Rich PG Sample</div>

### [Pagila (DVD Rental)](corpora/pagila.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--primary">40 audit findings</span><span class="dorm-pill dorm-pill--ok">0-DDL bind</span><span class="dorm-pill dorm-pill--ok">Zero-DDL Bind</span></div>

<p class="dorm-tile__blurb" markdown="span">15 tables, partitioned payment table, native enum, domain, aggregate, triggers, tsvector, text[], and 7 views — audited safely and bound with zero DDL.</p>

<div class="dorm-tile__cta" aria-hidden="true">Inspect Pagila audit & bind models →</div>
</article>

<article class="dorm-tile dorm-tile--ok" markdown="1">
<div class="dorm-tile__kicker">Corpus 04 · Media Store</div>

### [Chinook](corpora/chinook.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--primary">5 audit findings</span><span class="dorm-pill dorm-pill--ok">0-DDL bind</span><span class="dorm-pill dorm-pill--ok">media_type safe</span></div>

<p class="dorm-tile__blurb" markdown="span">11 tables including media_type (_type suffix!), self-FK employee hierarchy, and composite-PK playlist_track — bound with zero DDL and full-assimilated cleanly.</p>

<div class="dorm-tile__cta" aria-hidden="true">Inspect Chinook audit & bind models →</div>
</article>

</div>
<!-- /dorm:assimilation-mosaic -->

---

## Quick rule check: what changes vs. what stays untouched

| Category | Assimilation behavior |
| :--- | :--- |
| **Table & column names** | Normalized to singular `snake_case` (`OrderItem` ↔ `order_item`), `<table_name>_id` PKs, and aligned FKs for automatic `JOIN ... USING`. |
| **Lookup tables** | Regular `pg.Table` by default; pass `--type-table <table>` to promote to an `Enum`-backed `pg.TypeTable` (`*_type`). Regular tables ending in `_type` auto-rename (`content_type` → `content_kind`). |
| **Serials, UUIDs & defaults** | Renamed `SERIAL`/`BIGSERIAL` PKs auto-upgrade to `pg.pk(default=pg.identity())` + `sync_identity_from_max()` with zero table rewrites (`migrate_serial_to_identity=True`). Pass `--modernize` to also upgrade legacy UUID PK defaults (`gen_random_uuid()` / `uuid_generate_v4()`) → `pg.uuidv7()`, and `--surrogate-pk uuidv7` to emit `UUID DEFAULT uuidv7()` on newly added surrogate PKs. |
| **Missing FK indexes & `NOT VALID` constraints** | Auto-planned online (`CREATE INDEX CONCURRENTLY`, `VALIDATE CONSTRAINT`) in Phase 4 without blocking reads/writes. |
| **Legacy migration tables** | Left completely untouched via `--ignore-table` / `MigrationApp(ignore_tables=...)` (`alembic_version`, `django_migrations`, `django_content_type`). |
| **Views, matviews, triggers, routines, GIN/GiST/expression/`INCLUDE` indexes** | **Unmanaged** — never dropped, altered, or versioned in `_pgdorm`. Live SQL definitions are exported in `audit-schema --json`, and impact warnings flag every rename dependency. |
| **Deal breakers (`INHERITS`, FDW, `EXCLUDE`, multi-dim arrays, composite types)** | Hard `BLOCKER` findings (`migratable=false`, exit code `3`) — see [Deal Breakers & Support Matrix](deal-breakers.md). |

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 8 · Buying the Building Next Door](../migrations/08_adopting_legacy_schemas.md) | [Pure SQL →](frameworks/pure-sql.md) |
<!-- /dorm:nav -->
