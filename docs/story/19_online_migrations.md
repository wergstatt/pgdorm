# Chapter 19 — Renovating While Open

<!-- dorm:hero -->
**Act IV · Chapter 19** · 🕛 Launch Day · 12:00 · ⏱ 9 min read · 🥜🥜🥜🥜◌

`plan_migration()` · `sync_schema()` · `check_drift()` · `CONCURRENTLY` · `NOT VALID`

▶ Run it yourself: [`examples/online_migrations.py`](../../examples/online_migrations.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=launch -->
> *Launch Day, 12:00. The lobby is packed with arriving elephants, and hardware engineering just delivered the new RFID badge scanners.*
>
> **📝 Management:** "Add a unique `badge_code` and a positive `tusk_span_cm` check to `guest` right now — WITHOUT blocking live check-ins!"
>
> **🦒 Gerald (smug):** Easy! Run `ALTER TABLE guest ADD COLUMN ... UNIQUE CHECK (...)` right in production! Wait… why did every checkout request just hang?
>
> **🦛 Otis (worried):** Because a plain `CREATE UNIQUE INDEX` or `ADD CONSTRAINT CHECK` takes an `ACCESS EXCLUSIVE` or `SHARE` lock across the entire table scan! Plan it into online-safe steps instead.

## The mission

Schema changes under live traffic are where careless DDL causes outages. `pgdorm.migrate` (`pgm`) inspects the live PostgreSQL catalog, diffs it against your Python tables, flags destructive hazards, and expands changes into **lock-friendly online steps**:

1. create the canonical `guest` table (plus its lookup tables) via a `pgdm.MigrationTarget` and record the initial revision in `_pgdm`,
2. prove idempotency (`replan.is_empty == True`) and zero catalog drift (`check_drift().in_sync == True`),
3. evolve `desk.guest` with a self-contained online `pgdm.Migration` (the exact output of editing `Guest` in `models.py` and running `pgdorm migration render --title add_badge_and_tusk`, without ever duplicating a `V2` model class) using `CREATE UNIQUE INDEX CONCURRENTLY`, `ADD CONSTRAINT … NOT VALID`, and `VALIDATE CONSTRAINT`, then verify Jumbo's live row via `pgdm.SnapshotTables`.

> [!WARNING]
> **🦒 Gerald's plan**
>
> Run naive blocking `ALTER TABLE` statements at noon: `ADD CONSTRAINT ... CHECK (...)` holds an `ACCESS EXCLUSIVE` lock while scanning every row on disk, queuing every incoming `SELECT`, `INSERT`, and `UPDATE` behind it until connection pools time out.

## 1. One `models.py`, online-safe migration steps

![Blocking ACCESS EXCLUSIVE migration versus online-safe CONCURRENTLY index and NOT VALID then VALIDATE constraint steps](../assets/art/diagrams/online-migration.svg)

Real projects keep **one** canonical `Guest` model in `models.py` — never copy-pasted `V1` / `V2` wrapper classes. When you add `badge_code: Col[str | None] = pgd.col(default=None, unique=pgd.enums.UniqueNulls.DISTINCT)` and `tusk_span_cm` with a `CHECK` constraint to `Guest` and run `pgdorm migration render --title add_badge_and_tusk` (or `pgdorm migration render --offline --title add_badge_and_tusk`), `pgdorm.migrate` emits a self-contained `pgdm.Migration` targeting `desk.guest`:

<!-- dorm:schema Guest -->
```python title="examples/schema/ · Guest"
class Guest(DeskTable, comment="Registered elephant guests across all dormitories."):
    guest_id: Col[int] = pgd.pk()
    public_id: Col[UUID] = pgd.public_id()
    email: Col[Email] = pgd.col(
        unique=True, comment="Primary contact email for booking confirmations."
    )
    first_name: Col[str]
    last_name: Col[str]
    full_name: Col[str] = pgd.generated(mode=pgd.enums.GeneratedMode.VIRTUAL)
    species_type_id: Col[Species] = pgd.col(default=Species.SAVANNA)
    phone: Col[str | None] = pgd.col(default=None)
    country: Col[Country | None] = pgd.col(default=None)
    birth_date: Col[date | None] = pgd.col(default=None)
    loyalty_tier_type_id: Col[LoyaltyTier] = pgd.col(default=LoyaltyTier.CALF)
    peanut_points: Col[int] = pgd.col(default=0)
    reinforced_floor: Col[bool] = pgd.col(default=False)
    extra_peanuts: Col[bool] = pgd.col(default=False)
    mud_bath_access: Col[bool] = pgd.col(default=False)
    pillow: Col[str | None] = pgd.col(default=None)
    marketing_opt_in: Col[bool] = pgd.col(default=False)
    created_at: Col[datetime] = pgd.created_at()

    @classmethod
    def __generated__(cls) -> tuple[pgd.Generated, ...]:
        return (pgd.Generated(cls.full_name, cls.first_name.concat(" ").concat(cls.last_name)),)

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (
            pgd.Index(cls.last_name, cls.guest_id),
            pgd.Index(
                pgd.Index.col(pgd.func("lower", cls.last_name), opclass="gin_trgm_ops"),
                using=pgd.enums.IndexMethod.GIN,
            ),
        )
```
<!-- /dorm:schema -->

## 2. Plan, inspect hazards, apply online, and verify zero drift

All migration primitives live in the dedicated `pgdorm.migrate` namespace:

<!-- dorm:code online_migrations#evolve_schema_online -->
```python title="examples/online_migrations.py · evolve_schema_online" hl_lines="7 13 65 79 97"
async def evolve_schema_online(pool: pgd.Pool) -> None:
    # 1. Initial schema sync creates canonical `guest` (+ lookup tables) and records in `_pgdm`.
    target = pgdm.MigrationTarget(tables=BASE_TABLES, schema="desk", schemas=("core", "desk"))
    rec1 = await pgdm.sync_schema(pool, target, title="init_guests")
    assert rec1 is not None
    print(f"applied {rec1.slug}: status={rec1.migration_status_type_id.name}")
    # => applied <UTC_VER>_init_guests: status=APPLIED

    # Golden rule of schema diffing: immediate re-plan produces zero ops and zero drift.
    replan = await pgdm.plan_migration(pool, target)
    drift1 = await pgdm.check_drift(pool, tables=target, schema="desk")
    print(f"v1 idempotent={replan.is_empty} in_sync={drift1.in_sync}")
    # => v1 idempotent=True in_sync=True

    # Seed live production data before evolving `desk.guest` online.
    await pool.execute(
        pgd.insert(Guest).values(
            Guest(email="jumbo@savanna.org", first_name="Jumbo", last_name="Kalahari")
        )
    )

    # 2. Author a self-contained online migration (the exact shape `pgdorm migration render` emits
    #    after editing `Guest` in `models.py` — no duplicated `V2` model wrapper required).
    m_evolve = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="add_badge_and_tusk",
        ops=(
            pgdm.AddColumn(
                table="desk.guest",
                column=pgdm.ColumnSnapshot(name="badge_code", pg_type="TEXT", nullable=True),
            ),
            pgdm.AddColumn(
                table="desk.guest",
                column=pgdm.ColumnSnapshot(name="tusk_span_cm", pg_type="BIGINT", nullable=True),
            ),
            pgdm.CreateIndex(
                table="desk.guest",
                index=pgdm.IndexSnapshot(
                    name="uq__guest__badge_code",
                    columns=("badge_code",),
                    unique=True,
                    nulls_not_distinct=False,
                ),
            ),
            pgdm.AddCheck(
                table="desk.guest",
                check=pgdm.CheckSnapshot(
                    name="ck__guest__tusk_positive",
                    expr_sql="tusk_span_cm IS NULL OR tusk_span_cm > 0",
                ),
            ),
        ),
    )

    # Compile online plan: expands into CONCURRENTLY index + NOT VALID check + VALIDATE CONSTRAINT.
    plan_v2 = pgdm.compile_plan(m_evolve.ops, schema="desk", title=m_evolve.title, online=True)
    sqls = [step.sql for step in plan_v2.steps if step.sql]
    has_concurrent_idx = any("CREATE UNIQUE INDEX CONCURRENTLY" in s for s in sqls)
    has_not_valid = any("NOT VALID" in s for s in sqls)
    has_validate = any("VALIDATE CONSTRAINT" in s for s in sqls)
    print(
        f"online plan: destructive={plan_v2.has_destructive}, "
        f"concurrent_idx={has_concurrent_idx}, not_valid={has_not_valid}, validate={has_validate}"
    )
    # => online plan: destructive=False, concurrent_idx=True, not_valid=True, validate=True

    # Apply online with lock-timeout retries so brief ACCESS EXCLUSIVE locks never stall traffic.
    applied = await pgdm.upgrade_schema(
        pool,
        (m_evolve,),
        schema="desk",
        policy=pgdm.MigrationPolicy(
            schemas=("core", "desk"),
            lock_policy=pgdm.LockPolicy(lock_timeout="2s", lock_retries=3),
        ),
    )
    assert len(applied) == 1
    print(f"applied {applied[0].slug}: status={applied[0].migration_status_type_id.name}")
    # => applied <UTC_VER>_add_badge_and_tusk: status=APPLIED

    # Query the evolved table using SnapshotTables built from live catalog introspection
    # (no copy-pasted V2 Table class needed).
    live = await pgdm.introspect_schema(pool, "desk")
    hist = pgdm.SnapshotTables(live)
    guest_tbl = hist.table("guest", schema="desk")
    full_name, badge_code, tusk_span_cm = await pool.one(
        pgd.update(guest_tbl)
        .set(badge_code="BADGE-JUMBO", tusk_span_cm=185)
        .where(hist.col("guest", "email", schema="desk") == "jumbo@savanna.org")
        .returning(
            hist.col("guest", "full_name", schema="desk"),
            hist.col("guest", "badge_code", schema="desk"),
            hist.col("guest", "tusk_span_cm", schema="desk"),
        )
    )
    print(f"live row preserved: {full_name} ({badge_code}, {tusk_span_cm}cm)")
    # => live row preserved: Jumbo Kalahari (BADGE-JUMBO, 185cm)
```
<!-- /dorm:code -->

**What just happened**

- `pgdm.sync_schema(pool, target, ...)` creates `guest` and tracks the initial revision in pgdorm's internal migration ledger (`status=APPLIED`).
- Immediately re-planning against `target` returns `is_empty=True`, and `pgdm.check_drift(...)` confirms `in_sync=True` — the golden rule of trustworthy schema diffing.
- When compiling `m_evolve.ops` with `online=True`, `pgdm.compile_plan(...)` automatically breaks the changes into PostgreSQL's zero-downtime choreography:
  1. `ADD COLUMN` for nullable columns (metadata-only, though it still acquires a brief `ACCESS EXCLUSIVE` lock),
  2. `CREATE UNIQUE INDEX CONCURRENTLY` (builds the index without blocking reads or writes),
  3. `ADD CONSTRAINT "ck__guest__tusk_positive" CHECK (...) NOT VALID` (metadata-only brief `ACCESS EXCLUSIVE` lock; enforces for all *new* writes immediately without scanning existing rows),
  4. `VALIDATE CONSTRAINT "ck__guest__tusk_positive"` (scans existing rows under a lighter `SHARE UPDATE EXCLUSIVE` lock so live traffic keeps flowing!).
- Because even brief `ACCESS EXCLUSIVE` locks queue behind long-running queries, `pgdorm.migrate` guards DDL execution with `pgdm.MigrationPolicy(lock_policy=pgdm.LockPolicy(lock_timeout="2s", lock_retries=3))` and `statement_timeout="30s"` so a migration never stalls your lobby.
- Jumbo's live row survives intact and immediately accepts `badge_code="BADGE-JUMBO"` and `tusk_span_cm=185` via a frozen `pgdm.SnapshotTables` handle built straight from the introspected catalog.

> [!TIP]
> **🦛 Otis's basement: why `CONCURRENTLY` steps run outside transactions**
>
> PostgreSQL forbids `CREATE INDEX CONCURRENTLY` inside a `BEGIN … COMMIT` block. `pgdm.sync_schema()` understands which migration steps are transactional and which must execute autocommit, orchestrating each step in order while keeping the `_pgdm` migration ledger accurate.

## What PostgreSQL actually received

<!-- dorm:wire online_migrations -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 123 statements in 27 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 3 statements pipelined ──
SELECT oid, nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1);
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relkind, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity, pg_class.relispartition
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2);
SELECT extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 4 rows

-- ── round trip 2 · 8 statements pipelined ──
BEGIN;
CREATE TEMP TABLE guest (
  guest_id BIGINT,
  public_id UUID DEFAULT uuidv7(),
  email TEXT,
  first_name TEXT,
  last_name TEXT,
  full_name TEXT GENERATED ALWAYS AS (first_name || ' ' || last_name) VIRTUAL,
  species_type_id INTEGER DEFAULT 1,
  phone TEXT,
  country VARCHAR(2),
  birth_date DATE,
  loyalty_tier_type_id INTEGER DEFAULT 1,
  peanut_points BIGINT DEFAULT 0,
  reinforced_floor BOOLEAN DEFAULT false,
  extra_peanuts BOOLEAN DEFAULT false,
  mud_bath_access BOOLEAN DEFAULT false,
  pillow TEXT,
  marketing_opt_in BOOLEAN DEFAULT false,
  created_at TIMESTAMPTZ DEFAULT now()
) ON COMMIT DROP;
CREATE INDEX _pgd_cix_0_1
  ON pg_temp.guest USING gin ((lower(last_name)) gin_trgm_ops);
SELECT pg_class.relname, pg_attribute.attnum, pg_attribute.attname, pg_attribute.attgenerated
FROM pg_catalog.pg_attribute
JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
WHERE pg_class.relpersistence = $1 AND pg_class.relname = ANY($2) AND pg_attribute.attnum > $3;
-- → 18 rows
SELECT pg_class.relname, pg_attrdef.adnum, pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
WHERE pg_class.relpersistence = $1 AND pg_class.relname = ANY($2);
-- → 10 rows
SELECT pg_class.relname, pg_constraint.conname, pg_get_constraintdef(pg_constraint.oid, $1)
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
WHERE pg_class.relpersistence = $2 AND pg_class.relname = ANY($3);
SELECT tbl_rel.relname AS tbl_relname, idx_rel.relname AS idx_relname, pg_index.indisunique, pg_index.indnullsnotdistinct, idx_rel.reloptions, pg_get_indexdef(pg_index.indexrelid)
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS tbl_rel ON pg_index.indrelid = tbl_rel.oid
JOIN pg_catalog.pg_class AS idx_rel ON pg_index.indexrelid = idx_rel.oid
WHERE tbl_rel.relpersistence = $1 AND tbl_rel.relname = ANY($2);
-- → 1 row
COMMIT;

-- ── round trip 3 · 2 statements pipelined ──
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, started_at, finished_at, duration_ms, error_detail
FROM _pgdm.migration_record
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_record_id DESC
LIMIT $3;
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, started_at, finished_at, duration_ms, error_detail
FROM _pgdm.migration_record
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_record_id DESC
LIMIT $3;

-- ── round trip 4 · 3 statements pipelined ──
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

-- ── round trip 5 · 18 statements pipelined ──
BEGIN;
SELECT set_config($1, $2, $3), set_config($4, $5, $6), pg_advisory_xact_lock(hashtext($7)), pg_advisory_xact_lock(hashtext($8));
-- → 1 row
CREATE SCHEMA IF NOT EXISTS core;
CREATE SCHEMA IF NOT EXISTS desk;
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
-- → 13 affected
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4
FROM unnest($1, $2, $3, $4, $5) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, ord)
ORDER BY u.ord;
-- → 13 affected
COMMIT;

-- ── round trip 6 · 3 statements pipelined ──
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

-- ── round trip 7 · 7 statements pipelined ──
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
SELECT pg_constraint.conrelid, pg_constraint.conname, pg_constraint.contype, pg_constraint.conkey, pg_constraint.confrelid, pg_constraint.confkey, pg_constraint.convalidated, pg_constraint.conenforced, pg_constraint.condeferrable, pg_constraint.condeferred, pg_constraint.conperiod, pg_get_constraintdef(pg_constraint.oid, $1), ref_ns.nspname AS ref_schema, ref_cls.relname AS ref_table
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
LEFT JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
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

-- … 79 more statements in examples/__wire__/online_migrations.sql
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Synced and tracked versioned migrations with `pgdm.sync_schema()`
> - [x] Verified idempotency and zero catalog drift with `pgdm.plan_migration()` and `pgdm.check_drift()`
> - [x] Expanded schema evolution into `CREATE UNIQUE INDEX CONCURRENTLY` + `NOT VALID` + `VALIDATE CONSTRAINT`
> - [x] Evolved a live table with zero downtime and preserved existing production rows

> [!TIP]
> **🧪 Try it yourself**
>
> After `evolve_schema_online` finishes, try updating Jumbo's badge with `tusk_span_cm=-5`. Watch PostgreSQL's newly validated `ck__guest__tusk_positive` constraint reject it with `pgd.CheckViolationError`.

> [!TIP]
> **🏗️ Want the full 8-chapter migration story?**
>
> This chapter is the Launch Day introduction to `pgdorm.migrate`. For the complete Year 2 journey — `pg_catalog` introspection, `baseline_schema()`, three-way `check_drift()`, Mode B versioned `MigrationApp` & checksums, `RunPython` Expand-Contract backfills, lock-timeout retries, PgBouncer leases, self-healing crash recovery, `SyncTypeTable` / RLS, the `pgdorm` CLI in CI, and legacy schema adoption — continue into **[The Renovations (Migrations Story)](../migrations/index.md)**!

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/migrations/test_sync_lifecycle.py`](../../tests/integration/migrations/test_sync_lifecycle.py) · [`tests/integration/migrations/test_online_ddl_and_hazards.py`](../../tests/integration/migrations/test_online_ddl_and_hazards.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

> [!NOTE]
> **📝 Sticky note from Management**
>
> *"18:00. Launch survived! Before you clock off, hand Otis a test suite that locks in our 1-RTT budgets, our index choices, our SQL tags, and our schema diagram so nothing ever regresses!"*

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 18 · The Booking Desk API](18_web_api_and_telemetry.md) | [Epilogue →](epilogue.md) |
<!-- /dorm:nav -->
