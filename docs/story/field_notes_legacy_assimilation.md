# Field Note 4 — Buying the Neighbouring Hostel

<!-- dorm:hero -->
**Field Notes · ORM Design** · 🕛 Post-Launch · 16:15 · ⏱ 6 min read · 🥜🥜🥜🥜◌

`audit_schema()` · `scaffold_from_db()` · `CONCURRENTLY` · `DISTINCT ON` · `PostgresError`

▶ Run it yourself: [`examples/154_assimilating_legacy_hostel.py`](../../examples/154_assimilating_legacy_hostel.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=basement -->
> *Post-Launch, 16:15. Management just acquired the neighbouring "Tusk Inn" — complete with a five-year-old PostgreSQL database full of `BIGSERIAL` primary keys, plural table names, `interval(6)` durations, `DESC NULLS LAST` indexes, and native `ENUM`s.*
>
> **👩‍💻 Maya (worried):** Do we have to add `name="..."` overrides and raw SQL escape hatches to `pgdorm` just to adopt Tusk Inn?
>
> **🦀 Ferris (smug):** Never. `pgdorm` is opinionated on purpose: `audit_schema()` flags naming and builtin collisions up front, `scaffold_from_db(mode=pgm.enums.ScaffoldMode.ASSIMILATE, assimilate_enums=True)` generates clean `pg.Table` + `pg.TypeTable` models, and `plan_migration()` hardens the schema online with `CONCURRENTLY` and `NOT VALID` + `VALIDATE CONSTRAINT`.

## Opinionated assimilation over fragile overrides

When adopting a legacy PostgreSQL database, ORMs typically offer two paths:
1. **Override everything** (`__tablename__`, custom column remappers, raw SQL hooks) — which leaks legacy quirks into every future query.
2. **Audit, scaffold, and harden online** (`pgdorm.migrate`):
   - `pgm.audit_schema(pool)` inspects the live database and reports blockers (non-`snake_case` names, plural/builtin collisions, missing PKs) with concrete remediation steps.
   - `pgm.scaffold_from_db(pool, mode=pgm.enums.ScaffoldMode.ASSIMILATE, assimilate_enums=True)` introspects `BIGSERIAL` PKs, `interval(6)` (`timedelta`), indexes, and native `CREATE TYPE ... AS ENUM` types, emitting idiomatic `pg.Table` and `IntEnum` + `pg.TypeTable` definitions.
   - `pgm.plan_migration()` expands new `UNIQUE` indexes and `CHECK` constraints into lock-safe phased DDL (`CREATE UNIQUE INDEX CONCURRENTLY`, `ADD CONSTRAINT ... NOT VALID`, `VALIDATE CONSTRAINT`).

---

## 1. Auditing, scaffolding, and online hardening

<!-- dorm:code assimilating_legacy_hostel#audit_and_scaffold_hostel -->
```python title="examples/154_assimilating_legacy_hostel.py · audit_and_scaffold_hostel" hl_lines="13 25"
async def audit_and_scaffold_hostel(pool: pg.Pool) -> None:
    # 1. Create the Tusk Inn stay log and audit + scaffold it in ASSIMILATE mode.
    await pool.create_all(BunkStayV1.BunkStay)
    report = await pgm.audit_schema(pool)
    scaf = await pgm.scaffold_from_db(
        pool, mode=pgm.enums.ScaffoldMode.ASSIMILATE, assimilate_enums=True
    )
    has_table = "class BunkStay(pg.Table):" in scaf.code
    has_interval = "timedelta" in scaf.code
    print(
        f"audit blockers={len(report.blockers)} scaffold: table={has_table} interval={has_interval}"
    )
    # => audit blockers=0 scaffold: table=True interval=True

    # 2. Plan a lock-safe online pass: UNIQUE INDEX CONCURRENTLY + CHECK NOT VALID / VALIDATE.
    plan = await pgm.plan_migration(pool, (BunkStayV2.BunkStay,))
    sqls = [step.sql for step in plan.steps if step.sql]
    has_concurrent = any("CONCURRENTLY" in s for s in sqls)
    has_not_valid = any("NOT VALID" in s for s in sqls)
    has_validate = any("VALIDATE CONSTRAINT" in s for s in sqls)
    print(
        f"online plan: concurrent={has_concurrent} not_valid={has_not_valid} "
        f"validate={has_validate}"
    )
    # => online plan: concurrent=True not_valid=True validate=True

    await pgm.sync_schema(pool, (BunkStayV2.BunkStay,), title="harden_bunk_stay")
```
<!-- /dorm:code -->

**What just happened**

- `audit_schema()` verified zero blockers on the assimilated `bunk_stay` table, and `scaffold_from_db(mode=pgm.enums.ScaffoldMode.ASSIMILATE, assimilate_enums=True)` emitted `class BunkStay(pg.Table):` with `timedelta` mapped to PostgreSQL `interval`.
- Hardening `bunk_stay` with a unique `folio_ref` and a positive-duration `CHECK` constraint planned `CREATE UNIQUE INDEX CONCURRENTLY`, `ADD CONSTRAINT ... NOT VALID`, and `VALIDATE CONSTRAINT` — keeping Tusk Inn's check-in desk online throughout the migration.

---

## 2. `SELECT DISTINCT ON` deduplication & structured `PostgresError`

Tusk Inn's guest history has multiple stays per email. PostgreSQL's `SELECT DISTINCT ON (guest_email)` (via `.distinct(BunkStayV2.BunkStay.guest_email)`) returns the single latest stay per guest in **1 RTT** — and when a caller tries to insert a zero-second stay, `pgdorm` raises a typed `CheckViolationError` with structured PostgreSQL protocol fields (`sqlstate`, `table_name`, `constraint_name`, `detail`):

<!-- dorm:code assimilating_legacy_hostel#distinct_on_and_structured_errors -->
```python title="examples/154_assimilating_legacy_hostel.py · distinct_on_and_structured_errors" hl_lines="45 62"
async def distinct_on_and_structured_errors(pool: pg.Pool) -> None:
    # 1. Seed multiple stays per guest, then deduplicate with PostgreSQL SELECT DISTINCT ON.
    t1 = datetime(2026, 9, 1, 14, 0, tzinfo=UTC)
    t2 = datetime(2026, 10, 1, 15, 0, tzinfo=UTC)
    await pool.execute(
        pg.insert_many(
            BunkStayV2.BunkStay,
            [
                BunkStayV2.BunkStay(
                    guest_email="jumbo@savanna.org",
                    bunk_code="T-101",
                    stay_duration=timedelta(days=2),
                    checked_in_at=t1,
                    folio_ref="TUSK-001",
                ),
                BunkStayV2.BunkStay(
                    guest_email="jumbo@savanna.org",
                    bunk_code="T-204",
                    stay_duration=timedelta(days=3),
                    checked_in_at=t2,
                    folio_ref="TUSK-002",
                ),
                BunkStayV2.BunkStay(
                    guest_email="pip@borneo.org",
                    bunk_code="T-102",
                    stay_duration=timedelta(days=1),
                    checked_in_at=t1,
                    folio_ref="TUSK-003",
                ),
            ],
        )
    )

    async with pool.trace() as tr:
        latest = await pool.all(
            pg.select(BunkStayV2.BunkStay)
            .distinct(BunkStayV2.BunkStay.guest_email)
            .order_by(
                BunkStayV2.BunkStay.guest_email.asc(),
                BunkStayV2.BunkStay.checked_in_at.desc(),
            )
        )
    summary = ", ".join(f"{r.guest_email}->{r.bunk_code}" for r in latest)
    print(f"latest stay per guest ({tr.rtts} RTT): {summary}")
    # => latest stay per guest (1 RTT): jumbo@savanna.org->T-204, pip@borneo.org->T-102

    # 2. Structured PostgresError fields expose exact SQLSTATE, table, constraint, and detail.
    try:
        await pool.execute(
            pg.insert(BunkStayV2.BunkStay).values(
                BunkStayV2.BunkStay(
                    guest_email="bram@tundra.org",
                    bunk_code="T-301",
                    stay_duration=timedelta(seconds=0),
                    checked_in_at=t2,
                    folio_ref="TUSK-004",
                )
            )
        )
    except pg.CheckViolationError as exc:
        print(f"error: sqlstate={exc.sqlstate} table={exc.table_name} ck={exc.constraint_name}")
        # => error: sqlstate=23514 table=bunk_stay ck=ck_oqmyxagt
```
<!-- /dorm:code -->

---

## What PostgreSQL actually received

<!-- dorm:wire assimilating_legacy_hostel -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 138 statements in 63 round trips (captured live on PostgreSQL)</summary>

```sql
-- ⚙ schema setup (create_all): 4 statements omitted · full transcript in examples/__wire__/assimilating_legacy_hostel.sql

-- ── round trip 1 ──
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC;
-- → 1 row

-- ── round trip 2 · 7 statements pipelined ──
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC;
-- → 5 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1);
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC;
-- → 6 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC;
-- → 1 row
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1);
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4));
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC;
-- → 3 rows

-- ── round trip 3 · 4 statements pipelined ──
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relkind",
  "pg_class"."relispartition"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1
ORDER BY "pg_class"."relname" ASC;
-- → 4 rows
SELECT "pg_type"."oid", "pg_type"."typname", "pg_type"."typtype"
FROM "pg_catalog"."pg_type"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_type"."typnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_type"."typtype" = ANY($2)
ORDER BY "pg_type"."typname" ASC;
-- → 1 row
SELECT
  "pg_proc"."oid",
  "pg_proc"."proname",
  "pg_proc"."prokind",
  "pg_proc"."prosrc"
FROM "pg_catalog"."pg_proc"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_proc"."pronamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1
ORDER BY "pg_proc"."proname" ASC;
SELECT "pg_extension"."extname"
FROM "pg_catalog"."pg_extension"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_extension"."extnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1
ORDER BY "pg_extension"."extname" ASC;

-- ── round trip 4 · 6 statements pipelined ──
SELECT "pg_inherits"."inhrelid", "parent_cls"."relname"
FROM "pg_catalog"."pg_inherits"
INNER JOIN "pg_catalog"."pg_class" AS "parent_cls" ON "pg_inherits"."inhparent" = "parent_cls"."oid"
WHERE "pg_inherits"."inhrelid" = ANY($1);
SELECT
  "trg_cls"."relname",
  "pg_trigger"."tgname",
  "pg_proc"."proname",
  pg_catalog.pg_get_triggerdef("pg_trigger"."oid")
FROM "pg_catalog"."pg_trigger"
INNER JOIN "pg_catalog"."pg_class" AS "trg_cls" ON "pg_trigger"."tgrelid" = "trg_cls"."oid"
INNER JOIN "pg_catalog"."pg_proc" ON "pg_trigger"."tgfoid" = "pg_proc"."oid"
WHERE "pg_trigger"."tgrelid" = ANY($1) AND "pg_trigger"."tgisinternal" = $2
ORDER BY "trg_cls"."relname" ASC, "pg_trigger"."tgname" ASC;
SELECT
  "conrelid",
  "conname",
  "contype",
  "confupdtype",
  "condeferrable",
  pg_catalog.pg_get_constraintdef("oid")
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1)
ORDER BY "conname" ASC;
-- → 6 rows
SELECT "polrelid", "polname"
FROM "pg_catalog"."pg_policy"
WHERE "polrelid" = ANY($1)
ORDER BY "polname" ASC;
SELECT "refobjid", "refobjsubid"
FROM "pg_catalog"."pg_depend"
WHERE "refobjid" = ANY($1) AND "deptype" = $2 AND "refobjsubid" > $3;
-- → 8 rows
SELECT
  "attrelid",
  "attnum",
  "attname",
  "attndims"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3;
-- → 5 rows

-- ── round trip 5 ──
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC;
-- → 1 row

-- ── round trip 6 · 7 statements pipelined ──
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC;
-- → 5 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1);
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC;
-- → 6 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC;
-- → 1 row
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1);
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4));
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC;
-- → 3 rows

-- ── round trip 7 · 4 statements pipelined ──
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relkind",
  "pg_class"."relispartition"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1
ORDER BY "pg_class"."relname" ASC;
-- → 4 rows
SELECT "pg_type"."oid", "pg_type"."typname", "pg_type"."typtype"
FROM "pg_catalog"."pg_type"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_type"."typnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_type"."typtype" = ANY($2)
ORDER BY "pg_type"."typname" ASC;
-- → 1 row
SELECT
  "pg_proc"."oid",
  "pg_proc"."proname",
  "pg_proc"."prokind",
  "pg_proc"."prosrc"
FROM "pg_catalog"."pg_proc"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_proc"."pronamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1
ORDER BY "pg_proc"."proname" ASC;
SELECT "pg_extension"."extname"
FROM "pg_catalog"."pg_extension"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_extension"."extnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1
ORDER BY "pg_extension"."extname" ASC;

-- ── round trip 8 · 6 statements pipelined ──
SELECT "pg_inherits"."inhrelid", "parent_cls"."relname"
FROM "pg_catalog"."pg_inherits"
INNER JOIN "pg_catalog"."pg_class" AS "parent_cls" ON "pg_inherits"."inhparent" = "parent_cls"."oid"
WHERE "pg_inherits"."inhrelid" = ANY($1);
SELECT
  "trg_cls"."relname",
  "pg_trigger"."tgname",
  "pg_proc"."proname",
  pg_catalog.pg_get_triggerdef("pg_trigger"."oid")
FROM "pg_catalog"."pg_trigger"
INNER JOIN "pg_catalog"."pg_class" AS "trg_cls" ON "pg_trigger"."tgrelid" = "trg_cls"."oid"
INNER JOIN "pg_catalog"."pg_proc" ON "pg_trigger"."tgfoid" = "pg_proc"."oid"
WHERE "pg_trigger"."tgrelid" = ANY($1) AND "pg_trigger"."tgisinternal" = $2
ORDER BY "trg_cls"."relname" ASC, "pg_trigger"."tgname" ASC;
SELECT
  "conrelid",
  "conname",
  "contype",
  "confupdtype",
  "condeferrable",
  pg_catalog.pg_get_constraintdef("oid")
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1)
ORDER BY "conname" ASC;
-- → 6 rows
SELECT "polrelid", "polname"
FROM "pg_catalog"."pg_policy"
WHERE "polrelid" = ANY($1)
ORDER BY "polname" ASC;
SELECT "refobjid", "refobjsubid"
FROM "pg_catalog"."pg_depend"
WHERE "refobjid" = ANY($1) AND "deptype" = $2 AND "refobjsubid" > $3;
-- → 8 rows
SELECT
  "attrelid",
  "attnum",
  "attname",
  "attndims"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3;
-- → 5 rows

-- ── round trip 9 ──
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC;
-- → 1 row

-- ── round trip 10 · 7 statements pipelined ──
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC;
-- → 5 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1);
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC;
-- → 6 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC;
-- → 1 row
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1);
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4));
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC;
-- → 3 rows

-- … 94 more statements in examples/__wire__/assimilating_legacy_hostel.sql
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Audited and scaffolded a live schema with `audit_schema()` and `scaffold_from_db(mode=pgm.enums.ScaffoldMode.ASSIMILATE, assimilate_enums=True)`
> - [x] Hardened the assimilated table online with `CONCURRENTLY` + `NOT VALID` + `VALIDATE CONSTRAINT`
> - [x] Deduplicated latest stays per guest in **1 RTT** with PostgreSQL `SELECT DISTINCT ON`
> - [x] Inspected structured `PostgresError` fields (`sqlstate`, `table_name`, `constraint_name`) on `CheckViolationError`

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/docs/test_field_notes_assimilation.py`](../../tests/integration/docs/test_field_notes_assimilation.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 3 · Nested Hydration & Graphs](field_notes_nested_hydration.md) | [5 · Wire Hydration & JSON Modes →](field_notes_wire_and_json.md) |
<!-- /dorm:nav -->
