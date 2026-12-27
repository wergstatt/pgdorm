-- pgdorm wire transcript · example `mig_backfills_expand_contract`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 43

-- flush · 1 RTT
-- [1]
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, started_at, finished_at, duration_ms, error_detail
FROM _pgdm.migration_record
WHERE target_schema = $1
ORDER BY migration_record_id ASC
-- [2] → 11 rows
SELECT src_ns.nspname, src_cls.relname, pg_constraint.conname, ref_ns.nspname, ref_cls.relname
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class AS src_cls ON pg_constraint.conrelid = src_cls.oid
JOIN pg_catalog.pg_namespace AS src_ns ON src_cls.relnamespace = src_ns.oid
JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid

-- flush · 1 RTT
-- [1]
UPDATE _pgdm.migration_record
SET
  migration_status_type_id = $1,
  finished_at = $2,
  locked_by = $3,
  lease_expires_at = $4,
  error_detail = $5
WHERE target_schema = $6 AND migration_status_type_id = $7 AND lease_expires_at < $8
RETURNING backend_pid
-- [2] → 1 row
INSERT INTO _pgdm.migration_record (target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, finished_at, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, pg_backend_pid(), $13, $14, $15)
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, started_at, finished_at, duration_ms, error_detail
-- [3] → 1 affected
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES (currval(pg_get_serial_sequence($1, $2)), $3, $4, $5, $6)

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, $3), set_config($4, $5, $6), pg_advisory_xact_lock(hashtext($7)), pg_advisory_xact_lock(hashtext($8))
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
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relkind, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity, pg_class.relispartition
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2)
-- [3] → 4 rows
SELECT extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC

-- flush · 1 RTT
-- [1] → 23 rows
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
-- [2] → 10 rows
SELECT pg_attrdef.adrelid, pg_attrdef.adnum, pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1)
-- [3] → 27 rows
SELECT pg_constraint.conrelid, pg_constraint.conname, pg_constraint.contype, pg_constraint.conkey, pg_constraint.confrelid, pg_constraint.confkey, pg_constraint.convalidated, pg_constraint.conenforced, pg_constraint.condeferrable, pg_constraint.condeferred, pg_constraint.conperiod, pg_get_constraintdef(pg_constraint.oid, $1), ref_ns.nspname AS ref_schema, ref_cls.relname AS ref_table
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
LEFT JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
WHERE pg_namespace.nspname = ANY($2) AND pg_constraint.conparentid = $3
-- [4] → 11 rows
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

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
UPDATE _pgdm.migration_record
SET
  migration_status_type_id = $1,
  finished_at = $2,
  locked_by = $3,
  lease_expires_at = $4,
  duration_ms = $5,
  after_snapshot_hash = $6
WHERE migration_record_id = $7 AND migration_status_type_id = $8
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, started_at, finished_at, duration_ms, error_detail
-- [3] → 1 affected
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, duration_ms, detail)
SELECT migration_record_id, cast($1 AS INTEGER), cast($2 AS INTEGER), cast(NULL AS TEXT)
FROM _pgdm.migration_record
WHERE migration_record_id = $3 AND finished_at = $4
-- [4]
COMMIT

-- flush · 1 RTT
-- [1]
UPDATE _pgdm.migration_record
SET
  migration_status_type_id = $1,
  finished_at = $2,
  locked_by = $3,
  lease_expires_at = $4,
  error_detail = $5
WHERE target_schema = $6 AND migration_status_type_id = $7 AND lease_expires_at < $8
RETURNING backend_pid
-- [2] → 1 row
INSERT INTO _pgdm.migration_record (target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, finished_at, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, pg_backend_pid(), $13, $14, $15)
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, started_at, finished_at, duration_ms, error_detail
-- [3] → 1 affected
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES (currval(pg_get_serial_sequence($1, $2)), $3, $4, $5, $6)

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, $3), set_config($4, $5, $6), pg_advisory_xact_lock(hashtext($7)), pg_advisory_xact_lock(hashtext($8))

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
-- [1] → 1 affected
INSERT INTO _pgdm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [2] → 1 affected
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES ($1, $2, $3, $4, $5)
-- [3]
COMMIT

-- flush · 1 RTT
-- [1] → 2 rows
SELECT oid, nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1)
-- [2] → 3 rows
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relkind, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity, pg_class.relispartition
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2)
-- [3] → 4 rows
SELECT extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC

-- flush · 1 RTT
-- [1] → 23 rows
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
-- [2] → 10 rows
SELECT pg_attrdef.adrelid, pg_attrdef.adnum, pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1)
-- [3] → 27 rows
SELECT pg_constraint.conrelid, pg_constraint.conname, pg_constraint.contype, pg_constraint.conkey, pg_constraint.confrelid, pg_constraint.confkey, pg_constraint.convalidated, pg_constraint.conenforced, pg_constraint.condeferrable, pg_constraint.condeferred, pg_constraint.conperiod, pg_get_constraintdef(pg_constraint.oid, $1), ref_ns.nspname AS ref_schema, ref_cls.relname AS ref_table
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
LEFT JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
WHERE pg_namespace.nspname = ANY($2) AND pg_constraint.conparentid = $3
-- [4] → 11 rows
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

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
UPDATE _pgdm.migration_record
SET
  migration_status_type_id = $1,
  finished_at = $2,
  locked_by = $3,
  lease_expires_at = $4,
  duration_ms = $5,
  after_snapshot_hash = $6
WHERE migration_record_id = $7 AND migration_status_type_id = $8
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, started_at, finished_at, duration_ms, error_detail
-- [3] → 1 affected
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, duration_ms, detail)
SELECT migration_record_id, cast($1 AS INTEGER), cast($2 AS INTEGER), cast(NULL AS TEXT)
FROM _pgdm.migration_record
WHERE migration_record_id = $3 AND finished_at = $4
-- [4]
COMMIT

-- flush · 1 RTT
-- [1]
UPDATE _pgdm.migration_record
SET
  migration_status_type_id = $1,
  finished_at = $2,
  locked_by = $3,
  lease_expires_at = $4,
  error_detail = $5
WHERE target_schema = $6 AND migration_status_type_id = $7 AND lease_expires_at < $8
RETURNING backend_pid
-- [2] → 1 row
INSERT INTO _pgdm.migration_record (target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, finished_at, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, pg_backend_pid(), $13, $14, $15)
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, started_at, finished_at, duration_ms, error_detail
-- [3] → 1 affected
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES (currval(pg_get_serial_sequence($1, $2)), $3, $4, $5, $6)

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, $3), set_config($4, $5, $6), pg_advisory_xact_lock(hashtext($7)), pg_advisory_xact_lock(hashtext($8))
-- [3]
ALTER TABLE desk.guest
  ADD CONSTRAINT guest_phone_e164_not_null NOT NULL phone_e164 NOT VALID
-- [4] → 1 affected
INSERT INTO _pgdm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [5] → 1 affected
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES ($1, $2, $3, $4, $5)
-- [6]
COMMIT

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, $3), set_config($4, $5, $6), pg_advisory_xact_lock(hashtext($7)), pg_advisory_xact_lock(hashtext($8))
-- [3]
ALTER TABLE desk.guest
  VALIDATE CONSTRAINT guest_phone_e164_not_null
-- [4] → 1 affected
INSERT INTO _pgdm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [5] → 1 affected
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES ($1, $2, $3, $4, $5)
-- [6]
COMMIT

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, $3), set_config($4, $5, $6), pg_advisory_xact_lock(hashtext($7)), pg_advisory_xact_lock(hashtext($8))
-- [3]
ALTER TABLE desk.guest
  ADD CONSTRAINT ck__guest__length_phone_e164_0__cjfcub CHECK (length(phone_e164) > 0) NOT VALID
-- [4] → 1 affected
INSERT INTO _pgdm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [5] → 1 affected
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES ($1, $2, $3, $4, $5)
-- [6]
COMMIT

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, $3), set_config($4, $5, $6), pg_advisory_xact_lock(hashtext($7)), pg_advisory_xact_lock(hashtext($8))
-- [3]
ALTER TABLE desk.guest
  VALIDATE CONSTRAINT ck__guest__length_phone_e164_0__cjfcub
-- [4] → 1 affected
INSERT INTO _pgdm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [5] → 1 affected
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES ($1, $2, $3, $4, $5)
-- [6]
COMMIT

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, $3), set_config($4, $5, $6), pg_advisory_xact_lock(hashtext($7)), pg_advisory_xact_lock(hashtext($8))
-- [3]
ANALYZE desk.guest
-- [4] → 1 affected
INSERT INTO _pgdm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [5] → 1 affected
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES ($1, $2, $3, $4, $5)
-- [6]
COMMIT

-- flush · 1 RTT
-- [1] → 1 row
UPDATE _pgdm.migration_record
SET backend_pid = $1
WHERE migration_record_id = $2 AND migration_status_type_id = $3
RETURNING migration_record_id

-- flush · 1 RTT
-- [1] → 1 row
SELECT migration_status_type_id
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
-- [1] → 2 rows
SELECT oid, nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1)
-- [2] → 3 rows
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relkind, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity, pg_class.relispartition
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2)
-- [3] → 4 rows
SELECT extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC

-- flush · 1 RTT
-- [1] → 23 rows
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
-- [2] → 10 rows
SELECT pg_attrdef.adrelid, pg_attrdef.adnum, pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1)
-- [3] → 29 rows
SELECT pg_constraint.conrelid, pg_constraint.conname, pg_constraint.contype, pg_constraint.conkey, pg_constraint.confrelid, pg_constraint.confkey, pg_constraint.convalidated, pg_constraint.conenforced, pg_constraint.condeferrable, pg_constraint.condeferred, pg_constraint.conperiod, pg_get_constraintdef(pg_constraint.oid, $1), ref_ns.nspname AS ref_schema, ref_cls.relname AS ref_table
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
LEFT JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
WHERE pg_namespace.nspname = ANY($2) AND pg_constraint.conparentid = $3
-- [4] → 12 rows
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

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
UPDATE _pgdm.migration_record
SET
  migration_status_type_id = $1,
  finished_at = $2,
  locked_by = $3,
  lease_expires_at = $4,
  duration_ms = $5,
  after_snapshot_hash = $6
WHERE migration_record_id = $7 AND migration_status_type_id = $8
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, started_at, finished_at, duration_ms, error_detail
-- [3] → 1 affected
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, duration_ms, detail)
SELECT migration_record_id, cast($1 AS INTEGER), cast($2 AS INTEGER), cast(NULL AS TEXT)
FROM _pgdm.migration_record
WHERE migration_record_id = $3 AND finished_at = $4
-- [4]
COMMIT

-- flush · 1 RTT
-- [1] → 3 rows
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, started_at, finished_at, duration_ms, error_detail
FROM _pgdm.migration_record
WHERE target_schema = $1
ORDER BY migration_record_id ASC
-- [2] → 11 rows
SELECT src_ns.nspname, src_cls.relname, pg_constraint.conname, ref_ns.nspname, ref_cls.relname
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class AS src_cls ON pg_constraint.conrelid = src_cls.oid
JOIN pg_catalog.pg_namespace AS src_ns ON src_cls.relnamespace = src_ns.oid
JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid

-- flush · 1 RTT
-- [1]
UPDATE _pgdm.migration_record
SET
  migration_status_type_id = $1,
  finished_at = $2,
  locked_by = $3,
  lease_expires_at = $4,
  error_detail = $5
WHERE target_schema = $6 AND migration_status_type_id = $7 AND lease_expires_at < $8
RETURNING backend_pid
-- [2] → 1 row
INSERT INTO _pgdm.migration_record (target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, finished_at, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, pg_backend_pid(), $13, $14, $15)
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, started_at, finished_at, duration_ms, error_detail
-- [3] → 1 affected
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES (currval(pg_get_serial_sequence($1, $2)), $3, $4, $5, $6)

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, $3), set_config($4, $5, $6), pg_advisory_xact_lock(hashtext($7)), pg_advisory_xact_lock(hashtext($8))
-- [3]
ALTER TABLE desk.guest
  DROP COLUMN IF EXISTS phone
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
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relkind, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity, pg_class.relispartition
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2)
-- [3] → 4 rows
SELECT extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC

-- flush · 1 RTT
-- [1] → 22 rows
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
-- [2] → 10 rows
SELECT pg_attrdef.adrelid, pg_attrdef.adnum, pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1)
-- [3] → 29 rows
SELECT pg_constraint.conrelid, pg_constraint.conname, pg_constraint.contype, pg_constraint.conkey, pg_constraint.confrelid, pg_constraint.confkey, pg_constraint.convalidated, pg_constraint.conenforced, pg_constraint.condeferrable, pg_constraint.condeferred, pg_constraint.conperiod, pg_get_constraintdef(pg_constraint.oid, $1), ref_ns.nspname AS ref_schema, ref_cls.relname AS ref_table
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
LEFT JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
WHERE pg_namespace.nspname = ANY($2) AND pg_constraint.conparentid = $3
-- [4] → 12 rows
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

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
UPDATE _pgdm.migration_record
SET
  migration_status_type_id = $1,
  finished_at = $2,
  locked_by = $3,
  lease_expires_at = $4,
  duration_ms = $5,
  after_snapshot_hash = $6
WHERE migration_record_id = $7 AND migration_status_type_id = $8
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, started_at, finished_at, duration_ms, error_detail
-- [3] → 1 affected
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, duration_ms, detail)
SELECT migration_record_id, cast($1 AS INTEGER), cast($2 AS INTEGER), cast(NULL AS TEXT)
FROM _pgdm.migration_record
WHERE migration_record_id = $3 AND finished_at = $4
-- [4]
COMMIT

-- flush · 1 RTT
-- [1] → 3 rows
SELECT first_name, phone_e164
FROM desk.guest
ORDER BY guest_id ASC

-- flush · 1 RTT
-- [1]
ANALYZE desk.guest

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
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, started_at, finished_at, duration_ms, error_detail
FROM _pgdm.migration_record
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_record_id DESC
LIMIT $3

-- flush · 1 RTT
-- [1] → 2 rows
SELECT oid, nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1)
-- [2] → 3 rows
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relkind, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity, pg_class.relispartition
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2)
-- [3] → 4 rows
SELECT extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC

-- flush · 1 RTT
-- [1] → 22 rows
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
-- [2] → 10 rows
SELECT pg_attrdef.adrelid, pg_attrdef.adnum, pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1)
-- [3] → 29 rows
SELECT pg_constraint.conrelid, pg_constraint.conname, pg_constraint.contype, pg_constraint.conkey, pg_constraint.confrelid, pg_constraint.confkey, pg_constraint.convalidated, pg_constraint.conenforced, pg_constraint.condeferrable, pg_constraint.condeferred, pg_constraint.conperiod, pg_get_constraintdef(pg_constraint.oid, $1), ref_ns.nspname AS ref_schema, ref_cls.relname AS ref_table
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
LEFT JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
WHERE pg_namespace.nspname = ANY($2) AND pg_constraint.conparentid = $3
-- [4] → 12 rows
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
