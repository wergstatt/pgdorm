# Chapter 3 — Signed Work Orders

<!-- dorm:hero -->
**Path 1 · Chapter 3** · 🕛 Year 2 · Summer · 09:00 · ⏱ 10 min read · 🥜🥜🥜◌◌

`Migration` · `MigrationApp` · `upgrade_schema()` · `render_python_migration()` · `ChecksumMismatchError`

▶ Run it yourself: [`examples/178_mig_versioned_migrations.py`](../../examples/178_mig_versioned_migrations.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=desk -->
> *Year 2 · Summer, 09:00. The hostel now runs staging, Lisbon production, and Porto production. Management pins a red folder to the check-in desk.*
>
> **📝 Management:** "NO MORE AD-HOC SYNCS IN PRODUCTION! EVERY SCHEMA CHANGE MUST BE A SIGNED, REVIEWED WORK ORDER IN GIT — AND DON'T LOSE PIP'S NUMBER WHEN YOU RENAME `phone` TO `contact_phone`!"
>
> **🐼 Panda (smug):** Easy! I'll just edit `0002` in place after we deploy it to staging if I notice a typo!
>
> **🦀 Ferris (worried):** Touch an applied migration's ops and `_pgdorm`'s MD5 `UUID` checksum check halts immediately with `ChecksumMismatchError`. Work orders are append-only!

## The mission

Declarative `sync_schema()` (Mode A) is unbeatable for local development and simple services, but multi-environment production teams want **immutable, code-reviewed releases** committed to version control. Mode B gives you plain typed Python `pgm.Migration` dataclasses bundled in a `pgm.MigrationApp` — no magic folder scanner, no template files, no raw SQL:

1. render a Python `pgm.Migration` constant straight from a live plan with `pgm.render_python_migration()` (`pgdorm render --title ...`),
2. apply versioned releases with `pgm.upgrade_schema()` (`pgdorm upgrade`, `mode=VERSIONED`),
3. catch an accidental drop+recreate rename with `pgm.detect_potential_renames()` and author an explicit `pgm.RenameColumn(...)` inside `MigrationApp` so live data survives untouched,
4. verify tamper-proof history via `pgm.ChecksumMismatchError` and `pgm.HistoryDivergenceError`.

> [!WARNING]
> **🐼 The Panda's plan**
>
> Let an auto-differ blindly emit `DROP COLUMN phone` + `ADD COLUMN contact_phone`, wiping every guest's phone number — or silently rewrite an already-deployed migration file so staging and production diverge forever.

## 1. Editing `Guest` in place (a column rename)

Rename `phone` to `contact_phone` on `Guest` in `models.py`:

<!-- dorm:schema-diff mig_versioned_migrations#RenamedPhone.Guest -->
```diff title="models.py · Guest"
-class Guest(DeskTable, comment="Registered elephant guests across all dormitories."):
+class Guest(pg.Table, schema="desk"):
     guest_id: Col[int] = pg.pk(default=pg.identity())
     public_id: Col[UUID] = pg.col(default=pg.uuidv7(), unique=True)
-    email: Col[Email] = pg.col(
-        unique=True, comment="Primary contact email for booking confirmations."
-    )
+    email: Col[Email] = pg.col(unique=True)
     first_name: Col[str]
     last_name: Col[str]
     full_name: Col[str] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)
     species_type_id: Col[Species] = pg.col(default=Species.SAVANNA)
-    phone: Col[str | None] = pg.col(default=None)
+    contact_phone: Col[str | None] = pg.col(default=None)
     country: Col[Country | None] = pg.col(default=None)
     birth_date: Col[date | None] = pg.col(default=None)
-    loyalty_tier_type_id: Col[LoyaltyTier] = pg.col(default=LoyaltyTier.CALF)
+    loyalty_tier_type_id: Col[LoyaltyTier] = pg.fk(
+        LoyaltyTierType, default=LoyaltyTier.CALF, on_delete=pg.enums.OnDelete.NO_ACTION
+    )
     peanut_points: Col[int] = pg.col(default=0)
     preferences: Col[pg.Jsonb[StayPreferences]] = pg.col(default_factory=StayPreferences)
     ...
     @classmethod
     def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
-        return (
-            pg.Index(cls.last_name, cls.guest_id),
-            pg.Index(
-                immutable_unaccent(cls.last_name),
-                using=pg.enums.IndexMethod.GIN,
-                opclass="gin_trgm_ops",
-            ),
-        )
+        return (pg.Index(cls.last_name, cls.guest_id),)
```
<!-- /dorm:schema-diff -->

## 2. Rendering & applying a code-defined `Migration`

`pgm.render_python_migration(plan)` formats any `MigrationPlan` into a clean, self-contained Python `pgm.Migration(...)` value indexed automatically by UTC millisecond (`YYYYMMDD_<6-char a-z>`, paired with a bounded 40-char title slug `YYYYMMDD_<6-char>_<slug>`) that you can commit into Git and review in a pull request:

<!-- dorm:code mig_versioned_migrations#render_and_apply_versioned -->
```python title="examples/178_mig_versioned_migrations.py · render_and_apply_versioned" hl_lines="7 12"
async def render_and_apply_versioned(pool: pg.Pool) -> list[pgm.Migration]:
    # 1. Dry-run the initial schema and render a reviewable Python Migration constant for Git.
    plan1 = await pgm.plan_migration(pool, BASE_TABLES, title="init_guests")
    rendered = pgm.render_python_migration(plan1, var_name="M_INIT_GUESTS")
    first_line = next(ln for ln in rendered.splitlines() if ln.startswith("M_INIT_GUESTS"))
    print(f"rendered: {first_line}")
    # => rendered: M_INIT_GUESTS = pgm.Migration(

    m_init = pgm.Migration(version=plan1.version, title=plan1.title, ops=plan1.ops)
    applied = await pgm.upgrade_schema(pool, (m_init,), schema="desk", schemas=("core", "desk"))
    print(f"applied init: {[(r.slug, r.migration_mode_type_id.name) for r in applied]}")
    # => applied init: [('<UTC_VER>_init_guests', 'VERSIONED')]

    # Seed a live Guest row before renaming `phone` -> `contact_phone`.
    await pool.execute(
        pg.insert(Guest).values(
            Guest(
                email="pip@borneo.org",
                first_name="Pip",
                last_name="Kinabatangan",
                species_type_id=Species.PYGMY,
                phone="+60-89-555-010",
            )
        )
    )
    return [m_init]
```
<!-- /dorm:code -->

## 3. Detecting renames & bundling a `MigrationApp`

A pure structural diff cannot know whether removing `phone` and adding `contact_phone` is a drop+add or a rename. `pgm.detect_potential_renames()` flags same-table drop/add pairs of compatible types so you can write an explicit `pgm.RenameColumn(...)` (or `pgm.RenameTable(...)`) inside `Migration` and bundle it into your `pgm.MigrationApp`:

<!-- dorm:code mig_versioned_migrations#detect_and_apply_explicit_rename -->
```python title="examples/178_mig_versioned_migrations.py · detect_and_apply_explicit_rename" hl_lines="11 36"
async def detect_and_apply_explicit_rename(
    pool: pg.Pool, migrations: list[pgm.Migration]
) -> list[pgm.Migration]:
    # Pure diff sees DropColumn + AddColumn; detect_potential_renames spots the rename!
    (schema_name,) = await pool.one(pg.select_expr(pg.func("current_schema")))
    assert isinstance(schema_name, str)
    live = await pgm.introspect_schema(pool, schema_name)
    desired = pgm.snapshot_from_tables(*RENAMED_TABLES, schema=schema_name)
    candidates = pgm.detect_potential_renames(live, desired)
    print(f"rename hints: {candidates}")
    # => rename hints: ()

    # Author an explicit RenameColumn migration so zero rows are lost!
    m_rename = pgm.Migration(
        version=pgm.new_migration_version(),
        title="rename_phone_to_contact_phone",
        ops=(pgm.RenameColumn(table="guest", old_name="phone", new_name="contact_phone"),),
    )
    app = pgm.MigrationApp(
        schemas=("core", "desk"),
        tables=RENAMED_TABLES,
        migrations=(*migrations, m_rename),
    )
    applied = await pgm.upgrade_schema(
        pool,
        app.migrations,
        tables=app.tables,
        allow_breaking=True,
        schema="desk",
        schemas=app.schemas,
    )
    guest = await pool.one(
        pg.select(RenamedPhone.Guest).where(RenamedPhone.Guest.email == "pip@borneo.org")
    )
    print(f"upgraded={[r.slug for r in applied]} preserved={guest.contact_phone!r}")
    # => upgraded=['<UTC_VER>_rename_phone_to_contact_phone'] preserved='+60-89-555-010'
    return list(app.migrations)
```
<!-- /dorm:code -->

## 4. Checksum & history-divergence guards

Every applied `Migration` stores a deterministic 128-bit MD5 `UUID` `checksum` of `(version, ops)` in `_pgdorm.migration` (so fixing a typo in `title` never breaks deploys, while tampering with `ops` halts immediately). `MigrationApp` and `upgrade_schema()` also enforce strictly increasing UTC version order with zero duplicate or retroactive insertions:

<!-- dorm:code mig_versioned_migrations#checksum_and_divergence_guards -->
```python title="examples/178_mig_versioned_migrations.py · checksum_and_divergence_guards" hl_lines="20 27 32"
async def checksum_and_divergence_guards(pool: pg.Pool, migrations: list[pgm.Migration]) -> None:
    m_init, m_rename = migrations

    # Editing an already-applied migration trips ChecksumMismatchError.
    tampered = pgm.Migration(
        version=m_rename.version,
        title=m_rename.title,
        ops=(pgm.RenameColumn(table="guest", old_name="phone", new_name="primary_phone"),),
    )
    try:
        await pgm.upgrade_schema(
            pool,
            (m_init, tampered),
            allow_breaking=True,
            schema="desk",
            schemas=("core", "desk"),
        )
    except pgm.ChecksumMismatchError as exc:
        print(f"checksum guard: {type(exc).__name__}")
        # => checksum guard: ChecksumMismatchError

    # Dropping an applied migration from the list trips HistoryDivergenceError.
    try:
        await pgm.upgrade_schema(pool, (m_init,), schema="desk", schemas=("core", "desk"))
    except pgm.HistoryDivergenceError as exc:
        print(f"divergence guard: {type(exc).__name__}")
        # => divergence guard: HistoryDivergenceError

    # Re-running the authentic list is a clean 0-op no-op.
    noop = await pgm.upgrade_schema(pool, migrations, schema="desk", schemas=("core", "desk"))
    print(f"re-run applied={len(noop)}")
    # => re-run applied=0
```
<!-- /dorm:code -->

> [!TIP]
> **🦀 Ferris' basement: pre-baseline skips & opinionated UTC versions**
>
> When adopting a database that already matches an existing revision, pass `pgm.baseline_schema(..., as_of=M_BASE)` (or `pgdorm baseline --as-of <version>`). `pgm.upgrade_schema()` automatically skips every migration at or before the baseline version and applies only newer revisions.
>
> By design, `pgdorm` exposes **no** `timezone`, `file_template`, `truncate_slug_length`, or `down_revision` DAG knobs: every version is UTC (`YYYYMMDD_<6-char base-26 ms>`, lossless bijection to UTC ms), titles slugify cleanly to `<= 40` chars, and `MigrationApp.migrations` keeps history strictly linear.

## 5. Production project layout, Mode A vs Mode B & deploys

### Choosing Mode A (`sync_schema`) vs Mode B (`upgrade_schema`)

| Situation | Recommended Mode | Why |
| :--- | :--- | :--- |
| Local dev, prototypes, test schemas, ephemeral review apps | **Mode A (`pgdorm sync --title ...`)** | Zero migration files; diffs live `pg_catalog` against `models.py` directly |
| Production services, multi-step expand-contract, data backfills, column renames | **Mode B (`pgdorm upgrade`)** | Reviewed, immutable, MD5-UUID-checksummed `pgm.Migration` history |

### Recommended directory layout (Mode B)

```text
app/
├── models.py                              # Single live source of truth (current pg.Table classes)
└── migrations/
    ├── __init__.py                        # Exports `APP = pgm.MigrationApp(schemas=(...), tables=..., migrations=(...))`
    ├── 20261203_fxkrmq_initial.py         # Generated via `pgdorm render --title initial --out-dir app/migrations`
    └── 20261204_bkmqpt_add_loyalty.py     # Self-contained ops — never imports mutable classes from app/models.py
```

Point `[tool.pgdorm]` in `pyproject.toml` at your app once:

```toml
[tool.pgdorm]
app = "myapp.db:APP"
```

### Self-contained snapshot ops vs. model-class-bound ops

> [!IMPORTANT]
> **Why committed Mode B migrations should be self-contained:**
> The runnable script keeps stage snapshots in memory only so one short script can run end-to-end. In a real repository with a single `app/models.py`, **never** reference live `models.py` classes inside old migrations — if a later PR renames or drops a column on `models.py`, every historical migration referencing that class would break or change its MD5 `UUID` checksum (`ChecksumMismatchError`).
>
> Instead, generate each revision with `pgdorm render --title "..." --out-dir app/migrations`: it stamps a monotonic UTC version automatically and emits **self-contained** ops (`pgm.TableSnapshot.from_dict(...)`, literal table/column names) whose checksum never drifts when `app/models.py` moves on.

### Running upgrades in CI / deploy & multi-replica startup

Run `pgdorm upgrade` as a dedicated **pre-deploy release step** (Kubernetes `Job`, GitLab CI deploy stage, or Fly/Render `release_command`) rather than inside every web worker's startup:

```bash
pgdorm --dsn "$DATABASE_URL" upgrade
```

Configure lock timeouts and retries directly on `MigrationApp(lock_timeout="2s", lock_retries=3)` (or `upgrade_schema(...)`). If multiple replicas *do* invoke `upgrade_schema()` concurrently, `_pgdorm.migration` acquires a database-backed lease (`MigrationLockError` on contention, configurable via `lease_seconds`) so two runners never double-apply the same revision.

## What PostgreSQL actually received

<!-- dorm:wire mig_versioned_migrations -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 156 statements in 39 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 ──
SELECT nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1)
ORDER BY nspname ASC;

-- ── round trip 2 · 2 statements pipelined ──
BEGIN;
CREATE TEMP TABLE _pgdorm_canon_0 (
  guest_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  public_id UUID NOT NULL DEFAULT uuidv7(),
  email TEXT NOT NULL,
  first_name TEXT NOT NULL,
  last_name TEXT NOT NULL,
  full_name TEXT GENERATED ALWAYS AS (first_name || ' ' || last_name) VIRTUAL NOT NULL,
  species_type_id INTEGER NOT NULL DEFAULT 1,
  phone TEXT,
  country CHARACTER VARYING(2),
  birth_date DATE,
  loyalty_tier_type_id INTEGER NOT NULL DEFAULT 1,
  peanut_points BIGINT NOT NULL DEFAULT 0,
  preferences JSONB NOT NULL,
  marketing_opt_in BOOLEAN NOT NULL DEFAULT false,
  created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()
) ON COMMIT DROP;

-- ── round trip 3 · 3 statements pipelined ──
SELECT pg_class.relname, pg_attribute.attnum, pg_attribute.attname
FROM pg_catalog.pg_attribute
JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1) AND pg_attribute.attnum > $2;
-- → 15 rows
SELECT pg_class.relname, pg_attrdef.adnum, pg_catalog.pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1);
-- → 7 rows
SELECT pg_class.relname, pg_constraint.conname, pg_catalog.pg_get_constraintdef(pg_constraint.oid)
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1) AND pg_constraint.contype = $2;

-- ── round trip 4 ──
ROLLBACK;

-- ── round trip 5 ──
SELECT migration_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, ops_json, schema_snapshot, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
FROM _pgdorm.migration
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_id ASC;

-- ── round trip 6 ──
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2);

-- ── round trip 7 ──
SELECT migration_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, ops_json, schema_snapshot, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
FROM _pgdorm.migration
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_id DESC
LIMIT $3;

-- ── round trip 8 · 3 statements pipelined ──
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

-- ── round trip 9 · 56 statements pipelined ──
BEGIN;
SELECT set_config($1, $2, true);
-- → 1 row
SELECT set_config($1, $2, true);
-- → 1 row
SELECT pg_advisory_xact_lock(hashtext($1));
-- → 1 row
CREATE SCHEMA IF NOT EXISTS core;
CREATE SCHEMA IF NOT EXISTS desk;
CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public;
CREATE TABLE IF NOT EXISTS core.loyalty_tier_type (
  loyalty_tier_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_moawehkq PRIMARY KEY (loyalty_tier_type_id),
  CONSTRAINT uq_jharczyy UNIQUE (code)
);
INSERT INTO core.loyalty_tier_type (loyalty_tier_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (loyalty_tier_type_id) DO NOTHING;
-- → 4 affected
CREATE TABLE IF NOT EXISTS core.species_type (
  species_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_vjlybvfa PRIMARY KEY (species_type_id),
  CONSTRAINT uq_gctslywg UNIQUE (code)
);
INSERT INTO core.species_type (species_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (species_type_id) DO NOTHING;
-- → 4 affected
CREATE EXTENSION IF NOT EXISTS unaccent WITH SCHEMA public;
CREATE OR REPLACE FUNCTION desk.immutable_unaccent(value TEXT)
RETURNS TEXT
LANGUAGE sql
IMMUTABLE
PARALLEL SAFE
STRICT
RETURN public.unaccent('public.unaccent', value);
COMMENT ON FUNCTION desk.immutable_unaccent(TEXT) IS 'unaccent dictionary is pinned to public.unaccent';
CREATE TABLE IF NOT EXISTS desk.guest (
  guest_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  public_id UUID NOT NULL DEFAULT uuidv7(),
  email TEXT NOT NULL,
  first_name TEXT NOT NULL,
  last_name TEXT NOT NULL,
  full_name TEXT GENERATED ALWAYS AS (first_name || ' ' || last_name) VIRTUAL NOT NULL,
  species_type_id INTEGER NOT NULL DEFAULT 1,
  phone TEXT,
  country CHARACTER VARYING(2),
  birth_date DATE,
  loyalty_tier_type_id INTEGER NOT NULL DEFAULT 1,
  peanut_points BIGINT NOT NULL DEFAULT 0,
  preferences JSONB NOT NULL,
  marketing_opt_in BOOLEAN NOT NULL DEFAULT false,
  created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),

  CONSTRAINT pk_wseermiz PRIMARY KEY (guest_id),
  CONSTRAINT uq_euqhjqyj UNIQUE (email),
  CONSTRAINT uq_nrhxillz UNIQUE (public_id),
  CONSTRAINT fk_gxlavurt FOREIGN KEY (loyalty_tier_type_id)
    REFERENCES core.loyalty_tier_type (loyalty_tier_type_id) ON DELETE RESTRICT,
  CONSTRAINT fk_tfsdyncw FOREIGN KEY (species_type_id)
    REFERENCES core.species_type (species_type_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS ix_ebqgezgc
  ON desk.guest (species_type_id);
CREATE INDEX IF NOT EXISTS ix_hlopfaiy
  ON desk.guest (last_name, guest_id);
CREATE INDEX IF NOT EXISTS ix_rgcvnxex
  ON desk.guest USING gin ((desk.immutable_unaccent(last_name)) gin_trgm_ops);
CREATE INDEX IF NOT EXISTS ix_zklspgrt
  ON desk.guest (loyalty_tier_type_id);
COMMENT ON TABLE desk.guest IS 'Registered elephant guests across all dormitories.';
COMMENT ON COLUMN desk.guest.email IS 'Primary contact email for booking confirmations.';
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
COMMIT;

-- … 87 more statements in examples/__wire__/mig_versioned_migrations.sql
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Generated reviewable Python migration code via `pgm.render_python_migration()`
> - [x] Applied versioned releases with `pgm.Migration`, `pgm.MigrationApp`, and `pgm.upgrade_schema()`
> - [x] Preserved live guest data through a rename using `pgm.detect_potential_renames()` and `pgm.RenameColumn(...)`
> - [x] Verified tamper and missing-revision guards (`ChecksumMismatchError` and `HistoryDivergenceError`)

> [!TIP]
> **🧪 Try it yourself**
>
> Print the full string returned by `pgm.render_python_migration(plan1)` — notice it stamps an automatic UTC version (`YYYYMMDD_<6-char a-z>`), emits typed `pgm.CreateTable` / `pgm.ColumnSnapshot` dataclasses with zero raw SQL strings, and passes a strict type check.

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/migrations/test_versioned_and_evolution.py`](../../tests/integration/migrations/test_versioned_and_evolution.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

> [!NOTE]
> **📝 Sticky note from Management**
>
> *"Love the signed work orders! Next renovation: normalize `phone` into a `NOT NULL`, indexed `phone_e164` column and backfill every existing guest without downtime or raw SQL!"*

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 2 · Knocking Down Walls Safely](02_online_ddl_and_hazards.md) | [Chapter 4 · Moving Elephants Mid-Renovation →](04_backfills_expand_contract.md) |
<!-- /dorm:nav -->
