# Chapter 1 — Opening the Blueprints

<!-- dorm:hero -->
**Renovations · Act I · Chapter 1** · 🕛 Year 2 · Spring · 08:30 · ⏱ 13 min read · 🥜🥜◌◌◌

`baseline_schema()` · `plan_migration()` · `sync_schema()` · `check_drift()` · `PgClass / _pgdorm`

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
3. query PostgreSQL's live `pg_catalog` via typed read-only ORM models (`pgdm.PgClass`, `pgdm.PgNamespace`) and inspect the self-hosted `_pgdorm` ledger (`pgdorm migration history` / `pgdm.migration_history()`),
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
```python title="examples/schema/ · Dormitory"
class Dormitory(CoreTable):
    dormitory_id: Col[int] = pgd.pk()
    region_id: Col[int | None] = pgd.fk(Region, on_delete=pgd.enums.OnDelete.SET_NULL, default=None)
    code: Col[Code] = pgd.col(unique=True)
    name: Col[str]
    city: Col[str]
    country: Col[Country]
    timezone: Col[str]
    check_in: Col[time] = pgd.col(default=time(15, 0))
    check_out: Col[time] = pgd.col(default=time(11, 0))
    city_tax: Col[Money] = pgd.col(default=Decimal("2.50"))
    opened_on: Col[date]
```
<!-- /dorm:schema -->

> [!NOTE]
> **About the runnable script:** Because this chapter's script runs all six steps end-to-end inside one Python file, it keeps each step's `Dormitory` snapshot in memory (`BASE_TABLES`, `AFTER_ADD`, `AFTER_UPDATE`, `AFTER_DROP`) and calls the underlying `pgdm.*` functions directly.

## 2. Everyday edits: add, update, and delete a column

### 2a. Add a column (and a new table)

Edit `Dormitory` in place to add `quiet_hours`, and add a new `MaintenanceNote` table:

<!-- dorm:schema-diff mig_blueprints_and_sync#AfterAdd.Dormitory -->
```diff title="models.py · Dormitory"
-class Dormitory(CoreTable):
-    dormitory_id: Col[int] = pgd.pk()
-    region_id: Col[int | None] = pgd.fk(Region, on_delete=pgd.enums.OnDelete.SET_NULL, default=None)
-    code: Col[Code] = pgd.col(unique=True)
-    name: Col[str]
-    city: Col[str]
-    country: Col[Country]
-    timezone: Col[str]
-    check_in: Col[time] = pgd.col(default=time(15, 0))
-    check_out: Col[time] = pgd.col(default=time(11, 0))
-    city_tax: Col[Money] = pgd.col(default=Decimal("2.50"))
-    opened_on: Col[date]
+class Dormitory(pgd.Table, schema="core"):
+    dormitory_id: pgd.Col[int] = pgd.pk()
+    region_id: pgd.Col[int | None] = pgd.fk(
+        Region, default=None, on_delete=pgd.enums.OnDelete.SET_NULL
+    )
+    code: pgd.Col[Code] = pgd.col(unique=True)
+    name: pgd.Col[str]
+    city: pgd.Col[str]
+    country: pgd.Col[Country]
+    timezone: pgd.Col[str]
+    check_in: pgd.Col[time] = pgd.col(default=time(15, 0))
+    check_out: pgd.Col[time] = pgd.col(default=time(11, 0))
+    city_tax: pgd.Col[Money] = pgd.col(default=Decimal("2.50"))
+    opened_on: pgd.Col[date]
+    quiet_hours: pgd.Col[bool] = pgd.col(default=True)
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
    # => add plan: ops=['create_table', 'add_column'] hazards=0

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
-    code: pgd.Col[Code] = pgd.col(unique=True)
+    code: pgd.Col[str] = pgd.col(unique=True)
     name: pgd.Col[str]
     city: pgd.Col[str]
     ...
     check_in: pgd.Col[time] = pgd.col(default=time(15, 0))
     check_out: pgd.Col[time] = pgd.col(default=time(11, 0))
-    city_tax: pgd.Col[Money] = pgd.col(default=Decimal("2.50"))
+    city_tax: pgd.Col[Money] = pgd.col(default=Decimal("3.00"))
     opened_on: pgd.Col[date]
     quiet_hours: pgd.Col[bool] = pgd.col(default=True)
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
     city_tax: pgd.Col[Money] = pgd.col(default=Decimal("3.00"))
     opened_on: pgd.Col[date]
-    quiet_hours: pgd.Col[bool] = pgd.col(default=True)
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

## 3. Adopting an existing schema, `pg_catalog`, and the `_pgdorm` ledger

Apps often start with `pool.create_all()` during prototyping and later graduate to tracked migrations. `pgdorm baseline` (`pgdm.baseline_schema()`) adopts those existing tables into `_pgdorm.migration_record` **without** re-executing `CREATE TABLE`, stamping an automatic UTC version (`YYYYMMDD_<6-char base-26 ms>`) and recording the canonical live catalog snapshot:

```bash
pgdorm baseline --title "adopt_existing"
pgdorm migration history
```

Programmatic / test API (baseline adoption + typed `pg_catalog` & `_pgdorm` inspection):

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
    # Adopt existing tables into _pgdorm without re-running DDL (`pgdorm baseline`).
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

    # Inspect the self-hosted _pgdorm ledger (`pgdorm migration history`).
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

- `pgdm.baseline_schema()` bootstrapped the self-hosted `_pgdorm` ledger (`migration_record`, `migration_step_record`, `migration_event_record`, `ledger_layout`, and `legacy_migration_record`, plus five `TypeTable` lookups) and recorded an automatic UTC-indexed revision with `mode=BASELINE`.
- `pgdm.canonicalize_snapshot_with_pg()` normalized default/check expressions through PostgreSQL's own parser so `pgdm.diff_snapshots(live, canon)` compares canonical PostgreSQL definitions rather than raw text.
- `pool.read_only()` queried `pg_catalog.pg_class` joined to `pg_catalog.pg_namespace` using typed `pgdorm` models, hydrated straight into slotted `PgClass` instances.

## 4. Three-way drift detection (`pgdorm drift`, `--ignore-table`, `--allow-drift`)

`pgdorm drift` (`pgdm.check_drift()`) compares three sources of truth: the last recorded `_pgdorm.migration_record` snapshot, live `pg_catalog`, and your Python tables. If someone creates or alters a table out-of-band behind the ledger's back, `pgdorm drift` exits with code `2` and `pgdorm sync` halts with `pgdm.DriftError` until you either ignore that table or reconcile explicitly:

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
    items = [(d.kind, d.table) for d in report.items]
    print(f"drift: in_sync={report.in_sync} items={items}")
    # => drift: in_sync=False items=[('create_table', 'scratch_temp_log')]

    # sync_schema refuses to overwrite a drifted schema unless you ignore it or pass allow_drift.
    try:
        await pgdm.sync_schema(pool, AFTER_DROP, title="blocked_by_drift")
    except pgdm.DriftError as exc:
        print(f"blocked by DriftError: {len(exc.report.items)} item(s)")
        # => blocked by DriftError: 1 item(s)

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
<summary>🔭 What PostgreSQL received: 389 statements in 82 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 14 statements pipelined ──
BEGIN;
SELECT pg_advisory_xact_lock(hashtext($1));
-- → 1 row
CREATE SCHEMA IF NOT EXISTS core;
CREATE SCHEMA IF NOT EXISTS ops;
CREATE TABLE IF NOT EXISTS core.region (
  region_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  code VARCHAR(8) NOT NULL,
  name TEXT NOT NULL,
  parent_region_id BIGINT,

  CONSTRAINT pk__region__rjsydu PRIMARY KEY (region_id),
  CONSTRAINT uq__region__code__mkysho UNIQUE (code),
  CONSTRAINT fk__region__parent_region_id__region__czwvpl FOREIGN KEY (parent_region_id)
    REFERENCES core.region (region_id) ON DELETE SET NULL DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX IF NOT EXISTS ix__region__parent_region_id__oplurk
  ON core.region (parent_region_id)
  WHERE parent_region_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS core.room_category_type (
  room_category_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk__room_category_type__isqnmx PRIMARY KEY (room_category_type_id),
  CONSTRAINT uq__room_category_type__code__wzwrdd UNIQUE (code)
);
INSERT INTO core.room_category_type (room_category_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (room_category_type_id) DO NOTHING;
-- → 4 affected
CREATE TABLE IF NOT EXISTS core.dormitory (
  dormitory_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  region_id BIGINT,
  code VARCHAR(8) NOT NULL,
  name TEXT NOT NULL,
  city TEXT NOT NULL,
  country VARCHAR(2) NOT NULL,
  timezone TEXT NOT NULL,
  check_in TIME NOT NULL,
  check_out TIME NOT NULL,
  city_tax NUMERIC(10, 2) NOT NULL DEFAULT 2.50,
  opened_on DATE NOT NULL,

  CONSTRAINT pk__dormitory__urpuwo PRIMARY KEY (dormitory_id),
  CONSTRAINT uq__dormitory__code__ivjxbp UNIQUE (code),
  CONSTRAINT fk__dormitory__region_id__region__hemmic FOREIGN KEY (region_id)
    REFERENCES core.region (region_id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix__dormitory__region_id__injmsx
  ON core.dormitory (region_id)
  WHERE region_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS ops.room (
  room_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  number VARCHAR(8) NOT NULL,
  floor SMALLINT NOT NULL,
  room_category_type_id INTEGER NOT NULL,
  max_weight_kg INTEGER NOT NULL DEFAULT 6000,
  max_guests SMALLINT NOT NULL,
  amenities TEXT[] NOT NULL,
  out_of_service BOOLEAN NOT NULL DEFAULT false,

  CONSTRAINT pk__room__firfkj PRIMARY KEY (room_id),
  CONSTRAINT uq__room__dormitory_id__number__shlxfd UNIQUE (dormitory_id, number),
  CONSTRAINT fk__room__dormitory_id__dormitory__jwckua FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT fk__room__room_category_type_id__room_category_type__bychcy FOREIGN KEY (room_category_type_id)
    REFERENCES core.room_category_type (room_category_type_id) ON DELETE RESTRICT,
  CONSTRAINT ck__room__max_weight_kg_500__zbetsi CHECK (max_weight_kg >= 500),
  CONSTRAINT ck__room__max_guests_between_1_and_8__pudrvr CHECK (max_guests BETWEEN 1 AND 8)
);
CREATE INDEX IF NOT EXISTS ix__room__dormitory_id__room_category_type_id__cgjpzw
  ON ops.room (dormitory_id, room_category_type_id)
  WHERE out_of_service IS FALSE;
CREATE INDEX IF NOT EXISTS ix__room__room_category_type_id__hmmgga
  ON ops.room (room_category_type_id);
COMMIT;

-- ── round trip 2 ──
INSERT INTO core.dormitory (region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10);
-- → 1 affected

-- ── round trip 3 · 2 statements pipelined ──
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
FROM _pgdorm.migration_record
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_record_id ASC;
SELECT pg_constraint.conname, src_ns.nspname, src_cls.relname, ref_ns.nspname, ref_cls.relname
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class AS src_cls ON pg_constraint.conrelid = src_cls.oid
JOIN pg_catalog.pg_namespace AS src_ns ON src_cls.relnamespace = src_ns.oid
JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
WHERE pg_constraint.conparentid = $1 AND (src_ns.nspname = ANY($2) AND (NOT (ref_ns.nspname = ANY($3))) OR ref_ns.nspname = ANY($4) AND (NOT (src_ns.nspname = ANY($5))))
ORDER BY pg_constraint.conname ASC;

-- ── round trip 4 · 4 statements pipelined ──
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
SELECT objid, refobjid
FROM pg_catalog.pg_depend
WHERE deptype = $1 AND classid = $2;
-- → 2 rows
SELECT oid, extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 4 rows

-- ── round trip 5 · 8 statements pipelined ──
SELECT pg_attribute.attrelid, pg_attribute.attnum, pg_attribute.attname, pg_catalog.format_type(pg_attribute.atttypid, pg_attribute.atttypmod), pg_attribute.attnotnull, pg_attribute.attidentity, pg_attribute.attgenerated, pg_attribute.atttypid, pg_attribute.attndims, pg_namespace.nspname, pg_collation.collname, coll_ns.nspname
FROM pg_catalog.pg_attribute
LEFT JOIN pg_catalog.pg_type ON pg_attribute.atttypid = pg_type.oid
LEFT JOIN pg_catalog.pg_namespace ON pg_type.typnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_collation ON pg_attribute.attcollation = pg_collation.oid
LEFT JOIN pg_catalog.pg_namespace AS coll_ns ON pg_collation.collnamespace = coll_ns.oid
WHERE pg_attribute.attrelid = ANY($1) AND pg_attribute.attnum > $2 AND pg_attribute.attisdropped = $3
ORDER BY pg_attribute.attrelid ASC, pg_attribute.attnum ASC;
-- → 26 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1);
-- → 3 rows
SELECT conrelid, conname, contype, convalidated, conkey, confrelid, confkey, confdeltype, confdelsetcols, conindid, pg_catalog.pg_get_constraintdef(oid), condeferrable, condeferred, conenforced, conperiod
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC;
-- → 38 rows
SELECT pg_index.indrelid, pg_index.indexrelid, idx_cls.relname, pg_index.indkey, pg_index.indnatts, pg_index.indnkeyatts, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid), pg_am.amname, pg_catalog.pg_get_indexdef(pg_index.indexrelid), pg_index.indoption, pg_index.indnullsnotdistinct, idx_cls.reloptions
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS idx_cls ON pg_index.indexrelid = idx_cls.oid
JOIN pg_catalog.pg_am ON idx_cls.relam = pg_am.oid
WHERE pg_index.indrelid = ANY($1) AND pg_index.indisprimary = $2
ORDER BY idx_cls.relname ASC;
-- → 8 rows
SELECT partrelid, partstrat, partattrs
FROM pg_catalog.pg_partitioned_table
WHERE partrelid = ANY($1);
SELECT polrelid, polname, polcmd, polpermissive, pg_catalog.pg_get_expr(polqual, polrelid), pg_catalog.pg_get_expr(polwithcheck, polrelid), cast(polroles AS BIGINT[])
FROM pg_catalog.pg_policy
WHERE polrelid = ANY($1)
ORDER BY polname ASC;
SELECT objoid, objsubid, description
FROM pg_catalog.pg_description
WHERE classoid = $1 AND objoid = ANY($2);
SELECT cast(room_category_type_id AS INTEGER), code
FROM core.room_category_type
ORDER BY room_category_type_id ASC;
-- → 4 rows

-- ── round trip 6 · 4 statements pipelined ──
UPDATE _pgdorm.migration_record
SET
  migration_status_type_id = $1,
  finished_at = $2,
  error_detail = $3
WHERE target_schema = $4 AND migration_status_type_id = $5 AND lease_expires_at < $6;
INSERT INTO _pgdorm.migration_record (target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, finished_at, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15)
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail;
-- → 1 row
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES (currval(pg_get_serial_sequence('_pgdorm.migration_record', 'migration_record_id')), $1, $2, $3, $4);
-- → 1 affected
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
FROM _pgdorm.migration_record
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_record_id DESC
LIMIT $3;

-- ── round trip 7 · 2 statements pipelined ──
UPDATE _pgdorm.migration_record
SET
  migration_status_type_id = $1,
  managed_schemas = $2,
  after_snapshot_hash = $3,
  locked_by = $4,
  lease_expires_at = $5,
  finished_at = $6,
  duration_ms = $7
WHERE migration_record_id = $8 AND migration_status_type_id = $9
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail;
-- → 1 row
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES ($1, $2, $3, $4, $5);
-- → 1 affected

-- ── round trip 8 · 4 statements pipelined ──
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
-- → 3 rows
SELECT objid, refobjid
FROM pg_catalog.pg_depend
WHERE deptype = $1 AND classid = $2;
-- → 2 rows
SELECT oid, extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 4 rows

-- ── round trip 9 · 8 statements pipelined ──
SELECT pg_attribute.attrelid, pg_attribute.attnum, pg_attribute.attname, pg_catalog.format_type(pg_attribute.atttypid, pg_attribute.atttypmod), pg_attribute.attnotnull, pg_attribute.attidentity, pg_attribute.attgenerated, pg_attribute.atttypid, pg_attribute.attndims, pg_namespace.nspname, pg_collation.collname, coll_ns.nspname
FROM pg_catalog.pg_attribute
LEFT JOIN pg_catalog.pg_type ON pg_attribute.atttypid = pg_type.oid
LEFT JOIN pg_catalog.pg_namespace ON pg_type.typnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_collation ON pg_attribute.attcollation = pg_collation.oid
LEFT JOIN pg_catalog.pg_namespace AS coll_ns ON pg_collation.collnamespace = coll_ns.oid
WHERE pg_attribute.attrelid = ANY($1) AND pg_attribute.attnum > $2 AND pg_attribute.attisdropped = $3
ORDER BY pg_attribute.attrelid ASC, pg_attribute.attnum ASC;
-- → 17 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1);
-- → 1 row
SELECT conrelid, conname, contype, convalidated, conkey, confrelid, confkey, confdeltype, confdelsetcols, conindid, pg_catalog.pg_get_constraintdef(oid), condeferrable, condeferred, conenforced, conperiod
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC;
-- → 23 rows
SELECT pg_index.indrelid, pg_index.indexrelid, idx_cls.relname, pg_index.indkey, pg_index.indnatts, pg_index.indnkeyatts, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid), pg_am.amname, pg_catalog.pg_get_indexdef(pg_index.indexrelid), pg_index.indoption, pg_index.indnullsnotdistinct, idx_cls.reloptions
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS idx_cls ON pg_index.indexrelid = idx_cls.oid
JOIN pg_catalog.pg_am ON idx_cls.relam = pg_am.oid
WHERE pg_index.indrelid = ANY($1) AND pg_index.indisprimary = $2
ORDER BY idx_cls.relname ASC;
-- → 5 rows
SELECT partrelid, partstrat, partattrs
FROM pg_catalog.pg_partitioned_table
WHERE partrelid = ANY($1);
SELECT polrelid, polname, polcmd, polpermissive, pg_catalog.pg_get_expr(polqual, polrelid), pg_catalog.pg_get_expr(polwithcheck, polrelid), cast(polroles AS BIGINT[])
FROM pg_catalog.pg_policy
WHERE polrelid = ANY($1)
ORDER BY polname ASC;
SELECT objoid, objsubid, description
FROM pg_catalog.pg_description
WHERE classoid = $1 AND objoid = ANY($2);
SELECT cast(room_category_type_id AS INTEGER), code
FROM core.room_category_type
ORDER BY room_category_type_id ASC;
-- → 4 rows

-- … 342 more statements in examples/__wire__/mig_blueprints_and_sync.sql
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Added a column (`quiet_hours`) and table (`MaintenanceNote`), updated column type/default (`code`, `city_tax`), and dropped a column with the `--allow-destructive` guardrail
> - [x] Adopted an existing `create_all()` schema cleanly with `pgdorm baseline` (`pgdm.baseline_schema()`)
> - [x] Queried `pg_catalog` via typed read-only `PgClass` / `PgNamespace` models and audited `_pgdorm` via `pgdorm migration history`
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
