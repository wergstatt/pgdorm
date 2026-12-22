-- pgdorm wire transcript · example `mig_backfills_expand_contract`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 43

-- flush · 1 RTT
-- [1]
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
FROM _pgdorm.migration_record
WHERE target_schema = $1 AND migration_status_type_id = ANY($2)
ORDER BY migration_record_id ASC
-- [2]
SELECT pg_constraint.conname, src_ns.nspname, src_cls.relname, ref_ns.nspname, ref_cls.relname
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class AS src_cls ON pg_constraint.conrelid = src_cls.oid
JOIN pg_catalog.pg_namespace AS src_ns ON src_cls.relnamespace = src_ns.oid
JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
WHERE pg_constraint.conparentid = $1 AND (src_ns.nspname = ANY($2) AND (NOT (ref_ns.nspname = ANY($3))) OR ref_ns.nspname = ANY($4) AND (NOT (src_ns.nspname = ANY($5))))
ORDER BY pg_constraint.conname ASC

-- flush · 1 RTT
-- [1]
UPDATE _pgdorm.migration_record
SET
  migration_status_type_id = $1,
  finished_at = $2,
  error_detail = $3
WHERE target_schema = $4 AND migration_status_type_id = $5 AND lease_expires_at < $6
-- [2] → 1 row
INSERT INTO _pgdorm.migration_record (target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, finished_at, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15)
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
-- [3] → 1 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES (currval(pg_get_serial_sequence('_pgdorm.migration_record', 'migration_record_id')), $1, $2, $3, $4)
-- [4]
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
FROM _pgdorm.migration_record
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_record_id DESC
LIMIT $3

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 2 rows
SELECT set_config(u.k, u.v, true) FROM (SELECT k, v, ord FROM unnest($1, $2) WITH ORDINALITY AS t(k, v, ord) ORDER BY ord) AS u
-- [3] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1)), pg_advisory_xact_lock(hashtext($2))
-- [4]
ALTER TABLE desk.guest
  ADD COLUMN phone_e164 TEXT
-- [5] → 1 affected
INSERT INTO _pgdorm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, u.step_index, u.op_kind, u.target_table, u.sql_text, u.lock_mode, u.hazard, u.transactional, $2, cast(extract(EPOCH FROM clock_timestamp() - now()) * $3 AS INTEGER)
FROM unnest($4, $5, $6, $7, $8, $9, $10) WITH ORDINALITY AS u(step_index, op_kind, target_table, sql_text, lock_mode, hazard, transactional, ord)
-- [6] → 1 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, u.step_index, cast(extract(EPOCH FROM clock_timestamp() - now()) * $3 AS INTEGER), u.detail
FROM unnest($4, $5) WITH ORDINALITY AS u(step_index, detail, ord)
-- [7]
COMMIT

-- flush · 1 RTT
-- [1] → 2 rows
SELECT nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1)
ORDER BY nspname ASC
-- [2] → 3 rows
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_namespace.nspname ASC, pg_class.relname ASC
-- [3] → 2 rows
SELECT objid, refobjid
FROM pg_catalog.pg_depend
WHERE deptype = $1 AND classid = $2
-- [4] → 4 rows
SELECT oid, extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC

-- flush · 1 RTT
-- [1] → 23 rows
SELECT pg_attribute.attrelid, pg_attribute.attnum, pg_attribute.attname, pg_catalog.format_type(pg_attribute.atttypid, pg_attribute.atttypmod), pg_attribute.attnotnull, pg_attribute.attidentity, pg_attribute.attgenerated, pg_attribute.atttypid, pg_attribute.attndims, pg_namespace.nspname, pg_collation.collname, coll_ns.nspname
FROM pg_catalog.pg_attribute
LEFT JOIN pg_catalog.pg_type ON pg_attribute.atttypid = pg_type.oid
LEFT JOIN pg_catalog.pg_namespace ON pg_type.typnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_collation ON pg_attribute.attcollation = pg_collation.oid
LEFT JOIN pg_catalog.pg_namespace AS coll_ns ON pg_collation.collnamespace = coll_ns.oid
WHERE pg_attribute.attrelid = ANY($1) AND pg_attribute.attnum > $2 AND pg_attribute.attisdropped = $3
ORDER BY pg_attribute.attrelid ASC, pg_attribute.attnum ASC
-- [2] → 10 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 27 rows
SELECT conrelid, conname, contype, convalidated, conkey, confrelid, confkey, confdeltype, confdelsetcols, conindid, pg_catalog.pg_get_constraintdef(oid), condeferrable, condeferred, conenforced, conperiod
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 8 rows
SELECT pg_index.indrelid, pg_index.indexrelid, idx_cls.relname, pg_index.indkey, pg_index.indnatts, pg_index.indnkeyatts, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid), pg_am.amname, pg_catalog.pg_get_indexdef(pg_index.indexrelid), pg_index.indoption, pg_index.indnullsnotdistinct, idx_cls.reloptions
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS idx_cls ON pg_index.indexrelid = idx_cls.oid
JOIN pg_catalog.pg_am ON idx_cls.relam = pg_am.oid
WHERE pg_index.indrelid = ANY($1) AND pg_index.indisprimary = $2
ORDER BY idx_cls.relname ASC
-- [5]
SELECT partrelid, partstrat, partattrs
FROM pg_catalog.pg_partitioned_table
WHERE partrelid = ANY($1)
-- [6]
SELECT polrelid, polname, polcmd, polpermissive, pg_catalog.pg_get_expr(polqual, polrelid), pg_catalog.pg_get_expr(polwithcheck, polrelid), cast(polroles AS BIGINT[])
FROM pg_catalog.pg_policy
WHERE polrelid = ANY($1)
ORDER BY polname ASC
-- [7] → 2 rows
SELECT objoid, objsubid, description
FROM pg_catalog.pg_description
WHERE classoid = $1 AND objoid = ANY($2)

-- flush · 1 RTT
-- [1] → 1 row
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
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
-- [2] → 1 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES ($1, $2, $3, $4, $5)

-- flush · 1 RTT
-- [1]
UPDATE _pgdorm.migration_record
SET
  migration_status_type_id = $1,
  finished_at = $2,
  error_detail = $3
WHERE target_schema = $4 AND migration_status_type_id = $5 AND lease_expires_at < $6
-- [2] → 1 row
INSERT INTO _pgdorm.migration_record (target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, finished_at, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15)
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
-- [3] → 1 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES (currval(pg_get_serial_sequence('_pgdorm.migration_record', 'migration_record_id')), $1, $2, $3, $4)
-- [4] → 1 row
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
FROM _pgdorm.migration_record
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_record_id DESC
LIMIT $3

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 2 rows
SELECT set_config(u.k, u.v, true) FROM (SELECT k, v, ord FROM unnest($1, $2) WITH ORDINALITY AS t(k, v, ord) ORDER BY ord) AS u
-- [3] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1)), pg_advisory_xact_lock(hashtext($2))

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
INSERT INTO _pgdorm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, u.step_index, u.op_kind, u.target_table, u.sql_text, u.lock_mode, u.hazard, u.transactional, $2, cast(extract(EPOCH FROM clock_timestamp() - now()) * $3 AS INTEGER)
FROM unnest($4, $5, $6, $7, $8, $9, $10) WITH ORDINALITY AS u(step_index, op_kind, target_table, sql_text, lock_mode, hazard, transactional, ord)
-- [2] → 1 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, u.step_index, cast(extract(EPOCH FROM clock_timestamp() - now()) * $3 AS INTEGER), u.detail
FROM unnest($4, $5) WITH ORDINALITY AS u(step_index, detail, ord)
-- [3]
COMMIT

-- flush · 1 RTT
-- [1] → 2 rows
SELECT nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1)
ORDER BY nspname ASC
-- [2] → 3 rows
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_namespace.nspname ASC, pg_class.relname ASC
-- [3] → 2 rows
SELECT objid, refobjid
FROM pg_catalog.pg_depend
WHERE deptype = $1 AND classid = $2
-- [4] → 4 rows
SELECT oid, extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC

-- flush · 1 RTT
-- [1] → 23 rows
SELECT pg_attribute.attrelid, pg_attribute.attnum, pg_attribute.attname, pg_catalog.format_type(pg_attribute.atttypid, pg_attribute.atttypmod), pg_attribute.attnotnull, pg_attribute.attidentity, pg_attribute.attgenerated, pg_attribute.atttypid, pg_attribute.attndims, pg_namespace.nspname, pg_collation.collname, coll_ns.nspname
FROM pg_catalog.pg_attribute
LEFT JOIN pg_catalog.pg_type ON pg_attribute.atttypid = pg_type.oid
LEFT JOIN pg_catalog.pg_namespace ON pg_type.typnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_collation ON pg_attribute.attcollation = pg_collation.oid
LEFT JOIN pg_catalog.pg_namespace AS coll_ns ON pg_collation.collnamespace = coll_ns.oid
WHERE pg_attribute.attrelid = ANY($1) AND pg_attribute.attnum > $2 AND pg_attribute.attisdropped = $3
ORDER BY pg_attribute.attrelid ASC, pg_attribute.attnum ASC
-- [2] → 10 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 27 rows
SELECT conrelid, conname, contype, convalidated, conkey, confrelid, confkey, confdeltype, confdelsetcols, conindid, pg_catalog.pg_get_constraintdef(oid), condeferrable, condeferred, conenforced, conperiod
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 8 rows
SELECT pg_index.indrelid, pg_index.indexrelid, idx_cls.relname, pg_index.indkey, pg_index.indnatts, pg_index.indnkeyatts, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid), pg_am.amname, pg_catalog.pg_get_indexdef(pg_index.indexrelid), pg_index.indoption, pg_index.indnullsnotdistinct, idx_cls.reloptions
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS idx_cls ON pg_index.indexrelid = idx_cls.oid
JOIN pg_catalog.pg_am ON idx_cls.relam = pg_am.oid
WHERE pg_index.indrelid = ANY($1) AND pg_index.indisprimary = $2
ORDER BY idx_cls.relname ASC
-- [5]
SELECT partrelid, partstrat, partattrs
FROM pg_catalog.pg_partitioned_table
WHERE partrelid = ANY($1)
-- [6]
SELECT polrelid, polname, polcmd, polpermissive, pg_catalog.pg_get_expr(polqual, polrelid), pg_catalog.pg_get_expr(polwithcheck, polrelid), cast(polroles AS BIGINT[])
FROM pg_catalog.pg_policy
WHERE polrelid = ANY($1)
ORDER BY polname ASC
-- [7] → 2 rows
SELECT objoid, objsubid, description
FROM pg_catalog.pg_description
WHERE classoid = $1 AND objoid = ANY($2)

-- flush · 1 RTT
-- [1] → 1 row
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
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
-- [2] → 1 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES ($1, $2, $3, $4, $5)

-- flush · 1 RTT
-- [1]
UPDATE _pgdorm.migration_record
SET
  migration_status_type_id = $1,
  finished_at = $2,
  error_detail = $3
WHERE target_schema = $4 AND migration_status_type_id = $5 AND lease_expires_at < $6
-- [2] → 1 row
INSERT INTO _pgdorm.migration_record (target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, finished_at, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15)
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
-- [3] → 1 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES (currval(pg_get_serial_sequence('_pgdorm.migration_record', 'migration_record_id')), $1, $2, $3, $4)
-- [4] → 1 row
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
FROM _pgdorm.migration_record
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_record_id DESC
LIMIT $3

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 2 rows
SELECT set_config(u.k, u.v, true) FROM (SELECT k, v, ord FROM unnest($1, $2) WITH ORDINALITY AS t(k, v, ord) ORDER BY ord) AS u
-- [3] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1)), pg_advisory_xact_lock(hashtext($2))

-- flush · 1 RTT
-- [1]
SAVEPOINT sp_1

-- flush · 1 RTT
-- [1]
ALTER TABLE desk.guest
  ADD CONSTRAINT nn__guest__phone_e164__hdjlsc NOT NULL phone_e164 NOT VALID

-- flush · 1 RTT
-- [1]
RELEASE SAVEPOINT sp_1

-- flush · 1 RTT
-- [1]
ALTER TABLE desk.guest
  ADD CONSTRAINT ck__guest__length_phone_e164_0__jerxkp CHECK (length(phone_e164) > 0) NOT VALID
-- [2]
ANALYZE desk.guest
-- [3] → 3 affected
INSERT INTO _pgdorm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, u.step_index, u.op_kind, u.target_table, u.sql_text, u.lock_mode, u.hazard, u.transactional, $2, cast(extract(EPOCH FROM clock_timestamp() - now()) * $3 AS INTEGER)
FROM unnest($4, $5, $6, $7, $8, $9, $10) WITH ORDINALITY AS u(step_index, op_kind, target_table, sql_text, lock_mode, hazard, transactional, ord)
-- [4] → 3 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, u.step_index, cast(extract(EPOCH FROM clock_timestamp() - now()) * $3 AS INTEGER), u.detail
FROM unnest($4, $5) WITH ORDINALITY AS u(step_index, detail, ord)
-- [5]
COMMIT

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 2 rows
SELECT set_config(u.k, u.v, true) FROM (SELECT k, v, ord FROM unnest($1, $2) WITH ORDINALITY AS t(k, v, ord) ORDER BY ord) AS u
-- [3] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1)), pg_advisory_xact_lock(hashtext($2))
-- [4]
ALTER TABLE desk.guest
  VALIDATE CONSTRAINT nn__guest__phone_e164__hdjlsc
-- [5] → 1 affected
INSERT INTO _pgdorm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, u.step_index, u.op_kind, u.target_table, u.sql_text, u.lock_mode, u.hazard, u.transactional, $2, cast(extract(EPOCH FROM clock_timestamp() - now()) * $3 AS INTEGER)
FROM unnest($4, $5, $6, $7, $8, $9, $10) WITH ORDINALITY AS u(step_index, op_kind, target_table, sql_text, lock_mode, hazard, transactional, ord)
-- [6] → 1 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, u.step_index, cast(extract(EPOCH FROM clock_timestamp() - now()) * $3 AS INTEGER), u.detail
FROM unnest($4, $5) WITH ORDINALITY AS u(step_index, detail, ord)
-- [7]
COMMIT

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 2 rows
SELECT set_config(u.k, u.v, true) FROM (SELECT k, v, ord FROM unnest($1, $2) WITH ORDINALITY AS t(k, v, ord) ORDER BY ord) AS u
-- [3] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1)), pg_advisory_xact_lock(hashtext($2))
-- [4]
ALTER TABLE desk.guest
  VALIDATE CONSTRAINT ck__guest__length_phone_e164_0__jerxkp
-- [5] → 1 affected
INSERT INTO _pgdorm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, u.step_index, u.op_kind, u.target_table, u.sql_text, u.lock_mode, u.hazard, u.transactional, $2, cast(extract(EPOCH FROM clock_timestamp() - now()) * $3 AS INTEGER)
FROM unnest($4, $5, $6, $7, $8, $9, $10) WITH ORDINALITY AS u(step_index, op_kind, target_table, sql_text, lock_mode, hazard, transactional, ord)
-- [6] → 1 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, u.step_index, cast(extract(EPOCH FROM clock_timestamp() - now()) * $3 AS INTEGER), u.detail
FROM unnest($4, $5) WITH ORDINALITY AS u(step_index, detail, ord)
-- [7]
COMMIT

-- flush · 1 RTT
-- [1]
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix__guest__phone_e164__ojvxlx
  ON desk.guest (phone_e164)

-- flush · 1 RTT
-- [1] → 1 affected
UPDATE _pgdorm.migration_record
SET lease_expires_at = $1
WHERE migration_record_id = $2 AND migration_status_type_id = $3
-- [2] → 1 affected
INSERT INTO _pgdorm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [3] → 1 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES ($1, $2, $3, $4, $5)

-- flush · 1 RTT
-- [1] → 2 rows
SELECT nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1)
ORDER BY nspname ASC
-- [2] → 3 rows
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_namespace.nspname ASC, pg_class.relname ASC
-- [3] → 2 rows
SELECT objid, refobjid
FROM pg_catalog.pg_depend
WHERE deptype = $1 AND classid = $2
-- [4] → 4 rows
SELECT oid, extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC

-- flush · 1 RTT
-- [1] → 23 rows
SELECT pg_attribute.attrelid, pg_attribute.attnum, pg_attribute.attname, pg_catalog.format_type(pg_attribute.atttypid, pg_attribute.atttypmod), pg_attribute.attnotnull, pg_attribute.attidentity, pg_attribute.attgenerated, pg_attribute.atttypid, pg_attribute.attndims, pg_namespace.nspname, pg_collation.collname, coll_ns.nspname
FROM pg_catalog.pg_attribute
LEFT JOIN pg_catalog.pg_type ON pg_attribute.atttypid = pg_type.oid
LEFT JOIN pg_catalog.pg_namespace ON pg_type.typnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_collation ON pg_attribute.attcollation = pg_collation.oid
LEFT JOIN pg_catalog.pg_namespace AS coll_ns ON pg_collation.collnamespace = coll_ns.oid
WHERE pg_attribute.attrelid = ANY($1) AND pg_attribute.attnum > $2 AND pg_attribute.attisdropped = $3
ORDER BY pg_attribute.attrelid ASC, pg_attribute.attnum ASC
-- [2] → 10 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 29 rows
SELECT conrelid, conname, contype, convalidated, conkey, confrelid, confkey, confdeltype, confdelsetcols, conindid, pg_catalog.pg_get_constraintdef(oid), condeferrable, condeferred, conenforced, conperiod
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 9 rows
SELECT pg_index.indrelid, pg_index.indexrelid, idx_cls.relname, pg_index.indkey, pg_index.indnatts, pg_index.indnkeyatts, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid), pg_am.amname, pg_catalog.pg_get_indexdef(pg_index.indexrelid), pg_index.indoption, pg_index.indnullsnotdistinct, idx_cls.reloptions
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS idx_cls ON pg_index.indexrelid = idx_cls.oid
JOIN pg_catalog.pg_am ON idx_cls.relam = pg_am.oid
WHERE pg_index.indrelid = ANY($1) AND pg_index.indisprimary = $2
ORDER BY idx_cls.relname ASC
-- [5]
SELECT partrelid, partstrat, partattrs
FROM pg_catalog.pg_partitioned_table
WHERE partrelid = ANY($1)
-- [6]
SELECT polrelid, polname, polcmd, polpermissive, pg_catalog.pg_get_expr(polqual, polrelid), pg_catalog.pg_get_expr(polwithcheck, polrelid), cast(polroles AS BIGINT[])
FROM pg_catalog.pg_policy
WHERE polrelid = ANY($1)
ORDER BY polname ASC
-- [7] → 2 rows
SELECT objoid, objsubid, description
FROM pg_catalog.pg_description
WHERE classoid = $1 AND objoid = ANY($2)

-- flush · 1 RTT
-- [1] → 1 row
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
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
-- [2] → 1 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES ($1, $2, $3, $4, $5)

-- flush · 1 RTT
-- [1] → 3 rows
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
FROM _pgdorm.migration_record
WHERE target_schema = $1 AND migration_status_type_id = ANY($2)
ORDER BY migration_record_id ASC
-- [2]
SELECT pg_constraint.conname, src_ns.nspname, src_cls.relname, ref_ns.nspname, ref_cls.relname
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class AS src_cls ON pg_constraint.conrelid = src_cls.oid
JOIN pg_catalog.pg_namespace AS src_ns ON src_cls.relnamespace = src_ns.oid
JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
WHERE pg_constraint.conparentid = $1 AND (src_ns.nspname = ANY($2) AND (NOT (ref_ns.nspname = ANY($3))) OR ref_ns.nspname = ANY($4) AND (NOT (src_ns.nspname = ANY($5))))
ORDER BY pg_constraint.conname ASC

-- flush · 1 RTT
-- [1]
UPDATE _pgdorm.migration_record
SET
  migration_status_type_id = $1,
  finished_at = $2,
  error_detail = $3
WHERE target_schema = $4 AND migration_status_type_id = $5 AND lease_expires_at < $6
-- [2] → 1 row
INSERT INTO _pgdorm.migration_record (target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, finished_at, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15)
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
-- [3] → 1 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES (currval(pg_get_serial_sequence('_pgdorm.migration_record', 'migration_record_id')), $1, $2, $3, $4)
-- [4] → 1 row
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
FROM _pgdorm.migration_record
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_record_id DESC
LIMIT $3

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 2 rows
SELECT set_config(u.k, u.v, true) FROM (SELECT k, v, ord FROM unnest($1, $2) WITH ORDINALITY AS t(k, v, ord) ORDER BY ord) AS u
-- [3] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1)), pg_advisory_xact_lock(hashtext($2))
-- [4]
ALTER TABLE desk.guest
  DROP COLUMN IF EXISTS phone
-- [5] → 1 affected
INSERT INTO _pgdorm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, u.step_index, u.op_kind, u.target_table, u.sql_text, u.lock_mode, u.hazard, u.transactional, $2, cast(extract(EPOCH FROM clock_timestamp() - now()) * $3 AS INTEGER)
FROM unnest($4, $5, $6, $7, $8, $9, $10) WITH ORDINALITY AS u(step_index, op_kind, target_table, sql_text, lock_mode, hazard, transactional, ord)
-- [6] → 1 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, u.step_index, cast(extract(EPOCH FROM clock_timestamp() - now()) * $3 AS INTEGER), u.detail
FROM unnest($4, $5) WITH ORDINALITY AS u(step_index, detail, ord)
-- [7]
COMMIT

-- flush · 1 RTT
-- [1] → 2 rows
SELECT nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1)
ORDER BY nspname ASC
-- [2] → 3 rows
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_namespace.nspname ASC, pg_class.relname ASC
-- [3] → 2 rows
SELECT objid, refobjid
FROM pg_catalog.pg_depend
WHERE deptype = $1 AND classid = $2
-- [4] → 4 rows
SELECT oid, extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC

-- flush · 1 RTT
-- [1] → 22 rows
SELECT pg_attribute.attrelid, pg_attribute.attnum, pg_attribute.attname, pg_catalog.format_type(pg_attribute.atttypid, pg_attribute.atttypmod), pg_attribute.attnotnull, pg_attribute.attidentity, pg_attribute.attgenerated, pg_attribute.atttypid, pg_attribute.attndims, pg_namespace.nspname, pg_collation.collname, coll_ns.nspname
FROM pg_catalog.pg_attribute
LEFT JOIN pg_catalog.pg_type ON pg_attribute.atttypid = pg_type.oid
LEFT JOIN pg_catalog.pg_namespace ON pg_type.typnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_collation ON pg_attribute.attcollation = pg_collation.oid
LEFT JOIN pg_catalog.pg_namespace AS coll_ns ON pg_collation.collnamespace = coll_ns.oid
WHERE pg_attribute.attrelid = ANY($1) AND pg_attribute.attnum > $2 AND pg_attribute.attisdropped = $3
ORDER BY pg_attribute.attrelid ASC, pg_attribute.attnum ASC
-- [2] → 10 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 29 rows
SELECT conrelid, conname, contype, convalidated, conkey, confrelid, confkey, confdeltype, confdelsetcols, conindid, pg_catalog.pg_get_constraintdef(oid), condeferrable, condeferred, conenforced, conperiod
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 9 rows
SELECT pg_index.indrelid, pg_index.indexrelid, idx_cls.relname, pg_index.indkey, pg_index.indnatts, pg_index.indnkeyatts, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid), pg_am.amname, pg_catalog.pg_get_indexdef(pg_index.indexrelid), pg_index.indoption, pg_index.indnullsnotdistinct, idx_cls.reloptions
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS idx_cls ON pg_index.indexrelid = idx_cls.oid
JOIN pg_catalog.pg_am ON idx_cls.relam = pg_am.oid
WHERE pg_index.indrelid = ANY($1) AND pg_index.indisprimary = $2
ORDER BY idx_cls.relname ASC
-- [5]
SELECT partrelid, partstrat, partattrs
FROM pg_catalog.pg_partitioned_table
WHERE partrelid = ANY($1)
-- [6]
SELECT polrelid, polname, polcmd, polpermissive, pg_catalog.pg_get_expr(polqual, polrelid), pg_catalog.pg_get_expr(polwithcheck, polrelid), cast(polroles AS BIGINT[])
FROM pg_catalog.pg_policy
WHERE polrelid = ANY($1)
ORDER BY polname ASC
-- [7] → 2 rows
SELECT objoid, objsubid, description
FROM pg_catalog.pg_description
WHERE classoid = $1 AND objoid = ANY($2)
-- [8] → 4 rows
SELECT cast(species_type_id AS INTEGER), code
FROM core.species_type
ORDER BY species_type_id ASC
-- [9] → 4 rows
SELECT cast(loyalty_tier_type_id AS INTEGER), code
FROM core.loyalty_tier_type
ORDER BY loyalty_tier_type_id ASC

-- flush · 1 RTT
-- [1] → 1 row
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
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
-- [2] → 1 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES ($1, $2, $3, $4, $5)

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
-- [2] → 1 row
SELECT set_config($1, $2, true)
-- [3] → 2 rows
WITH claimed AS (
  SELECT guest_id
  FROM desk.guest
  WHERE peanut_points = $1
  ORDER BY guest_id ASC
  LIMIT $2
  FOR UPDATE
)
UPDATE desk.guest
SET peanut_points = $3
FROM claimed
WHERE guest.guest_id = claimed.guest_id
RETURNING guest.guest_id
-- [4]
COMMIT

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, true)
-- [3] → 1 row
WITH claimed AS (
  SELECT guest_id
  FROM desk.guest
  WHERE guest_id > $1 AND peanut_points = $2
  ORDER BY guest_id ASC
  LIMIT $3
  FOR UPDATE
)
UPDATE desk.guest
SET peanut_points = $4
FROM claimed
WHERE guest.guest_id = claimed.guest_id
RETURNING guest.guest_id
-- [4]
COMMIT

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, true)
-- [3]
WITH claimed AS (
  SELECT guest_id
  FROM desk.guest
  WHERE guest_id > $1 AND peanut_points = $2
  ORDER BY guest_id ASC
  LIMIT $3
  FOR UPDATE
)
UPDATE desk.guest
SET peanut_points = $4
FROM claimed
WHERE guest.guest_id = claimed.guest_id
RETURNING guest.guest_id
-- [4]
COMMIT

-- flush · 1 RTT
-- [1] → 1 row
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
FROM _pgdorm.migration_record
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_record_id DESC
LIMIT $3

-- flush · 1 RTT
-- [1] → 2 rows
SELECT nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1)
ORDER BY nspname ASC
-- [2] → 3 rows
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_namespace.nspname ASC, pg_class.relname ASC
-- [3] → 2 rows
SELECT objid, refobjid
FROM pg_catalog.pg_depend
WHERE deptype = $1 AND classid = $2
-- [4] → 4 rows
SELECT oid, extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC

-- flush · 1 RTT
-- [1] → 22 rows
SELECT pg_attribute.attrelid, pg_attribute.attnum, pg_attribute.attname, pg_catalog.format_type(pg_attribute.atttypid, pg_attribute.atttypmod), pg_attribute.attnotnull, pg_attribute.attidentity, pg_attribute.attgenerated, pg_attribute.atttypid, pg_attribute.attndims, pg_namespace.nspname, pg_collation.collname, coll_ns.nspname
FROM pg_catalog.pg_attribute
LEFT JOIN pg_catalog.pg_type ON pg_attribute.atttypid = pg_type.oid
LEFT JOIN pg_catalog.pg_namespace ON pg_type.typnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_collation ON pg_attribute.attcollation = pg_collation.oid
LEFT JOIN pg_catalog.pg_namespace AS coll_ns ON pg_collation.collnamespace = coll_ns.oid
WHERE pg_attribute.attrelid = ANY($1) AND pg_attribute.attnum > $2 AND pg_attribute.attisdropped = $3
ORDER BY pg_attribute.attrelid ASC, pg_attribute.attnum ASC
-- [2] → 10 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 29 rows
SELECT conrelid, conname, contype, convalidated, conkey, confrelid, confkey, confdeltype, confdelsetcols, conindid, pg_catalog.pg_get_constraintdef(oid), condeferrable, condeferred, conenforced, conperiod
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 9 rows
SELECT pg_index.indrelid, pg_index.indexrelid, idx_cls.relname, pg_index.indkey, pg_index.indnatts, pg_index.indnkeyatts, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid), pg_am.amname, pg_catalog.pg_get_indexdef(pg_index.indexrelid), pg_index.indoption, pg_index.indnullsnotdistinct, idx_cls.reloptions
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS idx_cls ON pg_index.indexrelid = idx_cls.oid
JOIN pg_catalog.pg_am ON idx_cls.relam = pg_am.oid
WHERE pg_index.indrelid = ANY($1) AND pg_index.indisprimary = $2
ORDER BY idx_cls.relname ASC
-- [5]
SELECT partrelid, partstrat, partattrs
FROM pg_catalog.pg_partitioned_table
WHERE partrelid = ANY($1)
-- [6]
SELECT polrelid, polname, polcmd, polpermissive, pg_catalog.pg_get_expr(polqual, polrelid), pg_catalog.pg_get_expr(polwithcheck, polrelid), cast(polroles AS BIGINT[])
FROM pg_catalog.pg_policy
WHERE polrelid = ANY($1)
ORDER BY polname ASC
-- [7] → 2 rows
SELECT objoid, objsubid, description
FROM pg_catalog.pg_description
WHERE classoid = $1 AND objoid = ANY($2)
-- [8] → 4 rows
SELECT cast(species_type_id AS INTEGER), code
FROM core.species_type
ORDER BY species_type_id ASC
-- [9] → 4 rows
SELECT cast(loyalty_tier_type_id AS INTEGER), code
FROM core.loyalty_tier_type
ORDER BY loyalty_tier_type_id ASC
