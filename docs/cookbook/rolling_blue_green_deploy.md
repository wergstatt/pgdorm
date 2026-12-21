# Rolling Blue/Green Deploy

**Problem:** During a zero-downtime Kubernetes or blue/green rollout, **green** pods boot first and apply the latest expand-phase migration (`m2`). While traffic drains, an older **blue** pod restarts with only `[m1]` in its image. By default, strict history verification rejects the older pod to prevent accidental schema divergence — and meanwhile, your CI pipeline must verify that the live PostgreSQL catalog still matches the applied ledger.

---

## Architecture at a glance

- **`MigrationApp(registry, migrations_dir=...)`** binds your managed schemas, tables, and migration directory into one deployable unit.
- **`upgrade_schema(..., allow_newer_migrations=True)`** permits older blue pods to boot cleanly when PostgreSQL already has newer applied migrations (`m2`), while still rejecting divergent or tampered histories.
- **`check_drift(...)` & `pgdorm drift --json`** verify live PostgreSQL catalog parity against your typed schema registry in both Python and CI gates.

---

## 1. Run the blue/green rollout and drift check

<!-- dorm:code cookbook_rolling_blue_green_deploy#run_blue_green_deploy -->
```python title="examples/cookbook_rolling_blue_green_deploy.py · run_blue_green_deploy" hl_lines="12 21 30 35 51"
async def run_blue_green_deploy(pool: pg.Pool) -> None:
    dsn = os.environ.get("DATABASE_URL", DATABASE_URL)

    # 1. Green pod provisions the schema and records baseline (m1) + expand-phase (m2) migrations.
    await pool.create_all(DEPLOY_REGISTRY)
    m1 = pgm.Migration(version="20260801_000001", title="baseline_dormitory_v1", ops=())
    m2 = pgm.Migration(version="20260802_000002", title="expand_folio_v2", ops=())
    applied = await pgm.upgrade_schema(
        pool, [m1, m2], schema="desk", policy=pgm.MigrationPolicy(schemas=APP.schemas)
    )
    print(f"green pod applied={[m.title for m in applied]}")
    # => green pod applied=['baseline_dormitory_v1', 'expand_folio_v2']

    # 2. Blue pod booting with [m1] fails strictly, then succeeds with allow_newer_migrations=True.
    try:
        await pgm.upgrade_schema(
            pool, [m1], schema="desk", policy=pgm.MigrationPolicy(schemas=APP.schemas)
        )
    except pgm.HistoryDivergenceError:
        print("blue pod strict check: blocked by HistoryDivergenceError")
        # => blue pod strict check: blocked by HistoryDivergenceError

    rolled = await pgm.upgrade_schema(
        pool,
        [m1],
        schema="desk",
        policy=pgm.MigrationPolicy(schemas=APP.schemas, allow_newer_migrations=True),
    )
    print(f"blue pod allow_newer_migrations=True: applied={len(rolled)} (safe rolling boot)")
    # => blue pod allow_newer_migrations=True: applied=0 (safe rolling boot)

    # 3. Verify live database parity via both Python API and `pgdorm drift --json`.
    api_drift = await pgm.check_drift(pool, tables=DEPLOY_REGISTRY, schema="desk")
    print(f"python drift check: in_sync={api_drift.in_sync}")
    # => python drift check: in_sync=True

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = await pgm.run_cli(
            [
                "drift",
                "--dsn",
                dsn,
                "--app",
                f"{__name__}:APP",
                "--json",
            ]
        )
    payload = json.loads(buf.getvalue())
    print(f"cli drift rc={rc} in_sync={payload['in_sync']}")
    # => cli drift rc=3 in_sync=True
```
<!-- /dorm:code -->

> [!NOTE]
> **Why `pgdorm drift` prints `rc=3` here:** `pgdorm drift` returns exit code `0` when a baseline exists and `in_sync` is `True`, `2` when live schema state has drifted, and `3` when no baseline has been recorded yet. In CI, call `pgm.baseline_schema(...)` (or `pgdorm baseline`) once during initial provisioning so subsequent `pgdorm drift` checks return `0` on success.

---

## 2. CLI workflow for CI / CD gates

In CI and deployment pipelines, run the migration and drift checks directly via the `pgdorm` CLI:

```bash
# Apply pending versioned migrations during a rolling deploy
pgdorm migration upgrade --dsn "$DATABASE_URL" --app my_app.migrations:APP

# Fail the build if live PostgreSQL catalog state drifted from the ledger
pgdorm drift --dsn "$DATABASE_URL" --app my_app.migrations:APP
```

See the [CLI Reference](../reference/cli.md) for `--json` and safety flags.

---

## Live wire transcript

<!-- dorm:wire cookbook_rolling_blue_green_deploy -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 56 statements in 14 round trips (captured live on PostgreSQL)</summary>

```sql
-- ⚙ schema setup (create_all): 40 statements omitted · full transcript in examples/__wire__/cookbook_rolling_blue_green_deploy.sql

-- ── round trip 1 · 2 statements pipelined ──
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
FROM _pgdorm.migration_record
WHERE target_schema = $1 AND migration_status_type_id = ANY($2)
ORDER BY migration_record_id ASC;
SELECT pg_constraint.conname, src_ns.nspname, src_cls.relname, ref_ns.nspname, ref_cls.relname
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class AS src_cls ON pg_constraint.conrelid = src_cls.oid
JOIN pg_catalog.pg_namespace AS src_ns ON src_cls.relnamespace = src_ns.oid
JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
WHERE pg_constraint.conparentid = $1 AND (src_ns.nspname = ANY($2) AND (NOT (ref_ns.nspname = ANY($3))) OR ref_ns.nspname = ANY($4) AND (NOT (src_ns.nspname = ANY($5))))
ORDER BY pg_constraint.conname ASC;

-- ── round trip 2 · 3 statements pipelined ──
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

-- ── round trip 3 · 4 statements pipelined ──
SELECT nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1)
ORDER BY nspname ASC;
-- → 3 rows
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_namespace.nspname ASC, pg_class.relname ASC;
-- → 12 rows
SELECT objid, refobjid
FROM pg_catalog.pg_depend
WHERE deptype = $1 AND classid = $2;
-- → 2 rows
SELECT oid, extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 4 rows

-- ── round trip 4 · 7 statements pipelined ──
SELECT pg_attribute.attrelid, pg_attribute.attnum, pg_attribute.attname, pg_catalog.format_type(pg_attribute.atttypid, pg_attribute.atttypmod), pg_attribute.attnotnull, pg_attribute.attidentity, pg_attribute.attgenerated, pg_attribute.atttypid, pg_attribute.attndims, pg_namespace.nspname, pg_collation.collname, coll_ns.nspname
FROM pg_catalog.pg_attribute
LEFT JOIN pg_catalog.pg_type ON pg_attribute.atttypid = pg_type.oid
LEFT JOIN pg_catalog.pg_namespace ON pg_type.typnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_collation ON pg_attribute.attcollation = pg_collation.oid
LEFT JOIN pg_catalog.pg_namespace AS coll_ns ON pg_collation.collnamespace = coll_ns.oid
WHERE pg_attribute.attrelid = ANY($1) AND pg_attribute.attnum > $2 AND pg_attribute.attisdropped = $3
ORDER BY pg_attribute.attrelid ASC, pg_attribute.attnum ASC;
-- → 71 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1);
-- → 18 rows
SELECT conrelid, conname, contype, convalidated, conkey, confrelid, confkey, confdeltype, confdelsetcols, conindid, pg_catalog.pg_get_constraintdef(oid), condeferrable, condeferred, conenforced, conperiod
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC;
-- → 104 rows
SELECT pg_index.indrelid, pg_index.indexrelid, idx_cls.relname, pg_index.indkey, pg_index.indnatts, pg_index.indnkeyatts, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid), pg_am.amname, pg_catalog.pg_get_indexdef(pg_index.indexrelid), pg_index.indoption, pg_index.indnullsnotdistinct, idx_cls.reloptions
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS idx_cls ON pg_index.indexrelid = idx_cls.oid
JOIN pg_catalog.pg_am ON idx_cls.relam = pg_am.oid
WHERE pg_index.indrelid = ANY($1) AND pg_index.indisprimary = $2
ORDER BY idx_cls.relname ASC;
-- → 26 rows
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
-- → 2 rows

-- ── round trip 5 · 2 statements pipelined ──
UPDATE _pgdorm.migration_record
SET
  migration_status_type_id = $1,
  managed_schemas = $2,
  after_snapshot_hash = $3,
  locked_by = $4,
  lease_expires_at = $5,
  finished_at = $6,
  duration_ms = $7
WHERE migration_record_id = $8
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail;
-- → 1 row
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES ($1, $2, $3, $4, $5);
-- → 1 affected

-- ── round trip 6 · 3 statements pipelined ──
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

-- ── round trip 7 · 4 statements pipelined ──
SELECT nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1)
ORDER BY nspname ASC;
-- → 3 rows
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_namespace.nspname ASC, pg_class.relname ASC;
-- → 12 rows
SELECT objid, refobjid
FROM pg_catalog.pg_depend
WHERE deptype = $1 AND classid = $2;
-- → 2 rows
SELECT oid, extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 4 rows

-- ── round trip 8 · 7 statements pipelined ──
SELECT pg_attribute.attrelid, pg_attribute.attnum, pg_attribute.attname, pg_catalog.format_type(pg_attribute.atttypid, pg_attribute.atttypmod), pg_attribute.attnotnull, pg_attribute.attidentity, pg_attribute.attgenerated, pg_attribute.atttypid, pg_attribute.attndims, pg_namespace.nspname, pg_collation.collname, coll_ns.nspname
FROM pg_catalog.pg_attribute
LEFT JOIN pg_catalog.pg_type ON pg_attribute.atttypid = pg_type.oid
LEFT JOIN pg_catalog.pg_namespace ON pg_type.typnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_collation ON pg_attribute.attcollation = pg_collation.oid
LEFT JOIN pg_catalog.pg_namespace AS coll_ns ON pg_collation.collnamespace = coll_ns.oid
WHERE pg_attribute.attrelid = ANY($1) AND pg_attribute.attnum > $2 AND pg_attribute.attisdropped = $3
ORDER BY pg_attribute.attrelid ASC, pg_attribute.attnum ASC;
-- → 71 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1);
-- → 18 rows
SELECT conrelid, conname, contype, convalidated, conkey, confrelid, confkey, confdeltype, confdelsetcols, conindid, pg_catalog.pg_get_constraintdef(oid), condeferrable, condeferred, conenforced, conperiod
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC;
-- → 104 rows
SELECT pg_index.indrelid, pg_index.indexrelid, idx_cls.relname, pg_index.indkey, pg_index.indnatts, pg_index.indnkeyatts, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid), pg_am.amname, pg_catalog.pg_get_indexdef(pg_index.indexrelid), pg_index.indoption, pg_index.indnullsnotdistinct, idx_cls.reloptions
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS idx_cls ON pg_index.indexrelid = idx_cls.oid
JOIN pg_catalog.pg_am ON idx_cls.relam = pg_am.oid
WHERE pg_index.indrelid = ANY($1) AND pg_index.indisprimary = $2
ORDER BY idx_cls.relname ASC;
-- → 26 rows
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
-- → 2 rows

-- ── round trip 9 · 2 statements pipelined ──
UPDATE _pgdorm.migration_record
SET
  migration_status_type_id = $1,
  managed_schemas = $2,
  after_snapshot_hash = $3,
  locked_by = $4,
  lease_expires_at = $5,
  finished_at = $6,
  duration_ms = $7
WHERE migration_record_id = $8
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail;
-- → 1 row
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES ($1, $2, $3, $4, $5);
-- → 1 affected

-- ── round trip 10 · 2 statements pipelined ──
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
FROM _pgdorm.migration_record
WHERE target_schema = $1 AND migration_status_type_id = ANY($2)
ORDER BY migration_record_id ASC;
-- → 2 rows
SELECT pg_constraint.conname, src_ns.nspname, src_cls.relname, ref_ns.nspname, ref_cls.relname
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class AS src_cls ON pg_constraint.conrelid = src_cls.oid
JOIN pg_catalog.pg_namespace AS src_ns ON src_cls.relnamespace = src_ns.oid
JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
WHERE pg_constraint.conparentid = $1 AND (src_ns.nspname = ANY($2) AND (NOT (ref_ns.nspname = ANY($3))) OR ref_ns.nspname = ANY($4) AND (NOT (src_ns.nspname = ANY($5))))
ORDER BY pg_constraint.conname ASC;

-- ── round trip 11 · 2 statements pipelined ──
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
FROM _pgdorm.migration_record
WHERE target_schema = $1 AND migration_status_type_id = ANY($2)
ORDER BY migration_record_id ASC;
-- → 2 rows
SELECT pg_constraint.conname, src_ns.nspname, src_cls.relname, ref_ns.nspname, ref_cls.relname
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class AS src_cls ON pg_constraint.conrelid = src_cls.oid
JOIN pg_catalog.pg_namespace AS src_ns ON src_cls.relnamespace = src_ns.oid
JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
WHERE pg_constraint.conparentid = $1 AND (src_ns.nspname = ANY($2) AND (NOT (ref_ns.nspname = ANY($3))) OR ref_ns.nspname = ANY($4) AND (NOT (src_ns.nspname = ANY($5))))
ORDER BY pg_constraint.conname ASC;

-- ── round trip 12 ──
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
FROM _pgdorm.migration_record
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_record_id DESC
LIMIT $3;
-- → 1 row

-- ── round trip 13 · 4 statements pipelined ──
SELECT nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1)
ORDER BY nspname ASC;
-- → 3 rows
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_namespace.nspname ASC, pg_class.relname ASC;
-- → 12 rows
SELECT objid, refobjid
FROM pg_catalog.pg_depend
WHERE deptype = $1 AND classid = $2;
-- → 2 rows
SELECT oid, extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 4 rows

-- … 13 more statements in examples/__wire__/cookbook_rolling_blue_green_deploy.sql
```

</details>
<!-- /dorm:wire -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Disputed Folio Archival](disputed_folio_archival.md) | [Occupancy Gaps & Percentiles →](occupancy_gaps_and_windows.md) |
<!-- /dorm:nav -->
