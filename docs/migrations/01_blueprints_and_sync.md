# Chapter 1 — Opening the Blueprints

<!-- dorm:hero -->
**Renovations · Act I · Chapter 1** · 🕛 Year 2 · Spring · 08:30 · ⏱ 12 min read · 🥜🥜◌◌◌

`baseline_schema()` · `plan_migration()` · `sync_schema()` · `check_drift()` · `PgClass / _pgdorm`

▶ Run it yourself: [`examples/mig_blueprints_and_sync.py`](../../examples/mig_blueprints_and_sync.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=office -->
> *Year 2 · Spring, 08:30. Maya spreads the Lisbon blueprints across the desk. The hostel launched with `create_all()`, and now Management wants a `quiet_hours` flag, longer `code` labels, a new `city_tax` default, and a `maintenance_note` log — before changing its mind about `quiet_hours` an hour later.*
>
> **🐼 Panda (smug):** Easy! Let's copy-paste a YAML schema file into Confluence and diff it by hand before running `psql`!
>
> **🦀 Ferris (worried):** A YAML file lies the moment someone touches production. PostgreSQL already owns the truth in `pg_catalog` — edit your `models.py` in place, run `pgdorm plan`, and let `pgdorm sync` apply the diff safely.
>
> **👩‍💻 Maya (happy):** Wait — I just edit `Dormitory` in Git like normal code, and `pgdorm` blocks destructive column drops until I opt in?

## The mission

Real projects keep **one** `models.py` — you never duplicate classes into `V1` / `V2` namespaces. You edit your `pg.Table` class in place, review the compiled plan with `pgdorm plan`, and apply it with `pgdorm sync`. Using the `pgdorm` CLI and its programmatic `pgdorm.migrate` (`pgm`) API, Maya will:

1. walk through the everyday schema loop — **add a column**, **update a column**, and **delete a column** (seeing `UnsafeMigrationError` block drops until `--allow-destructive` / `allow_destructive=True`),
2. adopt an existing `create_all()` schema cleanly via `pgdorm baseline` (`pgm.baseline_schema()`),
3. query PostgreSQL's live `pg_catalog` via typed read-only ORM models (`pgm.PgClass`, `pgm.PgNamespace`) and inspect the self-hosted `_pgdorm` ledger (`pgdorm migration history` / `pgm.migration_history()`),
4. catch an out-of-band table change with `pgdorm drift` (`pgm.check_drift()` / `pgm.DriftError`), then isolate it with `--ignore-table` or reconcile it explicitly with `--allow-drift`.

> [!WARNING]
> **🐼 The Panda's plan**
>
> Maintain a hand-edited schema spreadsheet alongside production, run ad-hoc `ALTER TABLE` scripts in `psql`, and find out six months later that staging and Lisbon drifted apart.

## 1. Configure once, edit `models.py` in place

Point `pyproject.toml` at your `MigrationApp` once so every `pgdorm` CLI command knows where your models and database live:

```toml title="pyproject.toml"
[tool.pgdorm]
app = "myapp.db:APP"
dsn = "postgresql://postgres@localhost:5432/myapp"
```

From that point on, your normal loop is simply: edit a model in `models.py`, run `pgdorm plan`, then run `pgdorm sync --title "..."`. Here is the starting `Dormitory` model from the Dormitory schema:

<!-- dorm:schema Dormitory -->
```python title="examples/schema/ · Dormitory"
class Dormitory(CoreTable):
    dormitory_id: Col[int] = pg.pk()
    region_id: Col[int | None] = pg.fk(Region, on_delete=pg.enums.OnDelete.SET_NULL, default=None)
    code: Col[Code] = pg.col(unique=True)
    name: Col[str]
    city: Col[str]
    country: Col[Country]
    timezone: Col[str]
    check_in: Col[time] = pg.col(default=time(15, 0))
    check_out: Col[time] = pg.col(default=time(11, 0))
    city_tax: Col[Money] = pg.col(default=Decimal("2.50"))
    opened_on: Col[date]
```
<!-- /dorm:schema -->

> [!NOTE]
> **About the runnable script for this chapter:** In a real codebase you edit `Dormitory` in place in Git and run the CLI. Because this chapter's script runs all six steps end-to-end inside a single Python file, it keeps each step's `Dormitory` snapshot in memory (`BASE_TABLES`, `AFTER_ADD`, `AFTER_UPDATE`, `AFTER_DROP`) and calls the underlying `pgm.*` functions directly — the exact programmatic API you also use in tests and custom runners.

## 2. Everyday edits: add, update, and delete a column

### 2a. Add a column (and a new table)

Edit `Dormitory` in place to add `quiet_hours`, and add a new `MaintenanceNote` table:

<!-- dorm:schema-diff mig_blueprints_and_sync#AfterAdd.Dormitory -->
```diff title="models.py · Dormitory"
-class Dormitory(CoreTable):
-    dormitory_id: Col[int] = pg.pk()
-    region_id: Col[int | None] = pg.fk(Region, on_delete=pg.enums.OnDelete.SET_NULL, default=None)
+class Dormitory(pg.Table, schema="core"):
+    dormitory_id: Col[int] = pg.pk(default=pg.identity())
+    region_id: Col[int | None] = pg.fk(
+        Region, default=None, on_delete=pg.enums.OnDelete.SET_NULL
+    )
     code: Col[Code] = pg.col(unique=True)
     name: Col[str]
     ...
     city_tax: Col[Money] = pg.col(default=Decimal("2.50"))
     opened_on: Col[date]
+    quiet_hours: Col[bool] = pg.col(default=True)
```
<!-- /dorm:schema-diff -->

<!-- dorm:code mig_blueprints_and_sync#MaintenanceNote -->
```python title="examples/mig_blueprints_and_sync.py · MaintenanceNote"
class MaintenanceNote(pg.Table, schema="ops"):
    maintenance_note_id: pg.Col[int] = pg.pk(default=pg.identity())
    room_id: pg.Col[int] = pg.fk(Room, on_delete=pg.enums.OnDelete.CASCADE)
    summary: pg.Col[str] = pg.col()
```
<!-- /dorm:code -->

Preview the plan and sync it with the CLI:

```bash
pgdorm plan
pgdorm sync --title "add_quiet_hours"
```

Programmatic / test API (live-verified):

<!-- dorm:code mig_blueprints_and_sync#add_column_and_table -->
```python title="examples/mig_blueprints_and_sync.py · add_column_and_table" hl_lines="5 14"
async def add_column_and_table(pool: pg.Pool) -> None:
    # Dry-run plan (`pgdorm plan`), then apply (`pgdorm sync --title "add_quiet_hours"`).
    plan = await pgm.plan_migration(pool, AFTER_ADD, title="add_quiet_hours")
    print(f"add plan: ops={[op.op_kind for op in plan.ops]} hazards={len(plan.hazards)}")
    # => add plan: ops=['create_table', 'add_column'] hazards=0

    rec = await pgm.sync_schema(pool, AFTER_ADD, title="add_quiet_hours")
    assert rec is not None
    # Golden rule: immediate re-plan is empty and sync_schema returns None.
    replan = await pgm.plan_migration(pool, AFTER_ADD)
    noop = await pgm.sync_schema(pool, AFTER_ADD, title="noop_check")
    is_idem = replan.is_empty and noop is None
    print(f"synced={rec.slug} parent={rec.parent_version} idempotent={is_idem}")
    # => synced=<UTC_VER>_add_quiet_hours parent=<UTC_VER> idempotent=True
```
<!-- /dorm:code -->

> [!TIP]
> **🦀 Ferris' basement: the golden rule of schema diffing**
>
> Immediately after `pgdorm sync` (`sync_schema()`) finishes, `pgdorm plan` (`plan_migration()`) MUST return `is_empty=True` and a second sync MUST be a no-op (`None`). If a planner ever emits a diff against the schema it just applied, you can't trust it in CI or production.

### 2b. Update a column (metadata-only widening & default change)

Next, Management decides hostel codes can exceed 8 characters (`Code` / `VARCHAR(8)` → `str` / `TEXT`) and raises the default `city_tax` to `3.00`. Both edits are **metadata-only** in PostgreSQL (zero table rewrite, zero hazards):

<!-- dorm:schema-diff mig_blueprints_and_sync#AfterAdd.Dormitory mig_blueprints_and_sync#AfterUpdate.Dormitory -->
```diff title="models.py · Dormitory"
 class Dormitory(pg.Table, schema="core"):
     ...
         Region, default=None, on_delete=pg.enums.OnDelete.SET_NULL
     )
-    code: Col[Code] = pg.col(unique=True)
+    code: Col[str] = pg.col(unique=True)
     name: Col[str]
     city: Col[str]
     ...
     check_in: Col[time] = pg.col(default=time(15, 0))
     check_out: Col[time] = pg.col(default=time(11, 0))
-    city_tax: Col[Money] = pg.col(default=Decimal("2.50"))
+    city_tax: Col[Money] = pg.col(default=Decimal("3.00"))
     opened_on: Col[date]
     quiet_hours: Col[bool] = pg.col(default=True)
```
<!-- /dorm:schema-diff -->

```bash
pgdorm plan
pgdorm sync --title "widen_code_and_tax"
```

Programmatic / test API:

<!-- dorm:code mig_blueprints_and_sync#update_columns -->
```python title="examples/mig_blueprints_and_sync.py · update_columns" hl_lines="5 10"
async def update_columns(pool: pg.Pool) -> None:
    # Widen VARCHAR(8) -> TEXT and update city_tax default (both metadata-only in PostgreSQL).
    plan = await pgm.plan_migration(pool, AFTER_UPDATE, title="widen_code_and_tax")
    print(f"update plan: ops={[op.op_kind for op in plan.ops]} hazards={len(plan.hazards)}")
    # => update plan: ops=['alter_column_type', 'set_column_default'] hazards=0

    rec = await pgm.sync_schema(pool, AFTER_UPDATE, title="widen_code_and_tax")
    assert rec is not None
    print(f"updated={rec.slug}")
    # => updated=<UTC_VER>_widen_code_and_tax
```
<!-- /dorm:code -->

### 2c. Delete a column (destructive guardrail)

An hour later, Management scraps `quiet_hours`. Remove the line from `Dormitory`:

<!-- dorm:schema-diff mig_blueprints_and_sync#AfterUpdate.Dormitory mig_blueprints_and_sync#AfterDrop.Dormitory -->
```diff title="models.py · Dormitory"
 class Dormitory(pg.Table, schema="core"):
     ...
     city_tax: Col[Money] = pg.col(default=Decimal("3.00"))
     opened_on: Col[date]
-    quiet_hours: Col[bool] = pg.col(default=True)
```
<!-- /dorm:schema-diff -->

Deleting a column destroys data, so `pgdorm` flags it as `DESTRUCTIVE` and refuses to execute until you explicitly opt in:

```bash
pgdorm plan                                                # reports drop_column [DESTRUCTIVE]
pgdorm sync --title "drop_quiet_hours"                     # blocked (UnsafeMigrationError)
pgdorm sync --title "drop_quiet_hours" --allow-destructive # applies explicitly
```

Programmatic / test API:

<!-- dorm:code mig_blueprints_and_sync#delete_column -->
```python title="examples/mig_blueprints_and_sync.py · delete_column" hl_lines="6 12 17"
async def delete_column(pool: pg.Pool) -> None:
    # Removing a column fails closed until you pass --allow-destructive / allow_destructive=True.
    plan = await pgm.plan_migration(pool, AFTER_DROP, title="drop_quiet_hours")
    levels = [h.level.name for h in plan.hazards]
    print(f"drop plan: ops={[op.op_kind for op in plan.ops]} hazards={levels}")
    # => drop plan: ops=['drop_column'] hazards=['DESTRUCTIVE']

    try:
        await pgm.sync_schema(pool, AFTER_DROP, title="drop_quiet_hours")
    except pgm.UnsafeMigrationError as exc:
        print(f"blocked drop: {exc.hazards[0].code}")
        # => blocked drop: drop_column

    rec = await pgm.sync_schema(pool, AFTER_DROP, title="drop_quiet_hours", allow_destructive=True)
    assert rec is not None
    print(f"dropped={rec.slug}")
    # => dropped=<UTC_VER>_drop_quiet_hours
```
<!-- /dorm:code -->

## 3. Adopting an existing schema, `pg_catalog`, and the `_pgdorm` ledger

Apps often start with `pool.create_all()` during prototyping and later graduate to tracked migrations. `pgdorm baseline` (`pgm.baseline_schema()`) adopts those existing tables into `_pgdorm.migration` **without** re-executing `CREATE TABLE`, stamping an automatic UTC version (`YYYYMMDD_<6-char base-26 ms>`) and recording the canonical live catalog snapshot:

```bash
pgdorm baseline --title "adopt_existing"
pgdorm migration history
```

Programmatic / test API (baseline adoption + typed `pg_catalog` & `_pgdorm` inspection):

<!-- dorm:code mig_blueprints_and_sync#adopt_existing_schema -->
```python title="examples/mig_blueprints_and_sync.py · adopt_existing_schema" hl_lines="26"
async def adopt_existing_schema(pool: pg.Pool) -> None:
    # Existing app created its tables with pool.create_all() before turning on migrations.
    await pool.create_all(*BASE_TABLES)
    await pool.execute(
        pg.insert(Dormitory).values(
            Dormitory(
                code="LIS-01",
                name="Tagus House",
                city="Lisbon",
                country="PT",
                timezone="Europe/Lisbon",
                opened_on=date(2024, 5, 1),
            )
        )
    )
    # Adopt existing tables into _pgdorm without re-running DDL (`pgdorm baseline`).
    base = await pgm.baseline_schema(pool, BASE_TABLES, title="adopt_existing")
    (schema_name,) = await pool.one(pg.select_expr(pg.func("current_schema")))
    assert isinstance(schema_name, str)
    live = await pgm.introspect_schema(pool, schema_name)
    canon = await pgm.canonicalize_snapshot_with_pg(
        pool, pgm.snapshot_from_tables(*BASE_TABLES, schema=schema_name)
    )
    diff_ops = pgm.diff_snapshots(live, canon)
    print(f"baseline={base.slug} mode={base.migration_mode_type_id.name} diff_ops={len(diff_ops)}")
    # => baseline=<UTC_VER>_adopt_existing mode=BASELINE diff_ops=7
```
<!-- /dorm:code -->

<!-- dorm:code mig_blueprints_and_sync#inspect_catalog_and_ledger -->
```python title="examples/mig_blueprints_and_sync.py · inspect_catalog_and_ledger" hl_lines="13 20 22"
async def inspect_catalog_and_ledger(pool: pg.Pool) -> None:
    # Read PostgreSQL's own pg_catalog with typed ORM models on a ReadPool (zero raw SQL!).
    (schema_name,) = await pool.one(pg.select_expr(pg.func("current_schema")))
    assert isinstance(schema_name, str)
    ro = pool.read_only()
    rel_rows = await ro.all(
        pg.select(pgm.PgClass)
        .join(pgm.PgNamespace)
        .where((pgm.PgNamespace.nspname == schema_name) & (pgm.PgClass.relkind == "r"))
        .order_by(pgm.PgClass.relname.asc())
    )
    print(f"catalog tables: {[r.relname for r in rel_rows]}")
    # => catalog tables: []

    # Inspect the self-hosted _pgdorm ledger (`pgdorm migration history`).
    history = await pgm.migration_history(pool)
    steps = await pgm.migration_steps(pool, migration_id=history[-1].migration_id)
    events = await pgm.migration_events(pool, migration_id=history[-1].migration_id)
    print(f"history: {[h.title for h in history]}")
    # => history: ['adopt_existing', 'add_quiet_hours', 'widen_code_and_tax', 'drop_quiet_hours']
    print(f"last migration steps: {[s.op_kind for s in steps]} ({len(events)} events)")
    # => last migration steps: ['drop_column'] (3 events)
```
<!-- /dorm:code -->

**What just happened**

- `pgm.baseline_schema()` bootstrapped the self-hosted `_pgdorm` ledger (`migration`, `migration_step`, `migration_event`, plus five `TypeTable` lookups) and recorded an automatic UTC-indexed revision with `mode=BASELINE`.
- `pgm.canonicalize_snapshot_with_pg()` normalized default/check expressions through PostgreSQL's own parser so `pgm.diff_snapshots(live, canon)` compares canonical PostgreSQL definitions rather than raw text.
- `pool.read_only()` queried `pg_catalog.pg_class` joined to `pg_catalog.pg_namespace` using typed `pgdorm` models — zero raw SQL strings, hydrated straight into slotted `PgClass` instances.

## 4. Three-way drift detection (`pgdorm drift`, `--ignore-table`, `--allow-drift`)

`pgdorm drift` (`pgm.check_drift()`) compares three sources of truth: the last recorded `_pgdorm.migration` snapshot, live `pg_catalog`, and your Python tables. If someone creates or alters a table out-of-band behind the ledger's back, `pgdorm drift` exits with code `2` and `pgdorm sync` halts with `pgm.DriftError` until you either ignore that table or reconcile explicitly:

```bash
pgdorm drift                                                           # exit 2: scratch_temp_log
pgdorm drift --ignore-table scratch_temp_log                           # exit 0: isolated
pgdorm sync --title "drop_scratch" --allow-drift --allow-destructive   # reconciled
```

Programmatic / test API:

<!-- dorm:code mig_blueprints_and_sync#detect_and_resolve_drift -->
```python title="examples/mig_blueprints_and_sync.py · detect_and_resolve_drift" hl_lines="8 15 22 35"
async def detect_and_resolve_drift(pool: pg.Pool) -> None:
    # Someone creates an out-of-band table directly in the schema behind the ledger's back!
    await pool.create_all(ScratchTempLog)

    report = await pgm.check_drift(pool, tables=AFTER_DROP)
    items = [(d.kind, d.table) for d in report.items]
    print(f"drift: in_sync={report.in_sync} items={items}")
    # => drift: in_sync=False items=[('create_table', 'scratch_temp_log')]

    # sync_schema refuses to overwrite a drifted schema unless you ignore it or pass allow_drift.
    try:
        await pgm.sync_schema(pool, AFTER_DROP, title="blocked_by_drift")
    except pgm.DriftError as exc:
        print(f"blocked by DriftError: {len(exc.report.items)} item(s)")
        # => blocked by DriftError: 1 item(s)

    # Option 1: isolate unmanaged/external tables with ignore_tables.
    ignored_report = await pgm.check_drift(
        pool, tables=AFTER_DROP, ignore_tables=frozenset({"scratch_temp_log"})
    )
    print(f"with ignore_tables: in_sync={ignored_report.in_sync}")
    # => with ignore_tables: in_sync=True

    # Option 2: reconcile explicitly with allow_drift=True + allow_destructive=True.
    cleaned = await pgm.sync_schema(
        pool,
        AFTER_DROP,
        title="drop_scratch",
        allow_drift=True,
        allow_destructive=True,
    )
    assert cleaned is not None
    final = await pgm.check_drift(pool, tables=AFTER_DROP)
    print(f"reconciled={cleaned.slug} in_sync={final.in_sync}")
    # => reconciled=<UTC_VER>_drop_scratch in_sync=True
```
<!-- /dorm:code -->

## What PostgreSQL actually received

<!-- dorm:wire mig_blueprints_and_sync -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 463 statements in 95 round trips (captured live on PostgreSQL)</summary>

```sql
-- ⚙ schema setup (create_all): 13 statements omitted · full transcript in examples/__wire__/mig_blueprints_and_sync.sql

-- ── round trip 1 ──
INSERT INTO core.dormitory (region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10);
-- → 1 affected

-- ── round trip 2 ──
SELECT migration_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, ops_json, schema_snapshot, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
FROM _pgdorm.migration
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_id ASC;

-- ── round trip 3 · 6 statements pipelined ──
SELECT nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1)
ORDER BY nspname ASC;
-- → 2 rows
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_namespace.nspname ASC, pg_class.relname ASC;
-- → 4 rows
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relkind, pg_catalog.pg_get_viewdef(pg_class.oid)
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2)
ORDER BY pg_namespace.nspname ASC, pg_class.relname ASC;
SELECT pg_namespace.nspname, pg_proc.proname, pg_catalog.pg_get_function_identity_arguments(pg_proc.oid), pg_catalog.pg_get_functiondef(pg_proc.oid)
FROM pg_catalog.pg_proc
JOIN pg_catalog.pg_namespace ON pg_proc.pronamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_proc.prokind = ANY($2) AND NOT EXISTS (
  SELECT 1
  FROM pg_catalog.pg_depend AS ext_proc_dep
  WHERE ext_proc_dep.objid = pg_proc.oid AND ext_proc_dep.deptype = $3
)
ORDER BY pg_namespace.nspname ASC, pg_proc.proname ASC, pg_proc.oid ASC;
SELECT objid, refobjid
FROM pg_catalog.pg_depend
WHERE deptype = $1;
-- → 348 rows
SELECT oid, extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 4 rows

-- ── round trip 4 · 11 statements pipelined ──
SELECT attrelid, attnum, attname, pg_catalog.format_type(atttypid, atttypmod), attnotnull, attidentity, attgenerated, atttypid, attndims, pg_catalog.col_description(attrelid, attnum)
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC;
-- → 26 rows
SELECT oid, pg_catalog.obj_description(oid, $1)
FROM pg_catalog.pg_class
WHERE oid = ANY($2);
-- → 4 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1);
-- → 3 rows
SELECT conrelid, conname, contype, convalidated, conkey, confrelid, confkey, confdeltype, confdelsetcols, conindid, pg_catalog.pg_get_constraintdef(oid), condeferrable, condeferred, conenforced
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC;
-- → 38 rows
SELECT pg_index.indrelid, pg_index.indexrelid, idx_cls.relname, pg_index.indkey, pg_index.indnatts, pg_index.indnkeyatts, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid), pg_am.amname, pg_catalog.pg_get_indexdef(pg_index.indexrelid), pg_index.indoption, pg_index.indnullsnotdistinct
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS idx_cls ON pg_index.indexrelid = idx_cls.oid
JOIN pg_catalog.pg_am ON idx_cls.relam = pg_am.oid
WHERE pg_index.indrelid = ANY($1) AND pg_index.indisprimary = $2
ORDER BY idx_cls.relname ASC;
-- → 8 rows
SELECT partrelid, partstrat, partattrs
FROM pg_catalog.pg_partitioned_table
WHERE partrelid = ANY($1);
SELECT view_nsp.nspname, view_cls.relname, view_cls.relkind, pg_depend.refobjid, pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3);
SELECT pg_type.oid, pg_namespace.nspname
FROM pg_catalog.pg_type
JOIN pg_catalog.pg_namespace ON pg_type.typnamespace = pg_namespace.oid
WHERE pg_namespace.nspname <> $1;
-- → 192 rows
SELECT polrelid, polname, polcmd, polpermissive, pg_catalog.pg_get_expr(polqual, polrelid), pg_catalog.pg_get_expr(polwithcheck, polrelid), cast(polroles AS BIGINT[])
FROM pg_catalog.pg_policy
WHERE polrelid = ANY($1)
ORDER BY polname ASC;
SELECT tgrelid, tgname, pg_catalog.pg_get_triggerdef(oid)
FROM pg_catalog.pg_trigger
WHERE tgrelid = ANY($1) AND tgisinternal = $2
ORDER BY tgrelid ASC, tgname ASC;
SELECT room_category_type_id, code
FROM core.room_category_type
ORDER BY room_category_type_id ASC;
-- → 4 rows

-- ── round trip 5 · 3 statements pipelined ──
UPDATE _pgdorm.migration
SET
  migration_status_type_id = $1,
  finished_at = $2,
  error_detail = $3
WHERE target_schema = $4 AND migration_status_type_id = $5 AND lease_expires_at < $6;
INSERT INTO _pgdorm.migration (target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, ops_json, schema_snapshot, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, finished_at, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16)
RETURNING migration_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, ops_json, schema_snapshot, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail;
-- → 1 row
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES (currval(pg_get_serial_sequence('_pgdorm.migration', 'migration_id')), $1, $2, $3, $4);
-- → 1 affected

-- ── round trip 6 · 2 statements pipelined ──
UPDATE _pgdorm.migration
SET
  migration_status_type_id = $1,
  schema_snapshot = $2,
  after_snapshot_hash = $3,
  locked_by = $4,
  lease_expires_at = $5,
  finished_at = $6,
  duration_ms = $7
WHERE migration_id = $8
RETURNING migration_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, ops_json, schema_snapshot, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail;
-- → 1 row
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES ($1, $2, $3, $4, $5);
-- → 1 affected

-- ── round trip 7 ──
SELECT current_schema();
-- → 1 row

-- ── round trip 8 · 6 statements pipelined ──
SELECT nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1)
ORDER BY nspname ASC;
-- → 1 row
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_namespace.nspname ASC, pg_class.relname ASC;
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relkind, pg_catalog.pg_get_viewdef(pg_class.oid)
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2)
ORDER BY pg_namespace.nspname ASC, pg_class.relname ASC;
-- → 2 rows
SELECT pg_namespace.nspname, pg_proc.proname, pg_catalog.pg_get_function_identity_arguments(pg_proc.oid), pg_catalog.pg_get_functiondef(pg_proc.oid)
FROM pg_catalog.pg_proc
JOIN pg_catalog.pg_namespace ON pg_proc.pronamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_proc.prokind = ANY($2) AND NOT EXISTS (
  SELECT 1
  FROM pg_catalog.pg_depend AS ext_proc_dep
  WHERE ext_proc_dep.objid = pg_proc.oid AND ext_proc_dep.deptype = $3
)
ORDER BY pg_namespace.nspname ASC, pg_proc.proname ASC, pg_proc.oid ASC;
SELECT objid, refobjid
FROM pg_catalog.pg_depend
WHERE deptype = $1;
-- → 348 rows
SELECT oid, extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 4 rows

-- ── round trip 9 · 6 statements pipelined ──
SELECT nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1)
ORDER BY nspname ASC;
-- → 2 rows
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_namespace.nspname ASC, pg_class.relname ASC;
-- → 4 rows
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relkind, pg_catalog.pg_get_viewdef(pg_class.oid)
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2)
ORDER BY pg_namespace.nspname ASC, pg_class.relname ASC;
SELECT pg_namespace.nspname, pg_proc.proname, pg_catalog.pg_get_function_identity_arguments(pg_proc.oid), pg_catalog.pg_get_functiondef(pg_proc.oid)
FROM pg_catalog.pg_proc
JOIN pg_catalog.pg_namespace ON pg_proc.pronamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_proc.prokind = ANY($2) AND NOT EXISTS (
  SELECT 1
  FROM pg_catalog.pg_depend AS ext_proc_dep
  WHERE ext_proc_dep.objid = pg_proc.oid AND ext_proc_dep.deptype = $3
)
ORDER BY pg_namespace.nspname ASC, pg_proc.proname ASC, pg_proc.oid ASC;
SELECT objid, refobjid
FROM pg_catalog.pg_depend
WHERE deptype = $1;
-- → 348 rows
SELECT oid, extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 4 rows

-- ── round trip 10 · 11 statements pipelined ──
SELECT attrelid, attnum, attname, pg_catalog.format_type(atttypid, atttypmod), attnotnull, attidentity, attgenerated, atttypid, attndims, pg_catalog.col_description(attrelid, attnum)
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC;
-- → 26 rows
SELECT oid, pg_catalog.obj_description(oid, $1)
FROM pg_catalog.pg_class
WHERE oid = ANY($2);
-- → 4 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1);
-- → 3 rows
SELECT conrelid, conname, contype, convalidated, conkey, confrelid, confkey, confdeltype, confdelsetcols, conindid, pg_catalog.pg_get_constraintdef(oid), condeferrable, condeferred, conenforced
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC;
-- → 38 rows
SELECT pg_index.indrelid, pg_index.indexrelid, idx_cls.relname, pg_index.indkey, pg_index.indnatts, pg_index.indnkeyatts, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid), pg_am.amname, pg_catalog.pg_get_indexdef(pg_index.indexrelid), pg_index.indoption, pg_index.indnullsnotdistinct
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS idx_cls ON pg_index.indexrelid = idx_cls.oid
JOIN pg_catalog.pg_am ON idx_cls.relam = pg_am.oid
WHERE pg_index.indrelid = ANY($1) AND pg_index.indisprimary = $2
ORDER BY idx_cls.relname ASC;
-- → 8 rows
SELECT partrelid, partstrat, partattrs
FROM pg_catalog.pg_partitioned_table
WHERE partrelid = ANY($1);
SELECT view_nsp.nspname, view_cls.relname, view_cls.relkind, pg_depend.refobjid, pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3);
SELECT pg_type.oid, pg_namespace.nspname
FROM pg_catalog.pg_type
JOIN pg_catalog.pg_namespace ON pg_type.typnamespace = pg_namespace.oid
WHERE pg_namespace.nspname <> $1;
-- → 192 rows
SELECT polrelid, polname, polcmd, polpermissive, pg_catalog.pg_get_expr(polqual, polrelid), pg_catalog.pg_get_expr(polwithcheck, polrelid), cast(polroles AS BIGINT[])
FROM pg_catalog.pg_policy
WHERE polrelid = ANY($1)
ORDER BY polname ASC;
SELECT tgrelid, tgname, pg_catalog.pg_get_triggerdef(oid)
FROM pg_catalog.pg_trigger
WHERE tgrelid = ANY($1) AND tgisinternal = $2
ORDER BY tgrelid ASC, tgname ASC;
SELECT room_category_type_id, code
FROM core.room_category_type
ORDER BY room_category_type_id ASC;
-- → 4 rows

-- … 415 more statements in examples/__wire__/mig_blueprints_and_sync.sql
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Added a column (`quiet_hours`) and table (`MaintenanceNote`), updated column type/default (`code`, `city_tax`), and dropped a column with the `--allow-destructive` guardrail
> - [x] Adopted an existing `create_all()` schema cleanly with `pgdorm baseline` (`pgm.baseline_schema()`)
> - [x] Queried `pg_catalog` via typed read-only `PgClass` / `PgNamespace` models and audited `_pgdorm` via `pgdorm migration history`
> - [x] Caught out-of-band DDL with `pgdorm drift` (`DriftError`) and resolved via `--ignore-table` and `--allow-drift`

> [!TIP]
> **🧪 Try it yourself**
>
> Add a `floor_count: pg.Col[int] = pg.col(default=3)` column to `AfterAdd.Dormitory` in the example script and re-run it — watch `plan_migration()` detect the new column and `sync_schema()` apply it idempotently in a single metadata-only `ALTER TABLE`.

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/migrations/test_sync_lifecycle.py`](../../tests/integration/migrations/test_sync_lifecycle.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

> [!NOTE]
> **📝 Sticky note from Management**
>
> *"Great blueprints, Maya! Now add a unique constraint, a check constraint, and a virtual generated column to `Room` during peak afternoon check-in — WITHOUT freezing the lobby!"*

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 0 · The Internship](00_internship.md) | [Chapter 2 · Knocking Down Walls Safely →](02_online_ddl_and_hazards.md) |
<!-- /dorm:nav -->
