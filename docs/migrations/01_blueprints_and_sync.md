# Chapter 1 — Opening the Blueprints

<!-- dorm:hero -->
**Renovations · Act I · Chapter 1** · 🕛 Year 2 · Spring · 08:30 · ⏱ 12 min read · 🥜🥜◌◌◌

`baseline_schema()` · `plan_migration()` · `sync_schema()` · `check_drift()` · `PgClass / _pgdm`

▶ Run it yourself: [`examples/mig_blueprints_and_sync.py`](../../examples/mig_blueprints_and_sync.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=office -->
> *Year 2 · Spring, 08:30. Maya spreads the Lisbon blueprints across the desk. The hostel launched with `create_all()`, and now Management wants a `quiet_hours` flag, longer `code` labels, a new `city_tax` default, and a `maintenance_note` log — before changing its mind about `quiet_hours` an hour later.*
>
> **🦒 Gerald (smug):** Easy! Let's copy-paste a YAML schema file into Confluence and diff it by hand before running `psql`!
>
> **🦛 Otis (worried):** A YAML file lies the moment someone touches production. PostgreSQL already owns the truth in `pg_catalog` — edit your `models.py` in place, run `pgdorm plan`, and let `pgdorm sync` apply the diff safely.
>
> **👩‍💻 Maya (happy):** Wait — I just edit `Dormitory` in Git like normal code, and `pgdorm` blocks destructive column drops until I opt in?

## The mission

Real projects keep **one** `models.py` — you never duplicate classes into `V1` / `V2` namespaces. You edit your `pgd.Table` class in place, review the compiled plan with `pgdorm plan`, and apply it with `pgdorm sync`. Using the `pgdorm` CLI and its programmatic `pgdorm.migrate` (`pgm`) API, Maya will:

1. walk through the everyday schema loop — **add a column**, **update a column**, and **delete a column** (seeing `UnsafeMigrationError` block drops until `--allow-destructive` / `pgdm.MigrationPolicy(allow_destructive=True)`),
2. adopt an existing `create_all()` schema cleanly via `pgdorm baseline` (`pgdm.baseline_schema()`),
3. query PostgreSQL's live `pg_catalog` via typed read-only ORM models (`pgdm.PgClass`, `pgdm.PgNamespace`) and inspect the self-hosted `_pgdm` ledger (`pgdorm migration history` / `pgdm.migration_history()`),
4. catch an out-of-band table change with `pgdorm drift` (`pgdm.check_drift()` / `pgdm.DriftError`), then isolate it with `--ignore-table` or reconcile it explicitly with `--allow-drift`.

> [!WARNING]
> **🦒 Gerald's plan**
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
<!-- /dorm:schema -->

> [!NOTE]
> **About the runnable script:** Because this chapter's script runs all six steps end-to-end inside one Python file, it keeps each step's `Dormitory` snapshot in memory (`BASE_TABLES`, `AFTER_ADD`, `AFTER_UPDATE`, `AFTER_DROP`) and calls the underlying `pgdm.*` functions directly.

## 2. Everyday edits: add, update, and delete a column

### 2a. Add a column (and a new table)

Edit `Dormitory` in place to add `quiet_hours`, and add a new `MaintenanceNote` table:

<!-- dorm:schema-diff mig_blueprints_and_sync#AfterAdd.Dormitory -->
```diff title="models.py · Dormitory"
-class Dormitory(CoreTable):
+class Dormitory(pgd.Table, schema="core"):
     dormitory_id: Col[int] = pgd.pk()
-    region_id: Col[int | None] = pgd.fk(Region, on_delete=pgd.enums.OnDelete.SET_NULL, default=None)
+    region_id: Col[int | None] = pgd.fk(
+        Region, default=None, on_delete=pgd.enums.OnDelete.SET_NULL
+    )
     code: Col[Code] = pgd.col(unique=True)
     name: Col[str]
     ...
     city_tax: Col[Money] = pgd.col(default=Decimal("2.50"))
     opened_on: Col[date]
+    quiet_hours: Col[bool] = pgd.col(default=True)
```
<!-- /dorm:schema-diff -->

<!-- dorm:code mig_blueprints_and_sync#MaintenanceNote -->
```python title="examples/mig_blueprints_and_sync.py · MaintenanceNote"
class MaintenanceNote(pgd.Table, schema="ops"):
    maintenance_note_id: pgd.Col[int] = pgd.pk()
    room_id: pgd.Col[int] = pgd.fk(Room, on_delete=pgd.enums.OnDelete.CASCADE)
    summary: pgd.Col[str] = pgd.col()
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
async def add_column_and_table(pool: pgd.Pool) -> None:
    # Dry-run plan (`pgdorm plan`), then apply (`pgdorm sync --title "add_quiet_hours"`).
    plan = await pgdm.plan_migration(pool, AFTER_ADD, title="add_quiet_hours")
    print(f"add plan: ops={[op.op_kind for op in plan.ops]} hazards={len(plan.hazards)}")
    # => add plan: ops=['add_column', 'create_table'] hazards=0

    rec = await pgdm.sync_schema(pool, AFTER_ADD, title="add_quiet_hours")
    assert rec is not None
    # Golden rule: immediate re-plan is empty and sync_schema returns None.
    replan = await pgdm.plan_migration(pool, AFTER_ADD)
    noop = await pgdm.sync_schema(pool, AFTER_ADD, title="noop_check")
    is_idem = replan.is_empty and noop is None
    print(f"synced={rec.slug} parent={rec.parent_version} idempotent={is_idem}")
    # => synced=<UTC_VER>_add_quiet_hours parent=<UTC_VER> idempotent=True
```
<!-- /dorm:code -->

> [!TIP]
> **🦛 Otis's basement: the golden rule of schema diffing**
>
> Immediately after `pgdorm sync` (`sync_schema()`) finishes, `pgdorm plan` (`plan_migration()`) MUST return `is_empty=True` and a second sync MUST be a no-op (`None`). If a planner ever emits a diff against the schema it just applied, you can't trust it in CI or production.

### 2b. Update a column (metadata-only widening & default change)

Next, Management decides hostel codes can exceed 8 characters (`Code` / `VARCHAR(8)` → `str` / `TEXT`) and raises the default `city_tax` to `3.00`. Both edits are **metadata-only** in PostgreSQL (zero table rewrite, zero hazards):

<!-- dorm:schema-diff mig_blueprints_and_sync#AfterAdd.Dormitory mig_blueprints_and_sync#AfterUpdate.Dormitory -->
```diff title="models.py · Dormitory"
 class Dormitory(pgd.Table, schema="core"):
     ...
         Region, default=None, on_delete=pgd.enums.OnDelete.SET_NULL
     )
-    code: Col[Code] = pgd.col(unique=True)
+    code: Col[str] = pgd.col(unique=True)
     name: Col[str]
     city: Col[str]
     ...
     check_in: Col[time] = pgd.col(default=time(15, 0))
     check_out: Col[time] = pgd.col(default=time(11, 0))
-    city_tax: Col[Money] = pgd.col(default=Decimal("2.50"))
+    city_tax: Col[Money] = pgd.col(default=Decimal("3.00"))
     opened_on: Col[date]
     quiet_hours: Col[bool] = pgd.col(default=True)
```
<!-- /dorm:schema-diff -->

```bash
pgdorm plan
pgdorm sync --title "widen_code_and_tax"
```

Programmatic / test API:

<!-- dorm:code mig_blueprints_and_sync#update_columns -->
```python title="examples/mig_blueprints_and_sync.py · update_columns" hl_lines="5 10"
async def update_columns(pool: pgd.Pool) -> None:
    # Widen VARCHAR(8) -> TEXT and update city_tax default (both metadata-only in PostgreSQL).
    plan = await pgdm.plan_migration(pool, AFTER_UPDATE, title="widen_code_and_tax")
    print(f"update plan: ops={[op.op_kind for op in plan.ops]} hazards={len(plan.hazards)}")
    # => update plan: ops=['alter_column_type', 'set_column_default'] hazards=0

    rec = await pgdm.sync_schema(pool, AFTER_UPDATE, title="widen_code_and_tax")
    assert rec is not None
    print(f"updated={rec.slug}")
    # => updated=<UTC_VER>_widen_code_and_tax
```
<!-- /dorm:code -->

### 2c. Delete a column (destructive guardrail)

An hour later, Management scraps `quiet_hours`. Remove the line from `Dormitory`:

<!-- dorm:schema-diff mig_blueprints_and_sync#AfterUpdate.Dormitory mig_blueprints_and_sync#AfterDrop.Dormitory -->
```diff title="models.py · Dormitory"
 class Dormitory(pgd.Table, schema="core"):
     ...
     city_tax: Col[Money] = pgd.col(default=Decimal("3.00"))
     opened_on: Col[date]
-    quiet_hours: Col[bool] = pgd.col(default=True)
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
```python title="examples/mig_blueprints_and_sync.py · delete_column" hl_lines="6 12 22"
async def delete_column(pool: pgd.Pool) -> None:
    # Removing a column fails closed until you pass MigrationPolicy(allow_destructive=True).
    plan = await pgdm.plan_migration(pool, AFTER_DROP, title="drop_quiet_hours")
    levels = [h.level.name for h in plan.hazards]
    print(f"drop plan: ops={[op.op_kind for op in plan.ops]} hazards={levels}")
    # => drop plan: ops=['drop_column'] hazards=['DESTRUCTIVE']

    try:
        await pgdm.sync_schema(pool, AFTER_DROP, title="drop_quiet_hours")
    except pgdm.UnsafeMigrationError as exc:
        print(f"blocked drop: {exc.hazards[0].code}")
        # => blocked drop: drop_column

    rec = await pgdm.sync_schema(
        pool,
        AFTER_DROP,
        title="drop_quiet_hours",
        policy=pgdm.MigrationPolicy(allow_destructive=True),
    )
    assert rec is not None
    print(f"dropped={rec.slug}")
    # => dropped=<UTC_VER>_drop_quiet_hours
```
<!-- /dorm:code -->

## 3. Adopting an existing schema, `pg_catalog`, and the `_pgdm` ledger

Apps often start with `pool.create_all()` during prototyping and later graduate to tracked migrations. `pgdorm baseline` (`pgdm.baseline_schema()`) adopts those existing tables into `_pgdm.migration_record` **without** re-executing `CREATE TABLE`, stamping an automatic UTC version (`YYYYMMDD_<6-char base-26 ms>`) and recording the canonical live catalog snapshot:

```bash
pgdorm baseline --title "adopt_existing"
pgdorm migration history
```

Programmatic / test API (baseline adoption + typed `pg_catalog` & `_pgdm` inspection):

<!-- dorm:code mig_blueprints_and_sync#adopt_existing_schema -->
```python title="examples/mig_blueprints_and_sync.py · adopt_existing_schema" hl_lines="26"
async def adopt_existing_schema(pool: pgd.Pool) -> None:
    # Existing app created its tables with pool.create_all() before turning on migrations.
    await pool.create_all(*BASE_TABLES)
    await pool.execute(
        pgd.insert(Dormitory).values(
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
    # Adopt existing tables into _pgdm without re-running DDL (`pgdorm baseline`).
    base = await pgdm.baseline_schema(pool, BASE_TABLES, title="adopt_existing")
    core_tables = (Region, RoomCategoryType, Dormitory)
    live = await pgdm.introspect_schema(pool, "core", type_tables=core_tables)
    canon = await pgdm.canonicalize_snapshot_with_pg(
        pool, pgdm.snapshot_from_tables(*core_tables, schema="core")
    )
    diff_ops = pgdm.diff_snapshots(live, canon)
    assert diff_ops == ()
    print(f"baseline={base.slug} mode={base.migration_mode_type_id.name} diff_ops={len(diff_ops)}")
    # => baseline=<UTC_VER>_adopt_existing mode=BASELINE diff_ops=0
```
<!-- /dorm:code -->

<!-- dorm:code mig_blueprints_and_sync#inspect_catalog_and_ledger -->
```python title="examples/mig_blueprints_and_sync.py · inspect_catalog_and_ledger" hl_lines="12 22 24"
async def inspect_catalog_and_ledger(pool: pgd.Pool) -> None:
    # Read PostgreSQL's own pg_catalog with typed ORM models on a ReadPool (zero raw SQL!).
    ro = pool.read_only()
    rel_rows = await ro.all(
        pgd.select(pgdm.PgClass)
        .join(pgdm.PgNamespace)
        .where((pgdm.PgNamespace.nspname == "core") & (pgdm.PgClass.relkind == "r"))
        .order_by(pgdm.PgClass.relname.asc())
    )
    assert len(rel_rows) == 3
    print(f"catalog tables: {[r.relname for r in rel_rows]}")
    # => catalog tables: ['dormitory', 'region', 'room_category_type']

    # Inspect the self-hosted _pgdm ledger (`pgdorm migration history`).
    history = await pgdm.migration_history(pool)
    steps = await pgdm.migration_steps(pool, migration_record_id=history[-1].migration_record_id)
    events = await pgdm.migration_events(pool, migration_record_id=history[-1].migration_record_id)
    assert all(isinstance(s, pgdm.MigrationStepRecord) for s in steps)
    assert all(isinstance(e, pgdm.MigrationEventRecord) for e in events)
    assert any(e.migration_event_type_id == pgdm.MigrationEventType.COMPLETE for e in events)
    print(f"history: {[h.title for h in history]}")
    # => history: ['adopt_existing', 'add_quiet_hours', 'widen_code_and_tax', 'drop_quiet_hours']
    print(f"last migration steps: {[s.op_kind for s in steps]} ({len(events)} events)")
    # => last migration steps: ['drop_column'] (3 events)
```
<!-- /dorm:code -->

**What just happened**

- `pgdm.baseline_schema()` bootstrapped the self-hosted `_pgdm` ledger (`migration_record`, `migration_step_record`, `migration_event_record`, and `ledger_layout`, plus five `TypeTable` lookups) and recorded an automatic UTC-indexed revision with `mode=BASELINE`.
- `pgdm.canonicalize_snapshot_with_pg()` normalized default/check expressions through PostgreSQL's own parser so `pgdm.diff_snapshots(live, canon)` compares canonical PostgreSQL definitions rather than raw text.
- `pool.read_only()` queried `pg_catalog.pg_class` joined to `pg_catalog.pg_namespace` using typed `pgdorm` models, hydrated straight into slotted `PgClass` instances.

## 4. Three-way drift detection (`pgdorm drift`, `--ignore-table`, `--allow-drift`)

`pgdorm drift` (`pgdm.check_drift()`) compares three sources of truth: the last recorded `_pgdm.migration_record` snapshot, live `pg_catalog`, and your Python tables. If someone creates or alters a table out-of-band behind the ledger's back, `pgdorm drift` exits with code `2` and `pgdorm sync` halts with `pgdm.DriftError` until you either ignore that table or reconcile explicitly:

```bash
pgdorm drift                                                           # exit 2: scratch_temp_log
pgdorm drift --ignore-table scratch_temp_log                           # exit 0: isolated
pgdorm sync --title "drop_scratch" --allow-drift --allow-destructive   # reconciled
```

Programmatic / test API:

<!-- dorm:code mig_blueprints_and_sync#detect_and_resolve_drift -->
```python title="examples/mig_blueprints_and_sync.py · detect_and_resolve_drift" hl_lines="8 15 22 34"
async def detect_and_resolve_drift(pool: pgd.Pool) -> None:
    # Someone creates an out-of-band table directly in the schema behind the ledger's back!
    await pool.create_all(ScratchTempLog)

    report = await pgdm.check_drift(pool, tables=AFTER_DROP)
    items = [f"{d.kind}:{d.table}" for d in report.items]
    print(f"drift: in_sync={report.in_sync} items={items}")
    # => drift: in_sync=False items=['schema_hash_mismatch:', 'drop_table:scratch_temp_log']

    # sync_schema refuses to overwrite a drifted schema unless you ignore it or pass allow_drift.
    try:
        await pgdm.sync_schema(pool, AFTER_DROP, title="blocked_by_drift")
    except pgdm.DriftError as exc:
        print(f"blocked by DriftError: {len(exc.report.items)} item(s)")
        # => blocked by DriftError: 2 item(s)

    # Option 1: isolate unmanaged/external tables with ignore_tables.
    ignored_report = await pgdm.check_drift(
        pool, tables=AFTER_DROP, ignore_tables=frozenset({"scratch_temp_log"})
    )
    print(f"with ignore_tables: in_sync={ignored_report.in_sync}")
    # => with ignore_tables: in_sync=True

    # Option 2: reconcile explicitly with MigrationPolicy(allow_drift=True, allow_destructive=True).
    cleaned = await pgdm.sync_schema(
        pool,
        AFTER_DROP,
        title="drop_scratch",
        policy=pgdm.MigrationPolicy(allow_drift=True, allow_destructive=True),
    )
    assert cleaned is not None
    final = await pgdm.check_drift(pool, tables=AFTER_DROP)
    print(f"reconciled={cleaned.slug} in_sync={final.in_sync}")
    # => reconciled=<UTC_VER>_drop_scratch in_sync=True
```
<!-- /dorm:code -->

## What PostgreSQL actually received

<!-- dorm:wire mig_blueprints_and_sync -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 443 statements in 71 round trips (captured live on PostgreSQL)</summary>

```sql
-- ⚙ schema setup (create_all): 13 statements omitted · full transcript in examples/__wire__/mig_blueprints_and_sync.sql

-- ── round trip 1 ──
INSERT INTO core.dormitory (region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10);
-- → 1 affected

-- ── round trip 2 · 2 statements pipelined ──
UPDATE _pgdm.migration_record
SET
  migration_status_type_id = $1,
  finished_at = now(),
  locked_by = $2,
  lease_expires_at = $3,
  error_detail = $4
WHERE target_schema = $5 AND migration_status_type_id = $6 AND lease_expires_at < now()
RETURNING migration_record_id, backend_pid, backend_start;
SELECT DISTINCT ON (migration_status_type_id) migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, managed_roles, before_snapshot_hash, after_snapshot_hash, snapshot_verified, locked_by, lease_expires_at, backend_pid, backend_start, started_at, finished_at, duration_ms, error_detail
FROM _pgdm.migration_record
WHERE target_schema = $1
ORDER BY migration_status_type_id ASC, migration_record_id DESC;

-- ── round trip 3 · 3 statements pipelined ──
SELECT oid, nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1);
-- → 2 rows
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relkind, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity, pg_class.relispartition, pg_class.reloptions
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2);
-- → 4 rows
SELECT extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 4 rows

-- ── round trip 4 · 12 statements pipelined ──
SELECT set_config($1, current_setting($2), $3), set_config($4, $5, $6);
-- → 1 row
SELECT pg_attribute.attrelid, pg_attribute.attnum, pg_attribute.attname, format_type(pg_attribute.atttypid, pg_attribute.atttypmod), pg_attribute.attnotnull, pg_attribute.attidentity, pg_attribute.attgenerated, pg_collation.collname, coll_ns.nspname AS coll_schema, type_ns.nspname AS type_schema
FROM pg_catalog.pg_attribute
JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_type ON pg_attribute.atttypid = pg_type.oid
LEFT JOIN pg_catalog.pg_namespace AS type_ns ON pg_type.typnamespace = type_ns.oid
LEFT JOIN pg_catalog.pg_collation ON pg_attribute.attcollation = pg_collation.oid
LEFT JOIN pg_catalog.pg_namespace AS coll_ns ON pg_collation.collnamespace = coll_ns.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_attribute.attnum > $3 AND pg_attribute.attisdropped = $4
ORDER BY pg_attribute.attrelid ASC, pg_attribute.attnum ASC;
-- → 26 rows
SELECT pg_attrdef.adrelid, pg_attrdef.adnum, pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1);
-- → 5 rows
SELECT pg_constraint.conrelid, pg_constraint.conname, pg_constraint.contype, pg_constraint.conkey, pg_constraint.confrelid, pg_constraint.confkey, pg_constraint.convalidated, pg_constraint.conenforced, pg_constraint.condeferrable, pg_constraint.condeferred, pg_constraint.conperiod, pg_get_constraintdef(pg_constraint.oid, $1), ref_ns.nspname AS ref_schema, ref_cls.relname AS ref_table
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
LEFT JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
WHERE pg_namespace.nspname = ANY($2) AND pg_constraint.conparentid = $3;
-- → 38 rows
SELECT pg_index.indrelid, idx_rel.relname, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_index.indnullsnotdistinct, idx_rel.reloptions, pg_get_indexdef(pg_index.indexrelid)
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS tbl_rel ON pg_index.indrelid = tbl_rel.oid
JOIN pg_catalog.pg_namespace ON tbl_rel.relnamespace = pg_namespace.oid
JOIN pg_catalog.pg_class AS idx_rel ON pg_index.indexrelid = idx_rel.oid
WHERE pg_namespace.nspname = ANY($1);
-- → 12 rows
SELECT pg_partitioned_table.partrelid, pg_partitioned_table.partstrat, pg_partitioned_table.partattrs, pg_get_partkeydef(pg_partitioned_table.partrelid)
FROM pg_catalog.pg_partitioned_table
JOIN pg_catalog.pg_class ON pg_partitioned_table.partrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1);
SELECT schemaname, tablename, policyname, permissive, roles, cmd, qual, with_check
FROM pg_catalog.pg_policies
WHERE schemaname = ANY($1);
SELECT objoid, objsubid, description
FROM pg_catalog.pg_description
WHERE classoid = cast($1 AS regclass) AND objoid = ANY($2);
SELECT pg_trigger.tgrelid, pg_trigger.tgname, pg_trigger.tgenabled, pg_trigger.tgtype, pg_trigger.tgfoid, pg_proc.proname, proc_ns.nspname AS proc_schema, pg_proc.prosrc
FROM pg_catalog.pg_trigger
JOIN pg_catalog.pg_class AS trg_tbl ON pg_trigger.tgrelid = trg_tbl.oid
JOIN pg_catalog.pg_namespace AS trg_ns ON trg_tbl.relnamespace = trg_ns.oid
JOIN pg_catalog.pg_proc ON pg_trigger.tgfoid = pg_proc.oid
JOIN pg_catalog.pg_namespace AS proc_ns ON pg_proc.pronamespace = proc_ns.oid
WHERE trg_ns.nspname = ANY($1) AND pg_trigger.tgisinternal = $2;
SELECT set_config($1, current_setting($2), $3);
-- → 1 row
SELECT cast(room_category_type_id AS TEXT), code
FROM core.room_category_type;
-- → 4 rows
SELECT src_ns.nspname, src_cls.relname, pg_constraint.conname, ref_ns.nspname, ref_cls.relname
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class AS src_cls ON pg_constraint.conrelid = src_cls.oid
JOIN pg_catalog.pg_namespace AS src_ns ON src_cls.relnamespace = src_ns.oid
JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
WHERE pg_constraint.conparentid = $1;
-- → 12 rows

-- ── round trip 5 · 3 statements pipelined ──
UPDATE _pgdm.migration_record
SET
  migration_status_type_id = $1,
  finished_at = now(),
  locked_by = $2,
  lease_expires_at = $3,
  error_detail = $4
WHERE target_schema = $5 AND migration_status_type_id = $6 AND lease_expires_at < now()
RETURNING migration_record_id, backend_pid, backend_start;
INSERT INTO _pgdm.migration_record (target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, managed_roles, before_snapshot_hash, after_snapshot_hash, snapshot_verified, locked_by, lease_expires_at, backend_pid, backend_start, finished_at, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, now() + $14, pg_backend_pid(), (
  SELECT pg_stat_activity.backend_start
  FROM pg_catalog.pg_stat_activity
  WHERE pg_stat_activity.pid = pg_backend_pid()
), $15, $16, $17)
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, managed_roles, before_snapshot_hash, after_snapshot_hash, snapshot_verified, locked_by, lease_expires_at, backend_pid, backend_start, started_at, finished_at, duration_ms, error_detail;
-- → 1 row
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES (currval(pg_get_serial_sequence($1, $2)), $3, $4, $5, $6);
-- → 1 affected

-- ── round trip 6 · 4 statements pipelined ──
BEGIN;
UPDATE _pgdm.migration_record
SET
  migration_status_type_id = $1,
  finished_at = now(),
  locked_by = $2,
  lease_expires_at = $3,
  duration_ms = $4,
  snapshot_verified = $5,
  error_detail = $6,
  after_snapshot_hash = $7
WHERE migration_record_id = $8 AND migration_status_type_id = $9
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, managed_roles, before_snapshot_hash, after_snapshot_hash, snapshot_verified, locked_by, lease_expires_at, backend_pid, backend_start, started_at, finished_at, duration_ms, error_detail;
-- → 1 row
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, duration_ms, detail)
SELECT migration_record_id, cast($1 AS INTEGER), cast(NULL AS INTEGER), cast(NULL AS TEXT)
FROM _pgdm.migration_record
WHERE migration_record_id = $2 AND finished_at IS NOT DISTINCT FROM now();
-- → 1 affected
COMMIT;

-- ── round trip 7 · 3 statements pipelined ──
SELECT oid, nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1);
-- → 1 row
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relkind, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity, pg_class.relispartition, pg_class.reloptions
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2);
-- → 3 rows
SELECT extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 4 rows

-- ── round trip 8 · 11 statements pipelined ──
SELECT set_config($1, current_setting($2), $3), set_config($4, $5, $6);
-- → 1 row
SELECT pg_attribute.attrelid, pg_attribute.attnum, pg_attribute.attname, format_type(pg_attribute.atttypid, pg_attribute.atttypmod), pg_attribute.attnotnull, pg_attribute.attidentity, pg_attribute.attgenerated, pg_collation.collname, coll_ns.nspname AS coll_schema, type_ns.nspname AS type_schema
FROM pg_catalog.pg_attribute
JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_type ON pg_attribute.atttypid = pg_type.oid
LEFT JOIN pg_catalog.pg_namespace AS type_ns ON pg_type.typnamespace = type_ns.oid
LEFT JOIN pg_catalog.pg_collation ON pg_attribute.attcollation = pg_collation.oid
LEFT JOIN pg_catalog.pg_namespace AS coll_ns ON pg_collation.collnamespace = coll_ns.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_attribute.attnum > $3 AND pg_attribute.attisdropped = $4
ORDER BY pg_attribute.attrelid ASC, pg_attribute.attnum ASC;
-- → 17 rows
SELECT pg_attrdef.adrelid, pg_attrdef.adnum, pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1);
-- → 3 rows
SELECT pg_constraint.conrelid, pg_constraint.conname, pg_constraint.contype, pg_constraint.conkey, pg_constraint.confrelid, pg_constraint.confkey, pg_constraint.convalidated, pg_constraint.conenforced, pg_constraint.condeferrable, pg_constraint.condeferred, pg_constraint.conperiod, pg_get_constraintdef(pg_constraint.oid, $1), ref_ns.nspname AS ref_schema, ref_cls.relname AS ref_table
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
LEFT JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
WHERE pg_namespace.nspname = ANY($2) AND pg_constraint.conparentid = $3;
-- → 23 rows
SELECT pg_index.indrelid, idx_rel.relname, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_index.indnullsnotdistinct, idx_rel.reloptions, pg_get_indexdef(pg_index.indexrelid)
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS tbl_rel ON pg_index.indrelid = tbl_rel.oid
JOIN pg_catalog.pg_namespace ON tbl_rel.relnamespace = pg_namespace.oid
JOIN pg_catalog.pg_class AS idx_rel ON pg_index.indexrelid = idx_rel.oid
WHERE pg_namespace.nspname = ANY($1);
-- → 8 rows
SELECT pg_partitioned_table.partrelid, pg_partitioned_table.partstrat, pg_partitioned_table.partattrs, pg_get_partkeydef(pg_partitioned_table.partrelid)
FROM pg_catalog.pg_partitioned_table
JOIN pg_catalog.pg_class ON pg_partitioned_table.partrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1);
SELECT schemaname, tablename, policyname, permissive, roles, cmd, qual, with_check
FROM pg_catalog.pg_policies
WHERE schemaname = ANY($1);
SELECT objoid, objsubid, description
FROM pg_catalog.pg_description
WHERE classoid = cast($1 AS regclass) AND objoid = ANY($2);
SELECT pg_trigger.tgrelid, pg_trigger.tgname, pg_trigger.tgenabled, pg_trigger.tgtype, pg_trigger.tgfoid, pg_proc.proname, proc_ns.nspname AS proc_schema, pg_proc.prosrc
FROM pg_catalog.pg_trigger
JOIN pg_catalog.pg_class AS trg_tbl ON pg_trigger.tgrelid = trg_tbl.oid
JOIN pg_catalog.pg_namespace AS trg_ns ON trg_tbl.relnamespace = trg_ns.oid
JOIN pg_catalog.pg_proc ON pg_trigger.tgfoid = pg_proc.oid
JOIN pg_catalog.pg_namespace AS proc_ns ON pg_proc.pronamespace = proc_ns.oid
WHERE trg_ns.nspname = ANY($1) AND pg_trigger.tgisinternal = $2;
SELECT set_config($1, current_setting($2), $3);
-- → 1 row
SELECT cast(room_category_type_id AS TEXT), code
FROM core.room_category_type;
-- → 4 rows

-- ── round trip 9 · 12 statements pipelined ──
BEGIN;
CREATE TEMP TABLE dormitory (
  dormitory_id BIGINT,
  region_id BIGINT,
  code VARCHAR(8),
  name TEXT,
  city TEXT,
  country VARCHAR(2),
  timezone TEXT,
  check_in TIME DEFAULT '15:00:00'::time,
  check_out TIME DEFAULT '11:00:00'::time,
  city_tax NUMERIC(10, 2) DEFAULT 2.50,
  opened_on DATE
) ON COMMIT DROP;
CREATE INDEX _pgd_cix_0_0
  ON pg_temp.dormitory (region_id)
  WHERE region_id IS NOT NULL;
CREATE TEMP TABLE region (
  region_id BIGINT,
  code VARCHAR(8),
  name TEXT,
  parent_region_id BIGINT
) ON COMMIT DROP;
CREATE INDEX _pgd_cix_1_0
  ON pg_temp.region (parent_region_id)
  WHERE parent_region_id IS NOT NULL;
SELECT set_config($1, current_setting($2), $3), set_config($4, $5, $6);
-- → 1 row
SELECT pg_class.relname, pg_attribute.attnum, pg_attribute.attname, pg_attribute.attgenerated
FROM pg_catalog.pg_attribute
JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
WHERE pg_class.relpersistence = $1 AND pg_class.relname = ANY($2) AND pg_attribute.attnum > $3;
-- → 15 rows
SELECT pg_class.relname, pg_attrdef.adnum, pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
WHERE pg_class.relpersistence = $1 AND pg_class.relname = ANY($2);
-- → 3 rows
SELECT pg_class.relname, pg_constraint.conname, pg_get_constraintdef(pg_constraint.oid, $1)
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
WHERE pg_class.relpersistence = $2 AND pg_class.relname = ANY($3);
SELECT tbl_rel.relname AS tbl_relname, idx_rel.relname AS idx_relname, pg_index.indisunique, pg_index.indnullsnotdistinct, idx_rel.reloptions, pg_get_indexdef(pg_index.indexrelid)
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS tbl_rel ON pg_index.indrelid = tbl_rel.oid
JOIN pg_catalog.pg_class AS idx_rel ON pg_index.indexrelid = idx_rel.oid
WHERE tbl_rel.relpersistence = $1 AND tbl_rel.relname = ANY($2);
-- → 2 rows
SELECT set_config($1, current_setting($2), $3);
-- → 1 row
COMMIT;

-- … 392 more statements in examples/__wire__/mig_blueprints_and_sync.sql
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Added a column (`quiet_hours`) and table (`MaintenanceNote`), updated column type/default (`code`, `city_tax`), and dropped a column with the `--allow-destructive` guardrail
> - [x] Adopted an existing `create_all()` schema cleanly with `pgdorm baseline` (`pgdm.baseline_schema()`)
> - [x] Queried `pg_catalog` via typed read-only `PgClass` / `PgNamespace` models and audited `_pgdm` via `pgdorm migration history`
> - [x] Caught out-of-band DDL with `pgdorm drift` (`DriftError`) and resolved via `--ignore-table` and `--allow-drift`

> [!TIP]
> **🧪 Try it yourself**
>
> Add a `floor_count: pgd.Col[int] = pgd.col(default=3)` column to `AfterAdd.Dormitory` in the example script and re-run it — watch `plan_migration()` detect the new column and `sync_schema()` apply it idempotently in a single metadata-only `ALTER TABLE`.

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
