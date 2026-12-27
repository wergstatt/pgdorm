# Chapter 3 — Signed Work Orders

<!-- dorm:hero -->
**Renovations · Act II · Chapter 3** · 🕛 Year 2 · Summer · 09:00 · ⏱ 13 min read · 🥜🥜🥜◌◌

`Migration` · `MigrationApp` · `upgrade_schema()` · `render_python_migration()` · `ChecksumMismatchError`

▶ Run it yourself: [`examples/mig_versioned_migrations.py`](../../examples/mig_versioned_migrations.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=desk -->
> *Year 2 · Summer, 09:00. The hostel now runs staging, Lisbon production, and Porto production. Management pins a red folder to the check-in desk.*
>
> **📝 Management:** "NO MORE AD-HOC SYNCS IN PRODUCTION! EVERY SCHEMA CHANGE MUST BE A SIGNED, REVIEWED WORK ORDER IN GIT — AND DON'T LOSE PIP'S NUMBER WHEN YOU RENAME `phone` TO `contact_phone`!"
>
> **🦒 Gerald (smug):** Easy! I'll just edit `0002` in place after we deploy it to staging if I notice a typo!
>
> **🦛 Otis (worried):** Touch an applied migration's ops and `_pgdm`'s MD5 `UUID` checksum check halts immediately with `ChecksumMismatchError`. Work orders are append-only!

## The mission

Declarative `sync_schema()` (Mode A) is unbeatable for local development and simple services, but multi-environment production teams want **immutable, code-reviewed releases** committed to version control. Mode B gives you typed Python `pgdm.Migration` modules bundled in a `pgdm.MigrationApp`:

1. plan and render Python migration modules offline from a single `models.py` with `app.plan_offline()` and `pgdm.render_python_migration()` (`pgdorm migration render --offline`), loading directories or packages via `pgdm.discover_migrations(Path | str)`,
2. apply versioned releases with `pgdm.upgrade_schema()` (`pgdorm migration upgrade`, `mode=VERSIONED`),
3. replay committed migrations offline via `pgdm.replay_migrations_to_snapshot()`, catch accidental drop+recreate renames with `pgdm.detect_potential_renames()`, author explicit `pgdm.RenameColumn(...)` and `pgdm.CreatePolicy(...)` ops, and run typed `pgdm.RunPython` backfills against frozen `pgdm.SnapshotTables` / `pgdm.historical_table()` handles so historical migrations keep running when `models.py` evolves,
4. verify tamper-proof history via `pgdm.ChecksumMismatchError`, `pgdm.HistoryDivergenceError`, and `pgdm.verify_migration_chain()`.

> [!WARNING]
> **🦒 Gerald's plan**
>
> Let an auto-differ blindly emit `DROP COLUMN phone` + `ADD COLUMN contact_phone`, wiping every guest's phone number — or silently rewrite an already-deployed migration file so staging and production diverge forever.

## 1. One `models.py` + offline incremental rendering (`--offline`)

You always keep **one** `models.py` in your repository — edit `Guest` in place (for example, renaming `phone` to `contact_phone` and adding `badge_code`), then render the incremental migration straight from your committed migration history without ever copying `V2` model classes:

```bash
pgdorm migration render --offline \
  --rename desk.guest.phone=contact_phone \
  --title rename_phone_and_add_badge \
  --dir app/migrations
```

Under the hood, `pgdorm migration render --offline` (and `app.plan_offline()`) replays your committed `Migration` chain into a `SchemaSnapshot` via `pgdm.replay_migrations_to_snapshot()`, diffs it against your current `models.py`, applies any `--rename` overrides, and emits a self-contained Python `pgdm.Migration` file (including pretty multi-line `pgdm.CreatePolicy(...)` definitions). When you need PostgreSQL's own expression canonicalization for complex `CHECK` or partial-index expressions, drop `--offline` and point `pgdorm migration render` at a local dev database.

## 2. Rendering & applying an initial `Migration` offline

`app.plan_offline(from_empty=True)` and `pgdm.render_python_migration(plan)` format a clean, self-contained Python `pgdm.Migration(...)` value indexed automatically by UTC millisecond (`YYYYMMDD_<6-char a-z>`, paired with a bounded 40-char title slug `YYYYMMDD_<6-char>_<slug>`) with zero database round trip before review:

<!-- dorm:code mig_versioned_migrations#render_and_apply_versioned -->
```python title="examples/mig_versioned_migrations.py · render_and_apply_versioned" hl_lines="9 16"
async def render_and_apply_versioned(pool: pgd.Pool) -> list[pgdm.Migration]:
    # 1. Plan the initial migration offline from a single models.py Registry (zero DB needed)
    #    and render a reviewable Python Migration constant for Git.
    app = pgdm.MigrationApp(pgd.Registry(*BASE_TABLES))
    plan1 = app.plan_offline(from_empty=True, title="init_guests")
    rendered = pgdm.render_python_migration(plan1, var_name="M_INIT_GUESTS")
    first_line = next(ln for ln in rendered.splitlines() if ln.startswith("M_INIT_GUESTS"))
    print(f"rendered: {first_line}")
    # => rendered: M_INIT_GUESTS = pgdm.Migration(

    m_init = pgdm.Migration(version=plan1.version, title=plan1.title, ops=plan1.ops)
    applied = await pgdm.upgrade_schema(
        pool, (m_init,), schema="desk", policy=pgdm.MigrationPolicy(schemas=("core", "desk"))
    )
    print(f"applied init: {[(r.slug, r.migration_mode_type_id.name) for r in applied]}")
    # => applied init: [('<UTC_VER>_init_guests', 'VERSIONED')]

    # Seed a live Guest row before renaming `phone` -> `contact_phone` and backfilling badges.
    await pool.execute(
        pgd.insert(Guest).values(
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

## 3. Offline replay, explicit renames & frozen `SnapshotTables` backfills

Replaying committed revisions with `pgdm.replay_migrations_to_snapshot()` reconstructs the exact schema at any point in history with zero database connection. Pair it with `pgdm.detect_potential_renames()` to catch accidental drop+add renames, and build frozen `pgdm.SnapshotTables` / `pgdm.historical_table()` handles for `pgdm.RunPython` data backfills so historical migrations keep running cleanly even after later PRs rename or drop columns in live `models.py`:

<!-- dorm:code mig_versioned_migrations#offline_replay_rename_and_backfill -->
```python title="examples/mig_versioned_migrations.py · offline_replay_rename_and_backfill" hl_lines="35 88 90"
async def offline_replay_rename_and_backfill(
    pool: pgd.Pool, migrations: list[pgdm.Migration]
) -> list[pgdm.Migration]:
    # 2. Author an explicit RenameColumn + additive badge_code + RLS policy migration.
    m_init = migrations[0]
    m_rename = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="rename_phone_and_add_badge",
        ops=(
            pgdm.RenameColumn(table="guest", old_name="phone", new_name="contact_phone"),
            pgdm.AddColumn(
                table="guest",
                column=pgdm.ColumnSnapshot(name="badge_code", pg_type="TEXT", nullable=True),
            ),
            pgdm.EnableRls(table="desk.guest", force=True),
            pgdm.CreatePolicy(
                table="desk.guest",
                name="p_guest_tenant",
                using=pgd.lit(True),
            ),
        ),
    )

    # Replay committed migrations offline (the engine behind `pgdorm migration render --offline`)
    # so rename detection and historical backfill tables need zero duplicated model wrappers.
    before_snap = pgdm.replay_migrations_to_snapshot(
        (m_init,), schema="desk", schemas=("core", "desk")
    )
    after_snap = pgdm.replay_migrations_to_snapshot(
        (m_init, m_rename), schema="desk", schemas=("core", "desk")
    )
    candidates = pgdm.detect_potential_renames(before_snap, after_snap)
    assert len(candidates) > 0
    print(f"offline replay rename hints: {candidates}")
    # => offline replay rename hints: (('desk.guest', 'phone', 'contact_phone'),)

    # Build a frozen historical Table from the replayed snapshot for RunPython backfills —
    # immune to any future column renames or drops in live models.py.
    hist = pgdm.SnapshotTables.from_migrations(
        (m_init, m_rename), schema="desk", schemas=("core", "desk")
    )
    guest_at_m2 = pgdm.historical_table(after_snap, "guest", schema="desk")
    assert guest_at_m2.__pg_table__ == hist.table("guest", schema="desk").__pg_table__

    async def backfill_badge_codes(tx: pgd.Transaction) -> None:
        first_col = hist.col("guest", "first_name", schema="desk")
        phone_col = hist.col("guest", "contact_phone", schema="desk")
        badge_expr = (
            pgd.func("upper", first_col, returns=str)
            .concat("-")
            .concat(
                pgd.func(
                    "right",
                    pgd.coalesce(phone_col, "000"),
                    pgd.lit(3, pg_type=pgd.Int4),
                    returns=str,
                )
            )
        )
        await tx.execute(
            pgd.update(guest_at_m2)
            .set(badge_code=badge_expr)
            .where(hist.col("guest", "badge_code", schema="desk").is_null())
        )

    m_backfill = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="backfill_guest_badges",
        ops=(pgdm.RunPython(name="backfill_badge_codes", fn=backfill_badge_codes),),
    )

    chain = [m_init, m_rename, m_backfill]
    applied = await pgdm.upgrade_schema(
        pool,
        chain,
        schema="desk",
        policy=pgdm.MigrationPolicy(schemas=("core", "desk"), allow_breaking=True),
    )
    contact_phone, badge_code = await pool.one(
        pgd.select(guest_at_m2)
        .columns(
            hist.col("guest", "contact_phone", schema="desk"),
            hist.col("guest", "badge_code", schema="desk"),
        )
        .where(hist.col("guest", "email", schema="desk") == "pip@borneo.org")
    )
    print(f"upgraded={[r.slug for r in applied]}")
    # => upgraded=['<UTC_VER>_rename_phone_and_add_badge', '<UTC_VER>_backfill_guest_badges']
    print(f"preserved={contact_phone!r} badge={badge_code!r}")
    # => preserved='+60-89-555-010' badge='PIP-010'
    return chain
```
<!-- /dorm:code -->

## 4. Checksum & history-divergence guards

Every applied `Migration` stores a deterministic 128-bit MD5 `UUID` `checksum` of `(version, ops)` in `_pgdm.migration_record` (so fixing a typo in `title` never breaks deploys, while tampering with `ops` halts immediately). `MigrationApp` and `upgrade_schema()` also enforce strictly increasing UTC version order with zero duplicate or retroactive insertions:

<!-- dorm:code mig_versioned_migrations#checksum_and_divergence_guards -->
```python title="examples/mig_versioned_migrations.py · checksum_and_divergence_guards" hl_lines="19 28 35"
async def checksum_and_divergence_guards(pool: pgd.Pool, migrations: list[pgdm.Migration]) -> None:
    m_init, m_rename, m_backfill = migrations

    # Editing an already-applied migration trips ChecksumMismatchError.
    tampered = pgdm.Migration(
        version=m_rename.version,
        title=m_rename.title,
        ops=(pgdm.RenameColumn(table="guest", old_name="phone", new_name="primary_phone"),),
    )
    try:
        await pgdm.upgrade_schema(
            pool,
            (m_init, tampered, m_backfill),
            schema="desk",
            policy=pgdm.MigrationPolicy(schemas=("core", "desk"), allow_breaking=True),
        )
    except pgdm.ChecksumMismatchError as exc:
        print(f"checksum guard: {type(exc).__name__}")
        # => checksum guard: ChecksumMismatchError

    # Dropping an applied migration from the list trips HistoryDivergenceError.
    try:
        await pgdm.upgrade_schema(
            pool, (m_init,), schema="desk", policy=pgdm.MigrationPolicy(schemas=("core", "desk"))
        )
    except pgdm.HistoryDivergenceError as exc:
        print(f"divergence guard: {type(exc).__name__}")
        # => divergence guard: HistoryDivergenceError

    # Re-running the authentic list is a clean 0-op no-op.
    noop = await pgdm.upgrade_schema(
        pool, migrations, schema="desk", policy=pgdm.MigrationPolicy(schemas=("core", "desk"))
    )
    print(f"re-run applied={len(noop)}")
    # => re-run applied=0
```
<!-- /dorm:code -->

> [!TIP]
> **🦛 Otis's basement: pre-baseline skips & opinionated UTC versions**
>
> When adopting a database that already matches an existing revision, pass `pgdm.baseline_schema(..., as_of=M_BASE)` (or `pgdorm baseline --as-of <version>`). `pgdm.upgrade_schema()` automatically skips every migration at or before the baseline version and applies only newer revisions.
>
> Every migration version is a canonical UTC millisecond stamp (`YYYYMMDD_<6-char base-26 ms>`, lossless bijection to UTC ms), titles slugify to `<= 40` characters, and `MigrationApp.migrations` keeps history strictly linear.

## 5. Discovering & verifying Python migration chains

`pgdorm migration render` writes a pure Python `pgdm.Migration` module with deterministic MD5-UUID checksums. `pgdm.discover_migrations(path_or_package)` loads every `.py` revision in UTC version order, and `pgdm.verify_migration_chain()` verifies monotonic versions and adjacent snapshot-hash continuity:

<!-- dorm:code mig_versioned_migrations#python_migration_files_and_chain_verification -->
```python title="examples/mig_versioned_migrations.py · python_migration_files_and_chain_verification" hl_lines="38"
def python_migration_files_and_chain_verification(migrations: list[pgdm.Migration]) -> None:
    # Render pure-DDL Python migration files (including CreatePolicy), discover from disk,
    # and verify linear chain order.
    m_init, m_rename = migrations[0], migrations[1]
    p_init = pgdm.compile_plan(
        m_init.ops, schema="desk", version=m_init.version, title=m_init.title
    )
    p_rename = pgdm.compile_plan(
        m_rename.ops, schema="desk", version=m_rename.version, title=m_rename.title
    )
    rendered_rename = pgdm.render_python_migration(p_rename, var_name="MIGRATION")
    assert "pgdm.CreatePolicy(" in rendered_rename
    with tempfile.TemporaryDirectory() as tmp_dir:
        migs_dir = Path(tmp_dir)
        (migs_dir / f"{p_init.slug}.py").write_text(
            pgdm.render_python_migration(p_init, var_name="MIGRATION"), encoding="utf-8"
        )
        (migs_dir / f"{p_rename.slug}.py").write_text(rendered_rename, encoding="utf-8")
        discovered = pgdm.discover_migrations(migs_dir)
        pgdm.verify_migration_chain(discovered)

    # Self-contained comment ops compile cleanly from literal table/column identifiers.
    comment_plan = pgdm.compile_plan(
        (
            pgdm.SetComment(
                table="desk.guest",
                column="contact_phone",
                comment="Primary guest contact phone",
            ),
        ),
        schema="desk",
    )
    assert any(s.sql and "COMMENT ON COLUMN" in s.sql for s in comment_plan.steps)
    policy_steps = [
        s.op_kind for s in p_rename.steps if "rls" in s.op_kind or "policy" in s.op_kind
    ]
    print(f"python files={len(discovered)} rls_steps={policy_steps}")
    # => python files=2 rls_steps=['enable_rls', 'force_rls', 'create_policy']
```
<!-- /dorm:code -->

## 6. Production project layout, Mode A vs Mode B & deploys

### Choosing Mode A (`sync_schema`) vs Mode B (`upgrade_schema`)

| Situation | Recommended Mode | Why |
| :--- | :--- | :--- |
| Local dev, prototypes, test schemas, ephemeral review apps | **Mode A (`pgdorm sync --title ...`)** | Zero migration files; diffs live `pg_catalog` against `models.py` directly |
| Production services, multi-step expand-contract, data backfills, column renames | **Mode B (`pgdorm migration upgrade`)** | Reviewed, immutable, MD5-UUID-checksummed `pgdm.Migration` history |

### Recommended directory layout (Mode B)

```text
app/
├── models.py                              # Single live source of truth (current pgd.Table classes)
└── migrations/
    ├── __init__.py                        # Exports `APP = pgdm.MigrationApp(SCHEMA, migrations=pgdm.discover_migrations(Path(__file__).parent))`
    ├── 20261203_fxkrmq_initial.py         # Rendered via `pgdorm migration render --from-empty --title initial --dir app/migrations`
    ├── 20261204_ajkmnp_add_badge.py       # Rendered via `pgdorm migration render --offline --title add_badge --dir app/migrations`
    └── 20261204_bkmqpt_backfill.py        # Created via `pgdorm migration new` using `SnapshotTables` inside `RunPython`
```

Point `[tool.pgdorm]` in `pyproject.toml` at your app once:

```toml
[tool.pgdorm]
app = "myapp.db:APP"
```

### Self-contained snapshot ops vs. model-class-bound ops

> [!IMPORTANT]
> **Why committed Mode B migrations stay self-contained:**
> In a real repository with a single `app/models.py`, **never** import live `models.py` classes inside old migrations — if a later PR renames or drops a column on `models.py`, every historical migration referencing that class would break or change its MD5 `UUID` checksum (`ChecksumMismatchError`).
>
> Instead, generate each revision with `pgdorm migration render --title "..." --dir app/migrations` (or add `--offline` to replay committed migrations without a DB): it stamps a monotonic UTC version automatically and emits **self-contained** ops (`pgdm.TableSnapshot.from_dict(...)`, literal table/column names, and pretty multi-line `pgdm.CreatePolicy(...)`). For `pgdm.RunPython` data backfills, query through `pgdm.SnapshotTables.from_migrations(...)` or `pgdm.historical_table(...)` so historical scripts stay permanently decoupled from future `models.py` edits.

### Running upgrades in CI / deploy & multi-replica startup

Run `pgdorm migration upgrade` as a dedicated **pre-deploy release step** (Kubernetes `Job`, GitLab CI deploy stage, or Fly/Render `release_command`) rather than inside every web worker's startup:

```bash
pgdorm migration upgrade --dsn "$DATABASE_URL"
```

Configure lock timeouts and retries via `pgdm.MigrationPolicy(lock_policy=pgdm.LockPolicy(lock_timeout="2s", lock_retries=3))` on `MigrationApp(..., policy=...)` or `upgrade_schema(..., policy=...)`. If multiple replicas *do* invoke `upgrade_schema()` concurrently, `_pgdm.migration_record` acquires a database-backed lease (`MigrationLockError` on contention, configurable via `LockPolicy(lease_seconds=...)`) so two runners never double-apply the same revision.

## What PostgreSQL actually received

<!-- dorm:wire mig_versioned_migrations -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 92 statements in 24 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 2 statements pipelined ──
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, started_at, finished_at, duration_ms, error_detail
FROM _pgdm.migration_record
WHERE target_schema = $1
ORDER BY migration_record_id ASC;
SELECT src_ns.nspname, src_cls.relname, pg_constraint.conname, ref_ns.nspname, ref_cls.relname
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class AS src_cls ON pg_constraint.conrelid = src_cls.oid
JOIN pg_catalog.pg_namespace AS src_ns ON src_cls.relnamespace = src_ns.oid
JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid;
-- → 9 rows

-- ── round trip 2 · 3 statements pipelined ──
UPDATE _pgdm.migration_record
SET
  migration_status_type_id = $1,
  finished_at = $2,
  locked_by = $3,
  lease_expires_at = $4,
  error_detail = $5
WHERE target_schema = $6 AND migration_status_type_id = $7 AND lease_expires_at < $8
RETURNING backend_pid;
INSERT INTO _pgdm.migration_record (target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, finished_at, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, pg_backend_pid(), $13, $14, $15)
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, started_at, finished_at, duration_ms, error_detail;
-- → 1 row
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES (currval(pg_get_serial_sequence($1, $2)), $3, $4, $5, $6);
-- → 1 affected

-- ── round trip 3 · 19 statements pipelined ──
BEGIN;
SELECT set_config($1, $2, $3), set_config($4, $5, $6), pg_advisory_xact_lock(hashtext($7)), pg_advisory_xact_lock(hashtext($8));
-- → 1 row
CREATE SCHEMA IF NOT EXISTS core;
CREATE SCHEMA IF NOT EXISTS desk;
CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public;
CREATE TABLE IF NOT EXISTS core.loyalty_tier_type (
  loyalty_tier_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk__loyalty_tier_type__loyalty_tier_type_id__wejhoz PRIMARY KEY (loyalty_tier_type_id),
  CONSTRAINT uq__loyalty_tier_type__code__wtuxls UNIQUE (code)
);
INSERT INTO core.loyalty_tier_type (loyalty_tier_type_id, code)
SELECT u.loyalty_tier_type_id, u.code
FROM UNNEST($1::INTEGER[], $2::TEXT[]) AS u(loyalty_tier_type_id, code)
ON CONFLICT (loyalty_tier_type_id) DO NOTHING;
-- → 4 affected
CREATE TABLE IF NOT EXISTS core.species_type (
  species_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk__species_type__species_type_id__cpzxhf PRIMARY KEY (species_type_id),
  CONSTRAINT uq__species_type__code__esgpov UNIQUE (code)
);
INSERT INTO core.species_type (species_type_id, code)
SELECT u.species_type_id, u.code
FROM UNNEST($1::INTEGER[], $2::TEXT[]) AS u(species_type_id, code)
ON CONFLICT (species_type_id) DO NOTHING;
-- → 4 affected
CREATE TABLE IF NOT EXISTS desk.guest (
  guest_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  public_id UUID NOT NULL DEFAULT uuidv7(),
  email TEXT NOT NULL,
  first_name TEXT NOT NULL,
  last_name TEXT NOT NULL,
  full_name TEXT GENERATED ALWAYS AS (first_name || ' ' || last_name) VIRTUAL NOT NULL,
  species_type_id INTEGER NOT NULL DEFAULT 1,
  phone TEXT,
  country VARCHAR(2),
  birth_date DATE,
  loyalty_tier_type_id INTEGER NOT NULL DEFAULT 1,
  peanut_points BIGINT NOT NULL DEFAULT 0,
  reinforced_floor BOOLEAN NOT NULL DEFAULT false,
  extra_peanuts BOOLEAN NOT NULL DEFAULT false,
  mud_bath_access BOOLEAN NOT NULL DEFAULT false,
  pillow TEXT,
  marketing_opt_in BOOLEAN NOT NULL DEFAULT false,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),

  CONSTRAINT pk__guest__guest_id__gufdoh PRIMARY KEY (guest_id),
  CONSTRAINT uq__guest__public_id__hyisfx UNIQUE (public_id),
  CONSTRAINT uq__guest__email__odgmks UNIQUE (email),
  CONSTRAINT fk__guest__species_type_id__species_type__frdzot FOREIGN KEY (species_type_id)
    REFERENCES core.species_type (species_type_id) ON DELETE RESTRICT,
  CONSTRAINT fk__guest__loyalty_tier_type_id__loyalty_tier_type__fxlbek FOREIGN KEY (loyalty_tier_type_id)
    REFERENCES core.loyalty_tier_type (loyalty_tier_type_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS ix__guest__last_name__guest_id__itmxwe
  ON desk.guest (last_name, guest_id);
CREATE INDEX IF NOT EXISTS ix__guest__lower_last_name__hmjhzq
  ON desk.guest USING gin ((lower(last_name)) gin_trgm_ops);
CREATE INDEX IF NOT EXISTS ix__guest__species_type_id__mmndyd
  ON desk.guest (species_type_id);
CREATE INDEX IF NOT EXISTS ix__guest__loyalty_tier_type_id__riitvz
  ON desk.guest (loyalty_tier_type_id);
COMMENT ON TABLE desk.guest IS 'Registered elephant guests across all dormitories.';
COMMENT ON COLUMN desk.guest.email IS 'Primary contact email for booking confirmations.';
INSERT INTO _pgdm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms, error_detail)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5, u.c6, u.c7, u.c8, u.c9, u.c10
FROM unnest($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, c6, c7, c8, c9, c10, ord)
ORDER BY u.ord;
-- → 14 affected
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4
FROM unnest($1, $2, $3, $4, $5) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, ord)
ORDER BY u.ord;
-- → 14 affected
COMMIT;

-- ── round trip 4 · 3 statements pipelined ──
SELECT oid, nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1);
-- → 2 rows
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relkind, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity, pg_class.relispartition
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2);
-- → 3 rows
SELECT extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 4 rows

-- ── round trip 5 · 7 statements pipelined ──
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
-- → 22 rows
SELECT pg_attrdef.adrelid, pg_attrdef.adnum, pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1);
-- → 10 rows
SELECT pg_constraint.conrelid, pg_constraint.conname, pg_constraint.contype, pg_constraint.conkey, pg_constraint.confrelid, pg_constraint.confkey, pg_constraint.convalidated, pg_constraint.conenforced, pg_constraint.condeferrable, pg_constraint.condeferred, pg_constraint.conperiod, pg_get_constraintdef(pg_constraint.oid, $1)
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($2) AND pg_constraint.conparentid = $3;
-- → 27 rows
SELECT pg_index.indrelid, idx_rel.relname, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_index.indnullsnotdistinct, idx_rel.reloptions, pg_get_indexdef(pg_index.indexrelid)
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS tbl_rel ON pg_index.indrelid = tbl_rel.oid
JOIN pg_catalog.pg_namespace ON tbl_rel.relnamespace = pg_namespace.oid
JOIN pg_catalog.pg_class AS idx_rel ON pg_index.indexrelid = idx_rel.oid
WHERE pg_namespace.nspname = ANY($1);
-- → 11 rows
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
-- → 2 rows

-- ── round trip 6 · 2 statements pipelined ──
UPDATE _pgdm.migration_record
SET
  migration_status_type_id = $1,
  finished_at = $2,
  locked_by = $3,
  lease_expires_at = $4,
  duration_ms = $5,
  after_snapshot_hash = $6
WHERE migration_record_id = $7 AND migration_status_type_id = $8
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, started_at, finished_at, duration_ms, error_detail;
-- → 1 row
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES ($1, $2, $3, $4, $5);
-- → 1 affected

-- ── round trip 7 ──
INSERT INTO desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14);
-- → 1 affected

-- ── round trip 8 · 2 statements pipelined ──
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, started_at, finished_at, duration_ms, error_detail
FROM _pgdm.migration_record
WHERE target_schema = $1
ORDER BY migration_record_id ASC;
-- → 1 row
SELECT src_ns.nspname, src_cls.relname, pg_constraint.conname, ref_ns.nspname, ref_cls.relname
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class AS src_cls ON pg_constraint.conrelid = src_cls.oid
JOIN pg_catalog.pg_namespace AS src_ns ON src_cls.relnamespace = src_ns.oid
JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid;
-- → 11 rows

-- ── round trip 9 · 3 statements pipelined ──
UPDATE _pgdm.migration_record
SET
  migration_status_type_id = $1,
  finished_at = $2,
  locked_by = $3,
  lease_expires_at = $4,
  error_detail = $5
WHERE target_schema = $6 AND migration_status_type_id = $7 AND lease_expires_at < $8
RETURNING backend_pid;
INSERT INTO _pgdm.migration_record (target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, finished_at, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, pg_backend_pid(), $13, $14, $15)
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, started_at, finished_at, duration_ms, error_detail;
-- → 1 row
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES (currval(pg_get_serial_sequence($1, $2)), $3, $4, $5, $6);
-- → 1 affected

-- … 50 more statements in examples/__wire__/mig_versioned_migrations.sql
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Generated Python migration modules (`pgdm.render_python_migration()`, `pgdm.discover_migrations(Path)`, `pgdm.verify_migration_chain()`)
> - [x] Applied versioned releases with `pgdm.Migration`, `pgdm.MigrationApp`, and `pgdm.upgrade_schema()`
> - [x] Preserved live guest data through a rename using `pgdm.detect_potential_renames()` and `pgdm.RenameColumn(...)`
> - [x] Verified tamper and missing-revision guards (`ChecksumMismatchError`, `HistoryDivergenceError`) and typed RLS ops (`EnableRls`, `CreatePolicy`)

> [!TIP]
> **🧪 Try it yourself**
>
> Print the full string returned by `pgdm.render_python_migration(plan1)` — notice it stamps an automatic UTC version (`YYYYMMDD_<6-char a-z>`), emits typed `pgdm.CreateTable` / `pgdm.ColumnSnapshot` dataclasses, and passes a strict type check.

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
