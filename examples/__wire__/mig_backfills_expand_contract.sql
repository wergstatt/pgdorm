-- pgdorm wire transcript · example `mig_backfills_expand_contract`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 46

-- flush · 1 RTT
-- [1]
UPDATE _pgdm.migration_record
SET
  migration_status_type_id = $1,
  finished_at = now(),
  locked_by = $2,
  lease_expires_at = $3,
  error_detail = $4
WHERE target_schema = $5 AND migration_status_type_id = $6 AND lease_expires_at < now()
RETURNING migration_record_id, backend_pid, backend_start
-- [2]
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, managed_roles, before_snapshot_hash, after_snapshot_hash, snapshot_verified, locked_by, lease_expires_at, backend_pid, backend_start, started_at, finished_at, duration_ms, error_detail
FROM _pgdm.migration_record
WHERE target_schema = $1
ORDER BY migration_record_id ASC
-- [3] → 10 rows
SELECT src_ns.nspname, src_cls.relname, pg_constraint.conname, ref_ns.nspname, ref_cls.relname
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class AS src_cls ON pg_constraint.conrelid = src_cls.oid
JOIN pg_catalog.pg_namespace AS src_ns ON src_cls.relnamespace = src_ns.oid
JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
WHERE pg_constraint.conparentid = $1

-- flush · 1 RTT
-- [1] · ref:318af039
-- [2] → 1 row
INSERT INTO _pgdm.migration_record (target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, managed_roles, before_snapshot_hash, after_snapshot_hash, snapshot_verified, locked_by, lease_expires_at, backend_pid, backend_start, finished_at, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, now() + $14, pg_backend_pid(), (
  SELECT pg_stat_activity.backend_start
  FROM pg_catalog.pg_stat_activity
  WHERE pg_stat_activity.pid = pg_backend_pid()
), $15, $16, $17)
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, managed_roles, before_snapshot_hash, after_snapshot_hash, snapshot_verified, locked_by, lease_expires_at, backend_pid, backend_start, started_at, finished_at, duration_ms, error_detail
-- [3] → 1 affected
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES (currval(pg_get_serial_sequence($1, $2)), $3, $4, $5, $6)

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, $3), set_config($4, $5, $6), set_config($7, $8, $9), pg_advisory_xact_lock(hashtext($10)), pg_advisory_xact_lock(hashtext($11))
-- [3]
ALTER TABLE desk.guest
  ADD COLUMN phone_e164 TEXT
-- [4] → 1 affected
INSERT INTO _pgdm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [5] → 1 affected
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES ($1, $2, $3, $4, $5)
-- [6]
COMMIT

-- flush · 1 RTT
-- [1] → 2 rows
SELECT oid, nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1)
-- [2] → 3 rows
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relkind, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity, pg_class.relispartition, pg_class.reloptions
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2)
-- [3] → 4 rows
SELECT extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC

-- flush · 1 RTT
-- [1] → 1 row
SELECT set_config($1, current_setting($2), $3), set_config($4, $5, $6)
-- [2] → 23 rows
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
-- [3] → 10 rows
SELECT pg_attrdef.adrelid, pg_attrdef.adnum, pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1)
-- [4] → 27 rows
SELECT pg_constraint.conrelid, pg_constraint.conname, pg_constraint.contype, pg_constraint.conkey, pg_constraint.confrelid, pg_constraint.confkey, pg_constraint.convalidated, pg_constraint.conenforced, pg_constraint.condeferrable, pg_constraint.condeferred, pg_constraint.conperiod, pg_get_constraintdef(pg_constraint.oid, $1), ref_ns.nspname AS ref_schema, ref_cls.relname AS ref_table
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
LEFT JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
WHERE pg_namespace.nspname = ANY($2) AND pg_constraint.conparentid = $3
-- [5] → 11 rows
SELECT pg_index.indrelid, idx_rel.relname, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_index.indnullsnotdistinct, idx_rel.reloptions, pg_get_indexdef(pg_index.indexrelid)
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS tbl_rel ON pg_index.indrelid = tbl_rel.oid
JOIN pg_catalog.pg_namespace ON tbl_rel.relnamespace = pg_namespace.oid
JOIN pg_catalog.pg_class AS idx_rel ON pg_index.indexrelid = idx_rel.oid
WHERE pg_namespace.nspname = ANY($1)
-- [6]
SELECT pg_partitioned_table.partrelid, pg_partitioned_table.partstrat, pg_partitioned_table.partattrs, pg_get_partkeydef(pg_partitioned_table.partrelid)
FROM pg_catalog.pg_partitioned_table
JOIN pg_catalog.pg_class ON pg_partitioned_table.partrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1)
-- [7]
SELECT schemaname, tablename, policyname, permissive, roles, cmd, qual, with_check
FROM pg_catalog.pg_policies
WHERE schemaname = ANY($1)
-- [8] → 2 rows
SELECT objoid, objsubid, description
FROM pg_catalog.pg_description
WHERE classoid = cast($1 AS regclass) AND objoid = ANY($2)
-- [9]
SELECT pg_trigger.tgrelid, pg_trigger.tgname, pg_trigger.tgenabled, pg_trigger.tgtype, pg_trigger.tgfoid, pg_proc.proname, proc_ns.nspname AS proc_schema, pg_proc.prosrc
FROM pg_catalog.pg_trigger
JOIN pg_catalog.pg_class AS trg_tbl ON pg_trigger.tgrelid = trg_tbl.oid
JOIN pg_catalog.pg_namespace AS trg_ns ON trg_tbl.relnamespace = trg_ns.oid
JOIN pg_catalog.pg_proc ON pg_trigger.tgfoid = pg_proc.oid
JOIN pg_catalog.pg_namespace AS proc_ns ON pg_proc.pronamespace = proc_ns.oid
WHERE trg_ns.nspname = ANY($1) AND pg_trigger.tgisinternal = $2
-- [10] → 1 row
SELECT set_config($1, current_setting($2), $3)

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
  snapshot_verified = $5,
  error_detail = $6,
  after_snapshot_hash = $7
WHERE migration_record_id = $8 AND migration_status_type_id = $9
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, managed_roles, before_snapshot_hash, after_snapshot_hash, snapshot_verified, locked_by, lease_expires_at, backend_pid, backend_start, started_at, finished_at, duration_ms, error_detail
-- [3] → 1 affected
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, duration_ms, detail)
SELECT migration_record_id, cast($1 AS INTEGER), cast($2 AS INTEGER), cast(NULL AS TEXT)
FROM _pgdm.migration_record
WHERE migration_record_id = $3 AND finished_at IS NOT DISTINCT FROM now()
-- [4]
COMMIT

-- flush · 1 RTT
-- [1] · ref:318af039
-- [2] → 1 row · ref:8cee2855
-- [3] → 1 affected · ref:018b797f

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, $3), set_config($4, $5, $6), set_config($7, $8, $9), pg_advisory_xact_lock(hashtext($10)), pg_advisory_xact_lock(hashtext($11))

-- flush · 1 RTT
-- [1] → 3 rows
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, phone_e164, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE phone_e164 IS NULL
ORDER BY guest_id ASC

-- flush · 1 RTT
-- [1] → 1 affected
UPDATE desk.guest
SET phone_e164 = $1
WHERE guest_id = $2

-- flush · 1 RTT
-- [1] → 1 affected
UPDATE desk.guest
SET phone_e164 = $1
WHERE guest_id = $2

-- flush · 1 RTT
-- [1] → 1 affected
UPDATE desk.guest
SET phone_e164 = $1
WHERE guest_id = $2

-- flush · 1 RTT
-- [1] → 1 affected · ref:36060b48
-- [2] → 1 affected · ref:775ab41a
-- [3]
COMMIT

-- flush · 1 RTT
-- [1] → 2 rows · ref:aa97dff4
-- [2] → 3 rows · ref:c9c652a6
-- [3] → 4 rows · ref:fe19c7cd

-- flush · 1 RTT
-- [1] → 1 row
SELECT set_config($1, current_setting($2), $3), set_config($4, $5, $6)
-- [2] → 23 rows · ref:f178d251
-- [3] → 10 rows · ref:47ea948d
-- [4] → 27 rows · ref:6e4dd791
-- [5] → 11 rows · ref:bf922a32
-- [6] · ref:4381fad2
-- [7] · ref:5641e40e
-- [8] → 2 rows · ref:89b646b1
-- [9] · ref:5d7dd917
-- [10] → 1 row
SELECT set_config($1, current_setting($2), $3)

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row · ref:c6c6b4a6
-- [3] → 1 affected · ref:1b518691
-- [4]
COMMIT

-- flush · 1 RTT
-- [1] · ref:318af039
-- [2] → 1 row · ref:8cee2855
-- [3] → 1 affected · ref:018b797f

-- flush · 1 RTT
-- [1]
SELECT 1 FROM desk.guest WHERE phone_e164 IS NULL LIMIT 1

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, $3), set_config($4, $5, $6), set_config($7, $8, $9), pg_advisory_xact_lock(hashtext($10)), pg_advisory_xact_lock(hashtext($11))
-- [3]
ALTER TABLE desk.guest
  ADD CONSTRAINT guest_phone_e164_not_null NOT NULL phone_e164 NOT VALID
-- [4] → 1 affected · ref:36060b48
-- [5] → 1 affected · ref:775ab41a
-- [6]
COMMIT

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, $3), set_config($4, $5, $6), set_config($7, $8, $9), pg_advisory_xact_lock(hashtext($10)), pg_advisory_xact_lock(hashtext($11))
-- [3]
ALTER TABLE desk.guest
  VALIDATE CONSTRAINT guest_phone_e164_not_null
-- [4] → 1 affected · ref:36060b48
-- [5] → 1 affected · ref:775ab41a
-- [6]
COMMIT

-- flush · 1 RTT
-- [1]
SELECT 1 FROM desk.guest WHERE NOT (length(phone_e164) > 0) LIMIT 1

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, $3), set_config($4, $5, $6), set_config($7, $8, $9), pg_advisory_xact_lock(hashtext($10)), pg_advisory_xact_lock(hashtext($11))
-- [3]
ALTER TABLE desk.guest
  ADD CONSTRAINT ck__guest__length_phone_e164_0__cjfcub CHECK (length(phone_e164) > 0) NOT VALID
-- [4] → 1 affected · ref:36060b48
-- [5] → 1 affected · ref:775ab41a
-- [6]
COMMIT

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, $3), set_config($4, $5, $6), set_config($7, $8, $9), pg_advisory_xact_lock(hashtext($10)), pg_advisory_xact_lock(hashtext($11))
-- [3]
ALTER TABLE desk.guest
  VALIDATE CONSTRAINT ck__guest__length_phone_e164_0__cjfcub
-- [4] → 1 affected · ref:36060b48
-- [5] → 1 affected · ref:775ab41a
-- [6]
COMMIT

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, $3), set_config($4, $5, $6), set_config($7, $8, $9), pg_advisory_xact_lock(hashtext($10)), pg_advisory_xact_lock(hashtext($11))
-- [3]
ANALYZE desk.guest
-- [4] → 1 affected · ref:36060b48
-- [5] → 1 affected · ref:775ab41a
-- [6]
COMMIT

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
-- [1] → 1 affected · ref:36060b48
-- [2] → 1 affected · ref:775ab41a

-- flush · 1 RTT
-- [1] → 2 rows · ref:aa97dff4
-- [2] → 3 rows · ref:c9c652a6
-- [3] → 4 rows · ref:fe19c7cd

-- flush · 1 RTT
-- [1] → 1 row
SELECT set_config($1, current_setting($2), $3), set_config($4, $5, $6)
-- [2] → 23 rows · ref:f178d251
-- [3] → 10 rows · ref:47ea948d
-- [4] → 29 rows · ref:6e4dd791
-- [5] → 12 rows · ref:bf922a32
-- [6] · ref:4381fad2
-- [7] · ref:5641e40e
-- [8] → 2 rows · ref:89b646b1
-- [9] · ref:5d7dd917
-- [10] → 1 row
SELECT set_config($1, current_setting($2), $3)

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row · ref:c6c6b4a6
-- [3] → 1 affected · ref:1b518691
-- [4]
COMMIT

-- flush · 1 RTT
-- [1] · ref:318af039
-- [2] → 3 rows · ref:d49281d3
-- [3] → 10 rows · ref:d0bebd89

-- flush · 1 RTT
-- [1] · ref:318af039
-- [2] → 1 row · ref:8cee2855
-- [3] → 1 affected · ref:018b797f

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, $3), set_config($4, $5, $6), set_config($7, $8, $9), pg_advisory_xact_lock(hashtext($10)), pg_advisory_xact_lock(hashtext($11))
-- [3]
ALTER TABLE desk.guest
  DROP COLUMN IF EXISTS phone
-- [4] → 1 affected · ref:36060b48
-- [5] → 1 affected · ref:775ab41a
-- [6]
COMMIT

-- flush · 1 RTT
-- [1] → 2 rows · ref:aa97dff4
-- [2] → 3 rows · ref:c9c652a6
-- [3] → 4 rows · ref:fe19c7cd

-- flush · 1 RTT
-- [1] → 1 row
SELECT set_config($1, current_setting($2), $3), set_config($4, $5, $6)
-- [2] → 22 rows · ref:f178d251
-- [3] → 10 rows · ref:47ea948d
-- [4] → 29 rows · ref:6e4dd791
-- [5] → 12 rows · ref:bf922a32
-- [6] · ref:4381fad2
-- [7] · ref:5641e40e
-- [8] → 2 rows · ref:89b646b1
-- [9] · ref:5d7dd917
-- [10] → 1 row
SELECT set_config($1, current_setting($2), $3)

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row · ref:c6c6b4a6
-- [3] → 1 affected · ref:1b518691
-- [4]
COMMIT

-- flush · 1 RTT
-- [1] → 3 rows
SELECT first_name, phone_e164
FROM desk.guest
ORDER BY guest_id ASC

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, $3), set_config($4, $5, $6)
-- [3]
ANALYZE desk.guest
-- [4]
COMMIT

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 2 rows
SELECT set_config(u.k, u.v, true) FROM (SELECT k, v, ord FROM unnest($1, $2) WITH ORDINALITY AS t(k, v, ord) ORDER BY ord) AS u
-- [3] → 1 row
WITH batch AS (
  SELECT guest_id
  FROM desk.guest
  WHERE peanut_points = $1
  ORDER BY guest_id ASC
  LIMIT $2
  FOR UPDATE
)
UPDATE desk.guest
SET peanut_points = $3
FROM batch
WHERE guest.guest_id = batch.guest_id
RETURNING guest.guest_id
-- [4]
COMMIT

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 2 rows
SELECT set_config(u.k, u.v, true) FROM (SELECT k, v, ord FROM unnest($1, $2) WITH ORDINALITY AS t(k, v, ord) ORDER BY ord) AS u
-- [3] → 1 row
WITH batch AS (
  SELECT guest_id
  FROM desk.guest
  WHERE guest_id > $1 AND peanut_points = $2
  ORDER BY guest_id ASC
  LIMIT $3
  FOR UPDATE
)
UPDATE desk.guest
SET peanut_points = $4
FROM batch
WHERE guest.guest_id = batch.guest_id
RETURNING guest.guest_id
-- [4]
COMMIT

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 2 rows
SELECT set_config(u.k, u.v, true) FROM (SELECT k, v, ord FROM unnest($1, $2) WITH ORDINALITY AS t(k, v, ord) ORDER BY ord) AS u
-- [3]
WITH batch AS (
  SELECT guest_id
  FROM desk.guest
  WHERE guest_id > $1 AND peanut_points = $2
  ORDER BY guest_id ASC
  LIMIT $3
  FOR UPDATE
)
UPDATE desk.guest
SET peanut_points = $4
FROM batch
WHERE guest.guest_id = batch.guest_id
RETURNING guest.guest_id
-- [4]
COMMIT

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 2 rows
SELECT set_config(u.k, u.v, true) FROM (SELECT k, v, ord FROM unnest($1, $2) WITH ORDINALITY AS t(k, v, ord) ORDER BY ord) AS u
-- [3]
WITH batch AS (
  SELECT guest_id
  FROM desk.guest
  WHERE peanut_points = $1
  ORDER BY guest_id ASC
  LIMIT $2
  FOR UPDATE
)
UPDATE desk.guest
SET peanut_points = $3
FROM batch
WHERE guest.guest_id = batch.guest_id
RETURNING guest.guest_id
-- [4]
COMMIT

-- flush · 1 RTT
-- [1] → 1 row
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, managed_roles, before_snapshot_hash, after_snapshot_hash, snapshot_verified, locked_by, lease_expires_at, backend_pid, backend_start, started_at, finished_at, duration_ms, error_detail
FROM _pgdm.migration_record
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_record_id DESC
LIMIT $3

-- flush · 1 RTT
-- [1] → 2 rows · ref:aa97dff4
-- [2] → 3 rows · ref:c9c652a6
-- [3] → 4 rows · ref:fe19c7cd

-- flush · 1 RTT
-- [1] → 1 row
SELECT set_config($1, current_setting($2), $3), set_config($4, $5, $6)
-- [2] → 22 rows · ref:f178d251
-- [3] → 10 rows · ref:47ea948d
-- [4] → 29 rows · ref:6e4dd791
-- [5] → 12 rows · ref:bf922a32
-- [6] · ref:4381fad2
-- [7] · ref:5641e40e
-- [8] → 2 rows · ref:89b646b1
-- [9] · ref:5d7dd917
-- [10] → 1 row
SELECT set_config($1, current_setting($2), $3)
-- [11] → 4 rows
SELECT cast(species_type_id AS TEXT), code
FROM core.species_type
-- [12] → 4 rows
SELECT cast(loyalty_tier_type_id AS TEXT), code
FROM core.loyalty_tier_type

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
  phone_e164 TEXT,
  country VARCHAR(2),
  birth_date DATE,
  loyalty_tier_type_id INTEGER DEFAULT 1,
  peanut_points BIGINT DEFAULT 0,
  reinforced_floor BOOLEAN DEFAULT false,
  extra_peanuts BOOLEAN DEFAULT false,
  mud_bath_access BOOLEAN DEFAULT false,
  pillow TEXT,
  marketing_opt_in BOOLEAN DEFAULT false,
  created_at TIMESTAMPTZ DEFAULT now(),

  CONSTRAINT ck__guest__length_phone_e164_0__cjfcub CHECK (length(phone_e164) > 0)
) ON COMMIT DROP
-- [3]
CREATE INDEX _pgd_cix_0_2
  ON pg_temp.guest USING gin ((lower(last_name)) gin_trgm_ops)
-- [4] → 1 row
SELECT set_config($1, current_setting($2), $3), set_config($4, $5, $6)
-- [5] → 18 rows
SELECT pg_class.relname, pg_attribute.attnum, pg_attribute.attname, pg_attribute.attgenerated
FROM pg_catalog.pg_attribute
JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
WHERE pg_class.relpersistence = $1 AND pg_class.relname = ANY($2) AND pg_attribute.attnum > $3
-- [6] → 10 rows
SELECT pg_class.relname, pg_attrdef.adnum, pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
WHERE pg_class.relpersistence = $1 AND pg_class.relname = ANY($2)
-- [7] → 1 row
SELECT pg_class.relname, pg_constraint.conname, pg_get_constraintdef(pg_constraint.oid, $1)
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
WHERE pg_class.relpersistence = $2 AND pg_class.relname = ANY($3)
-- [8] → 1 row
SELECT tbl_rel.relname AS tbl_relname, idx_rel.relname AS idx_relname, pg_index.indisunique, pg_index.indnullsnotdistinct, idx_rel.reloptions, pg_get_indexdef(pg_index.indexrelid)
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS tbl_rel ON pg_index.indrelid = tbl_rel.oid
JOIN pg_catalog.pg_class AS idx_rel ON pg_index.indexrelid = idx_rel.oid
WHERE tbl_rel.relpersistence = $1 AND tbl_rel.relname = ANY($2)
-- [9] → 1 row
SELECT set_config($1, current_setting($2), $3)
-- [10]
COMMIT
