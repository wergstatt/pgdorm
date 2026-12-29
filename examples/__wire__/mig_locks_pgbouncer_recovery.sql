-- pgdorm wire transcript · example `mig_locks_pgbouncer_recovery`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 34

-- flush · 1 RTT
-- [1]
SELECT pg_index.indexrelid, pg_index.indisvalid
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class ON pg_class.oid = pg_index.indexrelid
JOIN pg_catalog.pg_namespace ON pg_namespace.oid = pg_class.relnamespace
WHERE pg_namespace.nspname = $1 AND pg_class.relname = $2

-- flush · 1 RTT · error 23505
-- [1]
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS idx_booking_guest_bad
  ON desk.booking (primary_guest_id)

-- flush · 1 RTT
-- [1]
ALTER TABLE desk.guest
  ADD CONSTRAINT guest_phone_not_null NOT NULL phone NOT VALID

-- flush · 1 RTT
-- [1] → 1 row
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, managed_roles, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, backend_start, started_at, finished_at, duration_ms, error_detail
FROM _pgdm.migration_record
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_record_id DESC
LIMIT $3

-- flush · 1 RTT
-- [1] → 2 rows
SELECT oid, nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1)
-- [2] → 8 rows
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relkind, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity, pg_class.relispartition, pg_class.reloptions
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2)
-- [3] → 4 rows
SELECT extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC

-- flush · 1 RTT
-- [1] → 50 rows
SELECT pg_attribute.attrelid, pg_attribute.attnum, pg_attribute.attname, format_type(pg_attribute.atttypid, pg_attribute.atttypmod), pg_attribute.attnotnull, pg_attribute.attidentity, pg_attribute.attgenerated, pg_collation.collname, coll_ns.nspname AS coll_schema, type_ns.nspname AS type_schema
FROM pg_catalog.pg_attribute
JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_type ON pg_attribute.atttypid = pg_type.oid
LEFT JOIN pg_catalog.pg_namespace AS type_ns ON pg_type.typnamespace = type_ns.oid
LEFT JOIN pg_catalog.pg_collation ON pg_attribute.attcollation = pg_collation.oid
LEFT JOIN pg_catalog.pg_namespace AS coll_ns ON pg_collation.collnamespace = coll_ns.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_attribute.attnum > $3 AND pg_attribute.attisdropped = $4
ORDER BY pg_attribute.attrelid ASC, pg_attribute.attnum ASC
-- [2] → 17 rows
SELECT pg_attrdef.adrelid, pg_attrdef.adnum, pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1)
-- [3] → 70 rows
SELECT pg_constraint.conrelid, pg_constraint.conname, pg_constraint.contype, pg_constraint.conkey, pg_constraint.confrelid, pg_constraint.confkey, pg_constraint.convalidated, pg_constraint.conenforced, pg_constraint.condeferrable, pg_constraint.condeferred, pg_constraint.conperiod, pg_get_constraintdef(pg_constraint.oid, $1), ref_ns.nspname AS ref_schema, ref_cls.relname AS ref_table
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
LEFT JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
WHERE pg_namespace.nspname = ANY($2) AND pg_constraint.conparentid = $3
-- [4] → 28 rows
SELECT pg_index.indrelid, idx_rel.relname, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_index.indnullsnotdistinct, idx_rel.reloptions, pg_get_indexdef(pg_index.indexrelid)
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS tbl_rel ON pg_index.indrelid = tbl_rel.oid
JOIN pg_catalog.pg_namespace ON tbl_rel.relnamespace = pg_namespace.oid
JOIN pg_catalog.pg_class AS idx_rel ON pg_index.indexrelid = idx_rel.oid
WHERE pg_namespace.nspname = ANY($1)
-- [5]
SELECT pg_partitioned_table.partrelid, pg_partitioned_table.partstrat, pg_partitioned_table.partattrs, pg_get_partkeydef(pg_partitioned_table.partrelid)
FROM pg_catalog.pg_partitioned_table
JOIN pg_catalog.pg_class ON pg_partitioned_table.partrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1)
-- [6]
SELECT schemaname, tablename, policyname, permissive, roles, cmd, qual, with_check
FROM pg_catalog.pg_policies
WHERE schemaname = ANY($1)
-- [7] → 2 rows
SELECT objoid, objsubid, description
FROM pg_catalog.pg_description
WHERE classoid = cast($1 AS regclass) AND objoid = ANY($2)
-- [8] → 4 rows
SELECT cast(species_type_id AS TEXT), code
FROM core.species_type
-- [9] → 4 rows
SELECT cast(loyalty_tier_type_id AS TEXT), code
FROM core.loyalty_tier_type
-- [10] → 5 rows
SELECT cast(booking_status_type_id AS TEXT), code
FROM core.booking_status_type
-- [11] → 3 rows
SELECT cast(booking_channel_type_id AS TEXT), code
FROM core.booking_channel_type

-- flush · 1 RTT
-- [1] → 2 rows · ref:aa97dff4
-- [2] → 8 rows · ref:c9c652a6
-- [3] → 4 rows · ref:fe19c7cd
-- [4] → 1 row · ref:8f24fb1c

-- flush · 1 RTT
-- [1] → 50 rows · ref:f178d251
-- [2] → 17 rows · ref:47ea948d
-- [3] → 70 rows · ref:6e4dd791
-- [4] → 28 rows · ref:bf922a32
-- [5] · ref:4381fad2
-- [6] · ref:5641e40e
-- [7] → 2 rows · ref:89b646b1
-- [8] → 4 rows
SELECT cast(species_type_id AS TEXT), code
FROM core.species_type
-- [9] → 4 rows
SELECT cast(loyalty_tier_type_id AS TEXT), code
FROM core.loyalty_tier_type
-- [10] → 5 rows
SELECT cast(booking_status_type_id AS TEXT), code
FROM core.booking_status_type
-- [11] → 3 rows
SELECT cast(booking_channel_type_id AS TEXT), code
FROM core.booking_channel_type
-- [12] → 16 rows
SELECT src_ns.nspname, src_cls.relname, pg_constraint.conname, ref_ns.nspname, ref_cls.relname
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class AS src_cls ON pg_constraint.conrelid = src_cls.oid
JOIN pg_catalog.pg_namespace AS src_ns ON src_cls.relnamespace = src_ns.oid
JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
WHERE NOT EXISTS (
  SELECT 1
  FROM pg_catalog.pg_inherits
  WHERE pg_inherits.inhrelid = pg_constraint.conrelid
)

-- flush · 1 RTT
-- [1]
BEGIN
-- [2]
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
) ON COMMIT DROP
-- [3]
CREATE INDEX _pgd_cix_0_1
  ON pg_temp.guest USING gin ((lower(last_name)) gin_trgm_ops)
-- [4] → 18 rows
SELECT pg_class.relname, pg_attribute.attnum, pg_attribute.attname, pg_attribute.attgenerated
FROM pg_catalog.pg_attribute
JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
WHERE pg_class.relpersistence = $1 AND pg_class.relname = ANY($2) AND pg_attribute.attnum > $3
-- [5] → 10 rows
SELECT pg_class.relname, pg_attrdef.adnum, pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
WHERE pg_class.relpersistence = $1 AND pg_class.relname = ANY($2)
-- [6]
SELECT pg_class.relname, pg_constraint.conname, pg_get_constraintdef(pg_constraint.oid, $1)
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
WHERE pg_class.relpersistence = $2 AND pg_class.relname = ANY($3)
-- [7] → 1 row
SELECT tbl_rel.relname AS tbl_relname, idx_rel.relname AS idx_relname, pg_index.indisunique, pg_index.indnullsnotdistinct, idx_rel.reloptions, pg_get_indexdef(pg_index.indexrelid)
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS tbl_rel ON pg_index.indrelid = tbl_rel.oid
JOIN pg_catalog.pg_class AS idx_rel ON pg_index.indexrelid = idx_rel.oid
WHERE tbl_rel.relpersistence = $1 AND tbl_rel.relname = ANY($2)
-- [8]
COMMIT

-- flush · 1 RTT
-- [1] → 2 rows · ref:aa97dff4
-- [2] → 8 rows · ref:c9c652a6
-- [3] → 4 rows · ref:fe19c7cd
-- [4]
UPDATE _pgdm.migration_record
SET
  migration_status_type_id = $1,
  finished_at = now(),
  locked_by = $2,
  lease_expires_at = $3,
  error_detail = $4
WHERE target_schema = $5 AND migration_status_type_id = $6 AND lease_expires_at < now()
RETURNING migration_record_id, backend_pid, backend_start
-- [5] → 1 row
SELECT DISTINCT ON (migration_status_type_id) migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, managed_roles, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, backend_start, started_at, finished_at, duration_ms, error_detail
FROM _pgdm.migration_record
WHERE target_schema = $1
ORDER BY migration_status_type_id ASC, migration_record_id DESC

-- flush · 1 RTT
-- [1] → 50 rows · ref:f178d251
-- [2] → 17 rows · ref:47ea948d
-- [3] → 70 rows · ref:6e4dd791
-- [4] → 28 rows · ref:bf922a32
-- [5] · ref:4381fad2
-- [6] · ref:5641e40e
-- [7] → 2 rows · ref:89b646b1
-- [8] → 4 rows
SELECT cast(species_type_id AS TEXT), code
FROM core.species_type
-- [9] → 4 rows
SELECT cast(loyalty_tier_type_id AS TEXT), code
FROM core.loyalty_tier_type
-- [10] → 5 rows
SELECT cast(booking_status_type_id AS TEXT), code
FROM core.booking_status_type
-- [11] → 3 rows
SELECT cast(booking_channel_type_id AS TEXT), code
FROM core.booking_channel_type
-- [12] → 16 rows · ref:2e832259

-- flush · 1 RTT
-- [1] · ref:318af039
-- [2] → 1 row
INSERT INTO _pgdm.migration_record (target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, managed_roles, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, backend_start, finished_at, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, now() + $13, pg_backend_pid(), (
  SELECT pg_stat_activity.backend_start
  FROM pg_catalog.pg_stat_activity
  WHERE pg_stat_activity.pid = pg_backend_pid()
), $14, $15, $16)
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, managed_roles, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, backend_start, started_at, finished_at, duration_ms, error_detail
-- [3] → 1 affected
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES (currval(pg_get_serial_sequence($1, $2)), $3, $4, $5, $6)

-- flush · 1 RTT
-- [1] → 1 row
UPDATE _pgdm.migration_record
SET
  backend_pid = $1,
  backend_start = $2
WHERE migration_record_id = $3 AND migration_status_type_id = $4 AND locked_by = $5
RETURNING migration_record_id

-- flush · 1 RTT
-- [1] → 1 row
SELECT migration_status_type_id, locked_by
FROM _pgdm.migration_record
WHERE migration_record_id = $1

-- flush · 1 RTT
-- [1] → 1 affected
INSERT INTO _pgdm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [2] → 1 affected
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES ($1, $2, $3, $4, $5)

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, $3), set_config($4, $5, $6), set_config($7, $8, $9), pg_advisory_xact_lock(hashtext($10)), pg_advisory_xact_lock(hashtext($11))
-- [3]
ALTER TABLE desk.guest
  VALIDATE CONSTRAINT guest_phone_not_null
-- [4] → 1 affected · ref:36060b48
-- [5] → 1 affected · ref:775ab41a
-- [6]
COMMIT

-- flush · 1 RTT
-- [1] → 2 rows · ref:aa97dff4
-- [2] → 8 rows · ref:c9c652a6
-- [3] → 4 rows · ref:fe19c7cd

-- flush · 1 RTT
-- [1] → 50 rows · ref:f178d251
-- [2] → 17 rows · ref:47ea948d
-- [3] → 70 rows · ref:6e4dd791
-- [4] → 27 rows · ref:bf922a32
-- [5] · ref:4381fad2
-- [6] · ref:5641e40e
-- [7] → 2 rows · ref:89b646b1

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
UPDATE _pgdm.migration_record
SET
  migration_status_type_id = $1,
  finished_at = now(),
  locked_by = $2,
  lease_expires_at = $3,
  duration_ms = $4,
  after_snapshot_hash = $5
WHERE migration_record_id = $6 AND migration_status_type_id = $7
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, managed_roles, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, backend_start, started_at, finished_at, duration_ms, error_detail
-- [3] → 1 affected
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, duration_ms, detail)
SELECT migration_record_id, cast($1 AS INTEGER), cast($2 AS INTEGER), cast(NULL AS TEXT)
FROM _pgdm.migration_record
WHERE migration_record_id = $3 AND finished_at = now()
-- [4]
COMMIT

-- flush · 1 RTT
-- [1] → 1 row · ref:8f24fb1c

-- flush · 1 RTT
-- [1] → 2 rows · ref:aa97dff4
-- [2] → 8 rows · ref:c9c652a6
-- [3] → 4 rows · ref:fe19c7cd

-- flush · 1 RTT
-- [1] → 50 rows · ref:f178d251
-- [2] → 17 rows · ref:47ea948d
-- [3] → 70 rows · ref:6e4dd791
-- [4] → 27 rows · ref:bf922a32
-- [5] · ref:4381fad2
-- [6] · ref:5641e40e
-- [7] → 2 rows · ref:89b646b1
-- [8] → 4 rows
SELECT cast(species_type_id AS TEXT), code
FROM core.species_type
-- [9] → 4 rows
SELECT cast(loyalty_tier_type_id AS TEXT), code
FROM core.loyalty_tier_type
-- [10] → 5 rows
SELECT cast(booking_status_type_id AS TEXT), code
FROM core.booking_status_type
-- [11] → 3 rows
SELECT cast(booking_channel_type_id AS TEXT), code
FROM core.booking_channel_type

-- flush · 1 RTT
-- [1] → 1 row
SELECT CURRENT_SCHEMA

-- flush · 1 RTT
-- [1] → 1 affected
INSERT INTO _pgdm.migration_record (target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, managed_roles, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, backend_start, finished_at, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18)

-- flush · 1 RTT
-- [1] → 2 rows · ref:aa97dff4
-- [2] → 8 rows · ref:c9c652a6
-- [3] → 4 rows · ref:fe19c7cd
-- [4] · ref:318af039
-- [5] → 2 rows · ref:17f21afa

-- flush · 1 RTT
-- [1] → 1 affected
UPDATE _pgdm.migration_record
SET lease_expires_at = $1
WHERE target_schema = $2 AND version = $3

-- flush · 1 RTT
-- [1] → 2 rows · ref:aa97dff4
-- [2] → 8 rows · ref:c9c652a6
-- [3] → 4 rows · ref:fe19c7cd
-- [4] → 1 row · ref:318af039
-- [5] → 2 rows · ref:17f21afa

-- flush · 1 RTT
-- [1] → 50 rows · ref:f178d251
-- [2] → 17 rows · ref:47ea948d
-- [3] → 70 rows · ref:6e4dd791
-- [4] → 27 rows · ref:bf922a32
-- [5] · ref:4381fad2
-- [6] · ref:5641e40e
-- [7] → 2 rows · ref:89b646b1
-- [8] → 4 rows
SELECT cast(species_type_id AS TEXT), code
FROM core.species_type
-- [9] → 4 rows
SELECT cast(loyalty_tier_type_id AS TEXT), code
FROM core.loyalty_tier_type
-- [10] → 5 rows
SELECT cast(booking_status_type_id AS TEXT), code
FROM core.booking_status_type
-- [11] → 3 rows
SELECT cast(booking_channel_type_id AS TEXT), code
FROM core.booking_channel_type
-- [12] → 16 rows · ref:2e832259

-- flush · 1 RTT
-- [1]
BEGIN
-- [2]
CREATE TEMP TABLE booking (
  booking_id BIGINT,
  dormitory_id BIGINT,
  primary_guest_id BIGINT,
  booking_status_type_id INTEGER DEFAULT 2,
  booking_channel_type_id INTEGER DEFAULT 1,
  stay DATERANGE,
  reference_code TEXT,
  confirmation_note TEXT,
  created_at TIMESTAMPTZ DEFAULT now(),
  updated_at TIMESTAMPTZ DEFAULT now()
) ON COMMIT DROP
-- [3] → 10 rows · ref:92bad176
-- [4] → 4 rows · ref:b6151e0c
-- [5] · ref:ed02906b
-- [6] · ref:289ec0c2
-- [7]
COMMIT

-- flush · 1 RTT
-- [1] · ref:318af039
-- [2] → 1 row · ref:150c491d
-- [3] → 1 affected · ref:018b797f

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, $3), set_config($4, $5, $6), set_config($7, $8, $9), pg_advisory_xact_lock(hashtext($10)), pg_advisory_xact_lock(hashtext($11))
-- [3]
ALTER TABLE desk.booking
  ADD COLUMN confirmation_note TEXT
-- [4] → 1 affected · ref:36060b48
-- [5] → 1 affected · ref:775ab41a
-- [6]
COMMIT

-- flush · 1 RTT
-- [1] → 2 rows · ref:aa97dff4
-- [2] → 8 rows · ref:c9c652a6
-- [3] → 4 rows · ref:fe19c7cd

-- flush · 1 RTT
-- [1] → 51 rows · ref:f178d251
-- [2] → 17 rows · ref:47ea948d
-- [3] → 70 rows · ref:6e4dd791
-- [4] → 27 rows · ref:bf922a32
-- [5] · ref:4381fad2
-- [6] · ref:5641e40e
-- [7] → 2 rows · ref:89b646b1

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row · ref:abe8404c
-- [3] → 1 affected · ref:315bcf4e
-- [4]
COMMIT
