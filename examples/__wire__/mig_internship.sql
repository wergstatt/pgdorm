-- pgdorm wire transcript · example `mig_internship`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 193

-- flush 1 · 1 RTT
-- [1]
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC

-- flush 2 · 1 RTT
-- [1]
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC

-- flush 3 · 1 RTT
-- [1] → 1 row
SELECT pg_class.relname
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relname = $2

-- flush 4 · 1 RTT
-- [1]
SELECT
  migration_id,
  target_schema,
  version,
  parent_version,
  title,
  migration_mode_type_id,
  migration_status_type_id,
  checksum,
  ops_json,
  schema_snapshot,
  locked_by,
  lease_expires_at,
  started_at,
  finished_at,
  duration_ms,
  error_detail
FROM _pgdorm.migration
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_id DESC
LIMIT $3

-- flush 5 · 1 RTT
-- [1]
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC

-- flush 6 · 1 RTT
-- [1] → 1 row
SELECT pg_class.relname
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relname = $2

-- flush 7 · 1 RTT
-- [1]
SELECT
  migration_id,
  target_schema,
  version,
  parent_version,
  title,
  migration_mode_type_id,
  migration_status_type_id,
  checksum,
  ops_json,
  schema_snapshot,
  locked_by,
  lease_expires_at,
  started_at,
  finished_at,
  duration_ms,
  error_detail
FROM _pgdorm.migration
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_id DESC
LIMIT $3

-- flush 8 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))

-- flush 9 · 1 RTT
-- [1] → 1 row
SELECT oid, nspname
FROM pg_catalog.pg_namespace
WHERE nspname = $1

-- flush 10 · 1 RTT
-- [1] → 8 rows
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC

-- flush 11 · 1 RTT
-- [1] → 46 rows
SELECT
  attrelid,
  attnum,
  attname,
  pg_catalog.format_type(atttypid, atttypmod),
  attnotnull,
  attidentity,
  attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC
-- [2] → 3 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 54 rows
SELECT
  conrelid,
  conname,
  contype,
  convalidated,
  conkey,
  confrelid,
  confkey,
  confdeltype,
  confdelsetcols,
  conindid,
  pg_catalog.pg_get_constraintdef(oid),
  condeferrable,
  condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 17 rows
SELECT
  pg_index.indrelid,
  pg_index.indexrelid,
  idx_cls.relname,
  pg_index.indkey,
  pg_index.indnatts,
  pg_index.indnkeyatts,
  pg_index.indisunique,
  pg_index.indisprimary,
  pg_index.indisvalid,
  pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid),
  pg_am.amname,
  pg_catalog.pg_get_indexdef(pg_index.indexrelid),
  pg_index.indoption,
  pg_index.indnullsnotdistinct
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
SELECT
  view_nsp.nspname,
  view_cls.relname,
  view_cls.relkind,
  pg_depend.refobjid,
  pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4))
-- [7] → 4 rows
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC
-- [8] → 3 rows
SELECT migration_mode_type_id, code
FROM _pgdorm.migration_mode_type
ORDER BY migration_mode_type_id ASC
-- [9] → 4 rows
SELECT migration_status_type_id, code
FROM _pgdorm.migration_status_type
ORDER BY migration_status_type_id ASC
-- [10] → 7 rows
SELECT migration_event_type_id, code
FROM _pgdorm.migration_event_type
ORDER BY migration_event_type_id ASC
-- [11] → 4 rows
SELECT hazard_level_type_id, code
FROM _pgdorm.hazard_level_type
ORDER BY hazard_level_type_id ASC
-- [12] → 5 rows
SELECT lock_mode_type_id, code
FROM _pgdorm.lock_mode_type
ORDER BY lock_mode_type_id ASC

-- flush 12 · 1 RTT
-- [1]
COMMIT

-- flush 13 · 1 RTT
-- [1]
UPDATE _pgdorm.migration
SET
  migration_status_type_id = $1,
  finished_at = $2,
  error_detail = $3
WHERE target_schema = $4 AND migration_status_type_id = $5 AND lease_expires_at < $6

-- flush 14 · 1 RTT
-- [1] → 1 row
INSERT INTO _pgdorm.migration (
  target_schema,
  version,
  parent_version,
  title,
  migration_mode_type_id,
  migration_status_type_id,
  checksum,
  ops_json,
  schema_snapshot,
  locked_by,
  lease_expires_at,
  finished_at,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING
  migration_id,
  target_schema,
  version,
  parent_version,
  title,
  migration_mode_type_id,
  migration_status_type_id,
  checksum,
  ops_json,
  schema_snapshot,
  locked_by,
  lease_expires_at,
  started_at,
  finished_at,
  duration_ms,
  error_detail

-- flush 15 · 1 RTT
-- [1] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)

-- flush 16 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, true)
-- [3] → 1 row
SELECT set_config($1, $2, true)
-- [4] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))
-- [5]
CREATE TABLE IF NOT EXISTS region (
  region_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  code CHARACTER VARYING(8) NOT NULL,
  name TEXT NOT NULL,
  parent_region_id BIGINT,

  CONSTRAINT pk_rjsydubt PRIMARY KEY (region_id),
  CONSTRAINT uq_mkyshoqo UNIQUE (code),
  CONSTRAINT fk_czwvplpn FOREIGN KEY (parent_region_id)
    REFERENCES region (region_id) ON DELETE SET NULL DEFERRABLE INITIALLY DEFERRED
)
-- [6]
CREATE INDEX IF NOT EXISTS ix_oplurktf
  ON region (parent_region_id)
  WHERE parent_region_id IS NOT NULL
-- [7]
COMMIT

-- flush 17 · 1 RTT
-- [1] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [2] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [3] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [4] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)

-- flush 18 · 1 RTT
-- [1] → 1 row
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC

-- flush 19 · 1 RTT
-- [1] → 4 rows
SELECT
  attrelid,
  attnum,
  attname,
  pg_catalog.format_type(atttypid, atttypmod),
  attnotnull,
  attidentity,
  attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC
-- [2]
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 6 rows
SELECT
  conrelid,
  conname,
  contype,
  convalidated,
  conkey,
  confrelid,
  confkey,
  confdeltype,
  confdelsetcols,
  conindid,
  pg_catalog.pg_get_constraintdef(oid),
  condeferrable,
  condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 2 rows
SELECT
  pg_index.indrelid,
  pg_index.indexrelid,
  idx_cls.relname,
  pg_index.indkey,
  pg_index.indnatts,
  pg_index.indnkeyatts,
  pg_index.indisunique,
  pg_index.indisprimary,
  pg_index.indisvalid,
  pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid),
  pg_am.amname,
  pg_catalog.pg_get_indexdef(pg_index.indexrelid),
  pg_index.indoption,
  pg_index.indnullsnotdistinct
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
SELECT
  view_nsp.nspname,
  view_cls.relname,
  view_cls.relkind,
  pg_depend.refobjid,
  pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4))
-- [7] → 4 rows
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC

-- flush 20 · 1 RTT
-- [1] → 1 row
UPDATE _pgdorm.migration
SET
  migration_status_type_id = $1,
  schema_snapshot = $2,
  locked_by = $3,
  lease_expires_at = $4,
  finished_at = $5,
  duration_ms = $6
WHERE migration_id = $7
RETURNING
  migration_id,
  target_schema,
  version,
  parent_version,
  title,
  migration_mode_type_id,
  migration_status_type_id,
  checksum,
  ops_json,
  schema_snapshot,
  locked_by,
  lease_expires_at,
  started_at,
  finished_at,
  duration_ms,
  error_detail

-- flush 21 · 1 RTT
-- [1] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)

-- flush 22 · 1 RTT
-- [1] → 1 row
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC

-- flush 23 · 1 RTT
-- [1] → 4 rows
SELECT
  attrelid,
  attnum,
  attname,
  pg_catalog.format_type(atttypid, atttypmod),
  attnotnull,
  attidentity,
  attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC
-- [2]
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 6 rows
SELECT
  conrelid,
  conname,
  contype,
  convalidated,
  conkey,
  confrelid,
  confkey,
  confdeltype,
  confdelsetcols,
  conindid,
  pg_catalog.pg_get_constraintdef(oid),
  condeferrable,
  condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 2 rows
SELECT
  pg_index.indrelid,
  pg_index.indexrelid,
  idx_cls.relname,
  pg_index.indkey,
  pg_index.indnatts,
  pg_index.indnkeyatts,
  pg_index.indisunique,
  pg_index.indisprimary,
  pg_index.indisvalid,
  pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid),
  pg_am.amname,
  pg_catalog.pg_get_indexdef(pg_index.indexrelid),
  pg_index.indoption,
  pg_index.indnullsnotdistinct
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
SELECT
  view_nsp.nspname,
  view_cls.relname,
  view_cls.relkind,
  pg_depend.refobjid,
  pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4))
-- [7] → 4 rows
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC

-- flush 24 · 1 RTT
-- [1] → 1 row
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC

-- flush 25 · 1 RTT
-- [1] → 4 rows
SELECT
  attrelid,
  attnum,
  attname,
  pg_catalog.format_type(atttypid, atttypmod),
  attnotnull,
  attidentity,
  attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC
-- [2]
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 6 rows
SELECT
  conrelid,
  conname,
  contype,
  convalidated,
  conkey,
  confrelid,
  confkey,
  confdeltype,
  confdelsetcols,
  conindid,
  pg_catalog.pg_get_constraintdef(oid),
  condeferrable,
  condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 2 rows
SELECT
  pg_index.indrelid,
  pg_index.indexrelid,
  idx_cls.relname,
  pg_index.indkey,
  pg_index.indnatts,
  pg_index.indnkeyatts,
  pg_index.indisunique,
  pg_index.indisprimary,
  pg_index.indisvalid,
  pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid),
  pg_am.amname,
  pg_catalog.pg_get_indexdef(pg_index.indexrelid),
  pg_index.indoption,
  pg_index.indnullsnotdistinct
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
SELECT
  view_nsp.nspname,
  view_cls.relname,
  view_cls.relkind,
  pg_depend.refobjid,
  pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4))
-- [7] → 4 rows
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC

-- flush 26 · 1 RTT
-- [1] → 1 row
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC

-- flush 27 · 1 RTT
-- [1] → 4 rows
SELECT
  attrelid,
  attnum,
  attname,
  pg_catalog.format_type(atttypid, atttypmod),
  attnotnull,
  attidentity,
  attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC
-- [2]
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 6 rows
SELECT
  conrelid,
  conname,
  contype,
  convalidated,
  conkey,
  confrelid,
  confkey,
  confdeltype,
  confdelsetcols,
  conindid,
  pg_catalog.pg_get_constraintdef(oid),
  condeferrable,
  condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 2 rows
SELECT
  pg_index.indrelid,
  pg_index.indexrelid,
  idx_cls.relname,
  pg_index.indkey,
  pg_index.indnatts,
  pg_index.indnkeyatts,
  pg_index.indisunique,
  pg_index.indisprimary,
  pg_index.indisvalid,
  pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid),
  pg_am.amname,
  pg_catalog.pg_get_indexdef(pg_index.indexrelid),
  pg_index.indoption,
  pg_index.indnullsnotdistinct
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
SELECT
  view_nsp.nspname,
  view_cls.relname,
  view_cls.relkind,
  pg_depend.refobjid,
  pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4))
-- [7] → 4 rows
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC

-- flush 28 · 1 RTT
-- [1] → 1 row
SELECT pg_class.relname
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relname = $2

-- flush 29 · 1 RTT
-- [1] → 1 row
SELECT
  migration_id,
  target_schema,
  version,
  parent_version,
  title,
  migration_mode_type_id,
  migration_status_type_id,
  checksum,
  ops_json,
  schema_snapshot,
  locked_by,
  lease_expires_at,
  started_at,
  finished_at,
  duration_ms,
  error_detail
FROM _pgdorm.migration
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_id DESC
LIMIT $3

-- flush 30 · 1 RTT
-- [1] → 1 row
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC

-- flush 31 · 1 RTT
-- [1] → 4 rows
SELECT
  attrelid,
  attnum,
  attname,
  pg_catalog.format_type(atttypid, atttypmod),
  attnotnull,
  attidentity,
  attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC
-- [2]
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 6 rows
SELECT
  conrelid,
  conname,
  contype,
  convalidated,
  conkey,
  confrelid,
  confkey,
  confdeltype,
  confdelsetcols,
  conindid,
  pg_catalog.pg_get_constraintdef(oid),
  condeferrable,
  condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 2 rows
SELECT
  pg_index.indrelid,
  pg_index.indexrelid,
  idx_cls.relname,
  pg_index.indkey,
  pg_index.indnatts,
  pg_index.indnkeyatts,
  pg_index.indisunique,
  pg_index.indisprimary,
  pg_index.indisvalid,
  pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid),
  pg_am.amname,
  pg_catalog.pg_get_indexdef(pg_index.indexrelid),
  pg_index.indoption,
  pg_index.indnullsnotdistinct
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
SELECT
  view_nsp.nspname,
  view_cls.relname,
  view_cls.relkind,
  pg_depend.refobjid,
  pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4))
-- [7] → 4 rows
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC

-- flush 32 · 1 RTT
-- [1] → 1 row
SELECT pg_class.relname
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relname = $2

-- flush 33 · 1 RTT
-- [1] → 1 row
SELECT
  migration_id,
  target_schema,
  version,
  parent_version,
  title,
  migration_mode_type_id,
  migration_status_type_id,
  checksum,
  ops_json,
  schema_snapshot,
  locked_by,
  lease_expires_at,
  started_at,
  finished_at,
  duration_ms,
  error_detail
FROM _pgdorm.migration
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_id DESC
LIMIT $3

-- flush 34 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))

-- flush 35 · 1 RTT
-- [1] → 1 row
SELECT oid, nspname
FROM pg_catalog.pg_namespace
WHERE nspname = $1

-- flush 36 · 1 RTT
-- [1] → 8 rows
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC

-- flush 37 · 1 RTT
-- [1] → 46 rows
SELECT
  attrelid,
  attnum,
  attname,
  pg_catalog.format_type(atttypid, atttypmod),
  attnotnull,
  attidentity,
  attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC
-- [2] → 3 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 54 rows
SELECT
  conrelid,
  conname,
  contype,
  convalidated,
  conkey,
  confrelid,
  confkey,
  confdeltype,
  confdelsetcols,
  conindid,
  pg_catalog.pg_get_constraintdef(oid),
  condeferrable,
  condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 17 rows
SELECT
  pg_index.indrelid,
  pg_index.indexrelid,
  idx_cls.relname,
  pg_index.indkey,
  pg_index.indnatts,
  pg_index.indnkeyatts,
  pg_index.indisunique,
  pg_index.indisprimary,
  pg_index.indisvalid,
  pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid),
  pg_am.amname,
  pg_catalog.pg_get_indexdef(pg_index.indexrelid),
  pg_index.indoption,
  pg_index.indnullsnotdistinct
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
SELECT
  view_nsp.nspname,
  view_cls.relname,
  view_cls.relkind,
  pg_depend.refobjid,
  pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4))
-- [7] → 4 rows
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC
-- [8] → 3 rows
SELECT migration_mode_type_id, code
FROM _pgdorm.migration_mode_type
ORDER BY migration_mode_type_id ASC
-- [9] → 4 rows
SELECT migration_status_type_id, code
FROM _pgdorm.migration_status_type
ORDER BY migration_status_type_id ASC
-- [10] → 7 rows
SELECT migration_event_type_id, code
FROM _pgdorm.migration_event_type
ORDER BY migration_event_type_id ASC
-- [11] → 4 rows
SELECT hazard_level_type_id, code
FROM _pgdorm.hazard_level_type
ORDER BY hazard_level_type_id ASC
-- [12] → 5 rows
SELECT lock_mode_type_id, code
FROM _pgdorm.lock_mode_type
ORDER BY lock_mode_type_id ASC

-- flush 38 · 1 RTT
-- [1]
COMMIT

-- flush 39 · 1 RTT
-- [1]
UPDATE _pgdorm.migration
SET
  migration_status_type_id = $1,
  finished_at = $2,
  error_detail = $3
WHERE target_schema = $4 AND migration_status_type_id = $5 AND lease_expires_at < $6

-- flush 40 · 1 RTT
-- [1] → 1 row
INSERT INTO _pgdorm.migration (
  target_schema,
  version,
  parent_version,
  title,
  migration_mode_type_id,
  migration_status_type_id,
  checksum,
  ops_json,
  schema_snapshot,
  locked_by,
  lease_expires_at,
  finished_at,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING
  migration_id,
  target_schema,
  version,
  parent_version,
  title,
  migration_mode_type_id,
  migration_status_type_id,
  checksum,
  ops_json,
  schema_snapshot,
  locked_by,
  lease_expires_at,
  started_at,
  finished_at,
  duration_ms,
  error_detail

-- flush 41 · 1 RTT
-- [1] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)

-- flush 42 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, true)
-- [3] → 1 row
SELECT set_config($1, $2, true)
-- [4] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))
-- [5]
CREATE TABLE IF NOT EXISTS loyalty_tier_type (
  loyalty_tier_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_moawehkq PRIMARY KEY (loyalty_tier_type_id),
  CONSTRAINT uq_jharczyy UNIQUE (code)
)
-- [6] → 4 affected
INSERT INTO loyalty_tier_type (loyalty_tier_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (loyalty_tier_type_id) DO NOTHING
-- [7]
CREATE TABLE IF NOT EXISTS room_category_type (
  room_category_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_isqnmxfy PRIMARY KEY (room_category_type_id),
  CONSTRAINT uq_wzwrddnw UNIQUE (code)
)
-- [8] → 4 affected
INSERT INTO room_category_type (room_category_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (room_category_type_id) DO NOTHING
-- [9]
CREATE TABLE IF NOT EXISTS species_type (
  species_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_vjlybvfa PRIMARY KEY (species_type_id),
  CONSTRAINT uq_gctslywg UNIQUE (code)
)
-- [10] → 4 affected
INSERT INTO species_type (species_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (species_type_id) DO NOTHING
-- [11]
COMMIT

-- flush 43 · 1 RTT
-- [1] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [2] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [3] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [4] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [5] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [6] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [7] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [8] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [9] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [10] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [11] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [12] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)

-- flush 44 · 1 RTT
-- [1] → 4 rows
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC

-- flush 45 · 1 RTT
-- [1] → 10 rows
SELECT
  attrelid,
  attnum,
  attname,
  pg_catalog.format_type(atttypid, atttypmod),
  attnotnull,
  attidentity,
  attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC
-- [2]
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 18 rows
SELECT
  conrelid,
  conname,
  contype,
  convalidated,
  conkey,
  confrelid,
  confkey,
  confdeltype,
  confdelsetcols,
  conindid,
  pg_catalog.pg_get_constraintdef(oid),
  condeferrable,
  condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 5 rows
SELECT
  pg_index.indrelid,
  pg_index.indexrelid,
  idx_cls.relname,
  pg_index.indkey,
  pg_index.indnatts,
  pg_index.indnkeyatts,
  pg_index.indisunique,
  pg_index.indisprimary,
  pg_index.indisvalid,
  pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid),
  pg_am.amname,
  pg_catalog.pg_get_indexdef(pg_index.indexrelid),
  pg_index.indoption,
  pg_index.indnullsnotdistinct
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
SELECT
  view_nsp.nspname,
  view_cls.relname,
  view_cls.relkind,
  pg_depend.refobjid,
  pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4))
-- [7] → 4 rows
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC
-- [8] → 4 rows
SELECT species_type_id, code
FROM species_type
ORDER BY species_type_id ASC
-- [9] → 4 rows
SELECT room_category_type_id, code
FROM room_category_type
ORDER BY room_category_type_id ASC
-- [10] → 4 rows
SELECT loyalty_tier_type_id, code
FROM loyalty_tier_type
ORDER BY loyalty_tier_type_id ASC

-- flush 46 · 1 RTT
-- [1] → 1 row
UPDATE _pgdorm.migration
SET
  migration_status_type_id = $1,
  schema_snapshot = $2,
  locked_by = $3,
  lease_expires_at = $4,
  finished_at = $5,
  duration_ms = $6
WHERE migration_id = $7
RETURNING
  migration_id,
  target_schema,
  version,
  parent_version,
  title,
  migration_mode_type_id,
  migration_status_type_id,
  checksum,
  ops_json,
  schema_snapshot,
  locked_by,
  lease_expires_at,
  started_at,
  finished_at,
  duration_ms,
  error_detail

-- flush 47 · 1 RTT
-- [1] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)

-- flush 48 · 1 RTT
-- [1] → 4 rows
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC

-- flush 49 · 1 RTT
-- [1] → 10 rows
SELECT
  attrelid,
  attnum,
  attname,
  pg_catalog.format_type(atttypid, atttypmod),
  attnotnull,
  attidentity,
  attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC
-- [2]
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 18 rows
SELECT
  conrelid,
  conname,
  contype,
  convalidated,
  conkey,
  confrelid,
  confkey,
  confdeltype,
  confdelsetcols,
  conindid,
  pg_catalog.pg_get_constraintdef(oid),
  condeferrable,
  condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 5 rows
SELECT
  pg_index.indrelid,
  pg_index.indexrelid,
  idx_cls.relname,
  pg_index.indkey,
  pg_index.indnatts,
  pg_index.indnkeyatts,
  pg_index.indisunique,
  pg_index.indisprimary,
  pg_index.indisvalid,
  pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid),
  pg_am.amname,
  pg_catalog.pg_get_indexdef(pg_index.indexrelid),
  pg_index.indoption,
  pg_index.indnullsnotdistinct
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
SELECT
  view_nsp.nspname,
  view_cls.relname,
  view_cls.relkind,
  pg_depend.refobjid,
  pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4))
-- [7] → 4 rows
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC
-- [8] → 4 rows
SELECT species_type_id, code
FROM species_type
ORDER BY species_type_id ASC
-- [9] → 4 rows
SELECT room_category_type_id, code
FROM room_category_type
ORDER BY room_category_type_id ASC
-- [10] → 4 rows
SELECT loyalty_tier_type_id, code
FROM loyalty_tier_type
ORDER BY loyalty_tier_type_id ASC

-- flush 50 · 1 RTT
-- [1]
BEGIN
-- [2]
CREATE TEMP TABLE _pgdorm_canon_0 (
  dormitory_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  region_id BIGINT,
  code CHARACTER VARYING(8) NOT NULL,
  name TEXT NOT NULL,
  city TEXT NOT NULL,
  country CHARACTER VARYING(2) NOT NULL,
  timezone TEXT NOT NULL,
  check_in TIME WITHOUT TIME ZONE NOT NULL,
  check_out TIME WITHOUT TIME ZONE NOT NULL,
  city_tax NUMERIC(10,2) NOT NULL DEFAULT 2.50,
  opened_on DATE NOT NULL
) ON COMMIT DROP
-- [3]
CREATE TEMP TABLE _pgdorm_canon_1 (
  room_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  number CHARACTER VARYING(8) NOT NULL,
  floor SMALLINT NOT NULL,
  room_category_type_id INTEGER NOT NULL,
  max_weight_kg INTEGER NOT NULL DEFAULT 6000,
  max_guests SMALLINT NOT NULL,
  amenities TEXT[] NOT NULL,
  out_of_service BOOLEAN NOT NULL DEFAULT false,

  CONSTRAINT ck_pudrvrvh CHECK (max_guests BETWEEN 1 AND 8),
  CONSTRAINT ck_zbetsifn CHECK (max_weight_kg >= 500)
) ON COMMIT DROP

-- flush 51 · 1 RTT
-- [1] → 20 rows
SELECT pg_class.relname, pg_attribute.attnum, pg_attribute.attname
FROM pg_catalog.pg_attribute
JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1) AND pg_attribute.attnum > $2
-- [2] → 3 rows
SELECT pg_class.relname, pg_attrdef.adnum, pg_catalog.pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1)
-- [3] → 2 rows
SELECT pg_class.relname, pg_constraint.conname, pg_catalog.pg_get_constraintdef(pg_constraint.oid)
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1) AND pg_constraint.contype = $2

-- flush 52 · 1 RTT
-- [1] → 4 rows
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC

-- flush 53 · 1 RTT
-- [1] → 10 rows
SELECT
  attrelid,
  attnum,
  attname,
  pg_catalog.format_type(atttypid, atttypmod),
  attnotnull,
  attidentity,
  attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC
-- [2]
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 18 rows
SELECT
  conrelid,
  conname,
  contype,
  convalidated,
  conkey,
  confrelid,
  confkey,
  confdeltype,
  confdelsetcols,
  conindid,
  pg_catalog.pg_get_constraintdef(oid),
  condeferrable,
  condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 5 rows
SELECT
  pg_index.indrelid,
  pg_index.indexrelid,
  idx_cls.relname,
  pg_index.indkey,
  pg_index.indnatts,
  pg_index.indnkeyatts,
  pg_index.indisunique,
  pg_index.indisprimary,
  pg_index.indisvalid,
  pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid),
  pg_am.amname,
  pg_catalog.pg_get_indexdef(pg_index.indexrelid),
  pg_index.indoption,
  pg_index.indnullsnotdistinct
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
SELECT
  view_nsp.nspname,
  view_cls.relname,
  view_cls.relkind,
  pg_depend.refobjid,
  pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4))
-- [7] → 4 rows
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC
-- [8] → 4 rows
SELECT species_type_id, code
FROM species_type
ORDER BY species_type_id ASC
-- [9] → 4 rows
SELECT room_category_type_id, code
FROM room_category_type
ORDER BY room_category_type_id ASC
-- [10] → 4 rows
SELECT loyalty_tier_type_id, code
FROM loyalty_tier_type
ORDER BY loyalty_tier_type_id ASC

-- flush 54 · 1 RTT
-- [1] → 1 row
SELECT pg_class.relname
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relname = $2

-- flush 55 · 1 RTT
-- [1] → 1 row
SELECT
  migration_id,
  target_schema,
  version,
  parent_version,
  title,
  migration_mode_type_id,
  migration_status_type_id,
  checksum,
  ops_json,
  schema_snapshot,
  locked_by,
  lease_expires_at,
  started_at,
  finished_at,
  duration_ms,
  error_detail
FROM _pgdorm.migration
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_id DESC
LIMIT $3

-- flush 56 · 1 RTT
-- [1] → 4 rows
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC

-- flush 57 · 1 RTT
-- [1] → 10 rows
SELECT
  attrelid,
  attnum,
  attname,
  pg_catalog.format_type(atttypid, atttypmod),
  attnotnull,
  attidentity,
  attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC
-- [2]
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 18 rows
SELECT
  conrelid,
  conname,
  contype,
  convalidated,
  conkey,
  confrelid,
  confkey,
  confdeltype,
  confdelsetcols,
  conindid,
  pg_catalog.pg_get_constraintdef(oid),
  condeferrable,
  condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 5 rows
SELECT
  pg_index.indrelid,
  pg_index.indexrelid,
  idx_cls.relname,
  pg_index.indkey,
  pg_index.indnatts,
  pg_index.indnkeyatts,
  pg_index.indisunique,
  pg_index.indisprimary,
  pg_index.indisvalid,
  pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid),
  pg_am.amname,
  pg_catalog.pg_get_indexdef(pg_index.indexrelid),
  pg_index.indoption,
  pg_index.indnullsnotdistinct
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
SELECT
  view_nsp.nspname,
  view_cls.relname,
  view_cls.relkind,
  pg_depend.refobjid,
  pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4))
-- [7] → 4 rows
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC
-- [8] → 4 rows
SELECT species_type_id, code
FROM species_type
ORDER BY species_type_id ASC
-- [9] → 4 rows
SELECT room_category_type_id, code
FROM room_category_type
ORDER BY room_category_type_id ASC
-- [10] → 4 rows
SELECT loyalty_tier_type_id, code
FROM loyalty_tier_type
ORDER BY loyalty_tier_type_id ASC

-- flush 58 · 1 RTT
-- [1]
BEGIN
-- [2]
CREATE TEMP TABLE _pgdorm_canon_0 (
  dormitory_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  region_id BIGINT,
  code CHARACTER VARYING(8) NOT NULL,
  name TEXT NOT NULL,
  city TEXT NOT NULL,
  country CHARACTER VARYING(2) NOT NULL,
  timezone TEXT NOT NULL,
  check_in TIME WITHOUT TIME ZONE NOT NULL,
  check_out TIME WITHOUT TIME ZONE NOT NULL,
  city_tax NUMERIC(10,2) NOT NULL DEFAULT 2.50,
  opened_on DATE NOT NULL
) ON COMMIT DROP
-- [3]
CREATE TEMP TABLE _pgdorm_canon_1 (
  room_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  number CHARACTER VARYING(8) NOT NULL,
  floor SMALLINT NOT NULL,
  room_category_type_id INTEGER NOT NULL,
  max_weight_kg INTEGER NOT NULL DEFAULT 6000,
  max_guests SMALLINT NOT NULL,
  amenities TEXT[] NOT NULL,
  out_of_service BOOLEAN NOT NULL DEFAULT false,

  CONSTRAINT ck_pudrvrvh CHECK (max_guests BETWEEN 1 AND 8),
  CONSTRAINT ck_zbetsifn CHECK (max_weight_kg >= 500)
) ON COMMIT DROP

-- flush 59 · 1 RTT
-- [1] → 20 rows
SELECT pg_class.relname, pg_attribute.attnum, pg_attribute.attname
FROM pg_catalog.pg_attribute
JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1) AND pg_attribute.attnum > $2
-- [2] → 3 rows
SELECT pg_class.relname, pg_attrdef.adnum, pg_catalog.pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1)
-- [3] → 2 rows
SELECT pg_class.relname, pg_constraint.conname, pg_catalog.pg_get_constraintdef(pg_constraint.oid)
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1) AND pg_constraint.contype = $2

-- flush 60 · 1 RTT
-- [1] → 1 row
SELECT pg_class.relname
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relname = $2

-- flush 61 · 1 RTT
-- [1] → 1 row
SELECT
  migration_id,
  target_schema,
  version,
  parent_version,
  title,
  migration_mode_type_id,
  migration_status_type_id,
  checksum,
  ops_json,
  schema_snapshot,
  locked_by,
  lease_expires_at,
  started_at,
  finished_at,
  duration_ms,
  error_detail
FROM _pgdorm.migration
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_id DESC
LIMIT $3

-- flush 62 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))

-- flush 63 · 1 RTT
-- [1] → 1 row
SELECT oid, nspname
FROM pg_catalog.pg_namespace
WHERE nspname = $1

-- flush 64 · 1 RTT
-- [1] → 8 rows
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC

-- flush 65 · 1 RTT
-- [1] → 46 rows
SELECT
  attrelid,
  attnum,
  attname,
  pg_catalog.format_type(atttypid, atttypmod),
  attnotnull,
  attidentity,
  attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC
-- [2] → 3 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 54 rows
SELECT
  conrelid,
  conname,
  contype,
  convalidated,
  conkey,
  confrelid,
  confkey,
  confdeltype,
  confdelsetcols,
  conindid,
  pg_catalog.pg_get_constraintdef(oid),
  condeferrable,
  condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 17 rows
SELECT
  pg_index.indrelid,
  pg_index.indexrelid,
  idx_cls.relname,
  pg_index.indkey,
  pg_index.indnatts,
  pg_index.indnkeyatts,
  pg_index.indisunique,
  pg_index.indisprimary,
  pg_index.indisvalid,
  pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid),
  pg_am.amname,
  pg_catalog.pg_get_indexdef(pg_index.indexrelid),
  pg_index.indoption,
  pg_index.indnullsnotdistinct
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
SELECT
  view_nsp.nspname,
  view_cls.relname,
  view_cls.relkind,
  pg_depend.refobjid,
  pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4))
-- [7] → 4 rows
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC
-- [8] → 3 rows
SELECT migration_mode_type_id, code
FROM _pgdorm.migration_mode_type
ORDER BY migration_mode_type_id ASC
-- [9] → 4 rows
SELECT migration_status_type_id, code
FROM _pgdorm.migration_status_type
ORDER BY migration_status_type_id ASC
-- [10] → 7 rows
SELECT migration_event_type_id, code
FROM _pgdorm.migration_event_type
ORDER BY migration_event_type_id ASC
-- [11] → 4 rows
SELECT hazard_level_type_id, code
FROM _pgdorm.hazard_level_type
ORDER BY hazard_level_type_id ASC
-- [12] → 5 rows
SELECT lock_mode_type_id, code
FROM _pgdorm.lock_mode_type
ORDER BY lock_mode_type_id ASC

-- flush 66 · 1 RTT
-- [1]
COMMIT

-- flush 67 · 1 RTT
-- [1]
UPDATE _pgdorm.migration
SET
  migration_status_type_id = $1,
  finished_at = $2,
  error_detail = $3
WHERE target_schema = $4 AND migration_status_type_id = $5 AND lease_expires_at < $6

-- flush 68 · 1 RTT
-- [1] → 1 row
INSERT INTO _pgdorm.migration (
  target_schema,
  version,
  parent_version,
  title,
  migration_mode_type_id,
  migration_status_type_id,
  checksum,
  ops_json,
  schema_snapshot,
  locked_by,
  lease_expires_at,
  finished_at,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING
  migration_id,
  target_schema,
  version,
  parent_version,
  title,
  migration_mode_type_id,
  migration_status_type_id,
  checksum,
  ops_json,
  schema_snapshot,
  locked_by,
  lease_expires_at,
  started_at,
  finished_at,
  duration_ms,
  error_detail

-- flush 69 · 1 RTT
-- [1] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)

-- flush 70 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, true)
-- [3] → 1 row
SELECT set_config($1, $2, true)
-- [4] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))
-- [5]
CREATE TABLE IF NOT EXISTS dormitory (
  dormitory_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  region_id BIGINT,
  code CHARACTER VARYING(8) NOT NULL,
  name TEXT NOT NULL,
  city TEXT NOT NULL,
  country CHARACTER VARYING(2) NOT NULL,
  timezone TEXT NOT NULL,
  check_in TIME WITHOUT TIME ZONE NOT NULL,
  check_out TIME WITHOUT TIME ZONE NOT NULL,
  city_tax NUMERIC(10,2) NOT NULL DEFAULT 2.50,
  opened_on DATE NOT NULL,

  CONSTRAINT pk_urpuwojh PRIMARY KEY (dormitory_id),
  CONSTRAINT uq_ivjxbpoj UNIQUE (code),
  CONSTRAINT fk_hemmicsd FOREIGN KEY (region_id)
    REFERENCES region (region_id) ON DELETE SET NULL
)
-- [6]
CREATE INDEX IF NOT EXISTS ix_injmsxfq
  ON dormitory (region_id)
  WHERE region_id IS NOT NULL
-- [7]
CREATE TABLE IF NOT EXISTS room (
  room_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  number CHARACTER VARYING(8) NOT NULL,
  floor SMALLINT NOT NULL,
  room_category_type_id INTEGER NOT NULL,
  max_weight_kg INTEGER NOT NULL DEFAULT 6000,
  max_guests SMALLINT NOT NULL,
  amenities TEXT[] NOT NULL,
  out_of_service BOOLEAN NOT NULL DEFAULT false,

  CONSTRAINT pk_firfkjph PRIMARY KEY (room_id),
  CONSTRAINT uq_shlxfdur UNIQUE (dormitory_id, number),
  CONSTRAINT fk_bychcyoy FOREIGN KEY (room_category_type_id)
    REFERENCES room_category_type (room_category_type_id) ON DELETE RESTRICT,
  CONSTRAINT fk_jwckuaya FOREIGN KEY (dormitory_id)
    REFERENCES dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT ck_pudrvrvh CHECK (max_guests BETWEEN 1 AND 8),
  CONSTRAINT ck_zbetsifn CHECK (max_weight_kg >= 500)
)
-- [8]
CREATE INDEX IF NOT EXISTS ix_cgjpzwul
  ON room (dormitory_id, room_category_type_id)
  WHERE out_of_service IS FALSE
-- [9]
CREATE INDEX IF NOT EXISTS ix_hmmggazq
  ON room (room_category_type_id)
-- [10]
COMMIT

-- flush 71 · 1 RTT
-- [1] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [2] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [3] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [4] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [5] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [6] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [7] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [8] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [9] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [10] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)

-- flush 72 · 1 RTT
-- [1] → 6 rows
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC

-- flush 73 · 1 RTT
-- [1] → 30 rows
SELECT
  attrelid,
  attnum,
  attname,
  pg_catalog.format_type(atttypid, atttypmod),
  attnotnull,
  attidentity,
  attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC
-- [2] → 3 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 46 rows
SELECT
  conrelid,
  conname,
  contype,
  convalidated,
  conkey,
  confrelid,
  confkey,
  confdeltype,
  confdelsetcols,
  conindid,
  pg_catalog.pg_get_constraintdef(oid),
  condeferrable,
  condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 10 rows
SELECT
  pg_index.indrelid,
  pg_index.indexrelid,
  idx_cls.relname,
  pg_index.indkey,
  pg_index.indnatts,
  pg_index.indnkeyatts,
  pg_index.indisunique,
  pg_index.indisprimary,
  pg_index.indisvalid,
  pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid),
  pg_am.amname,
  pg_catalog.pg_get_indexdef(pg_index.indexrelid),
  pg_index.indoption,
  pg_index.indnullsnotdistinct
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
SELECT
  view_nsp.nspname,
  view_cls.relname,
  view_cls.relkind,
  pg_depend.refobjid,
  pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4))
-- [7] → 4 rows
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC
-- [8] → 4 rows
SELECT species_type_id, code
FROM species_type
ORDER BY species_type_id ASC
-- [9] → 4 rows
SELECT room_category_type_id, code
FROM room_category_type
ORDER BY room_category_type_id ASC
-- [10] → 4 rows
SELECT loyalty_tier_type_id, code
FROM loyalty_tier_type
ORDER BY loyalty_tier_type_id ASC

-- flush 74 · 1 RTT
-- [1] → 1 row
UPDATE _pgdorm.migration
SET
  migration_status_type_id = $1,
  schema_snapshot = $2,
  locked_by = $3,
  lease_expires_at = $4,
  finished_at = $5,
  duration_ms = $6
WHERE migration_id = $7
RETURNING
  migration_id,
  target_schema,
  version,
  parent_version,
  title,
  migration_mode_type_id,
  migration_status_type_id,
  checksum,
  ops_json,
  schema_snapshot,
  locked_by,
  lease_expires_at,
  started_at,
  finished_at,
  duration_ms,
  error_detail

-- flush 75 · 1 RTT
-- [1] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)

-- flush 76 · 1 RTT
-- [1] → 6 rows
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC

-- flush 77 · 1 RTT
-- [1] → 30 rows
SELECT
  attrelid,
  attnum,
  attname,
  pg_catalog.format_type(atttypid, atttypmod),
  attnotnull,
  attidentity,
  attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC
-- [2] → 3 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 46 rows
SELECT
  conrelid,
  conname,
  contype,
  convalidated,
  conkey,
  confrelid,
  confkey,
  confdeltype,
  confdelsetcols,
  conindid,
  pg_catalog.pg_get_constraintdef(oid),
  condeferrable,
  condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 10 rows
SELECT
  pg_index.indrelid,
  pg_index.indexrelid,
  idx_cls.relname,
  pg_index.indkey,
  pg_index.indnatts,
  pg_index.indnkeyatts,
  pg_index.indisunique,
  pg_index.indisprimary,
  pg_index.indisvalid,
  pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid),
  pg_am.amname,
  pg_catalog.pg_get_indexdef(pg_index.indexrelid),
  pg_index.indoption,
  pg_index.indnullsnotdistinct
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
SELECT
  view_nsp.nspname,
  view_cls.relname,
  view_cls.relkind,
  pg_depend.refobjid,
  pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4))
-- [7] → 4 rows
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC
-- [8] → 4 rows
SELECT species_type_id, code
FROM species_type
ORDER BY species_type_id ASC
-- [9] → 4 rows
SELECT room_category_type_id, code
FROM room_category_type
ORDER BY room_category_type_id ASC
-- [10] → 4 rows
SELECT loyalty_tier_type_id, code
FROM loyalty_tier_type
ORDER BY loyalty_tier_type_id ASC

-- flush 78 · 1 RTT
-- [1]
BEGIN
-- [2]
CREATE TEMP TABLE _pgdorm_canon_0 (
  dormitory_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  region_id BIGINT,
  code CHARACTER VARYING(8) NOT NULL,
  name TEXT NOT NULL,
  city TEXT NOT NULL,
  country CHARACTER VARYING(2) NOT NULL,
  timezone TEXT NOT NULL,
  check_in TIME WITHOUT TIME ZONE NOT NULL,
  check_out TIME WITHOUT TIME ZONE NOT NULL,
  city_tax NUMERIC(10,2) NOT NULL DEFAULT 2.50,
  opened_on DATE NOT NULL
) ON COMMIT DROP
-- [3]
CREATE TEMP TABLE _pgdorm_canon_1 (
  room_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  number CHARACTER VARYING(8) NOT NULL,
  floor SMALLINT NOT NULL,
  room_category_type_id INTEGER NOT NULL,
  max_weight_kg INTEGER NOT NULL DEFAULT 6000,
  max_guests SMALLINT NOT NULL,
  amenities TEXT[] NOT NULL,
  out_of_service BOOLEAN NOT NULL DEFAULT false,

  CONSTRAINT ck_pudrvrvh CHECK (max_guests BETWEEN 1 AND 8),
  CONSTRAINT ck_zbetsifn CHECK (max_weight_kg >= 500)
) ON COMMIT DROP
-- [4]
CREATE TEMP TABLE _pgdorm_canon_2 (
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
) ON COMMIT DROP

-- flush 79 · 1 RTT
-- [1] → 35 rows
SELECT pg_class.relname, pg_attribute.attnum, pg_attribute.attname
FROM pg_catalog.pg_attribute
JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1) AND pg_attribute.attnum > $2
-- [2] → 10 rows
SELECT pg_class.relname, pg_attrdef.adnum, pg_catalog.pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1)
-- [3] → 2 rows
SELECT pg_class.relname, pg_constraint.conname, pg_catalog.pg_get_constraintdef(pg_constraint.oid)
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1) AND pg_constraint.contype = $2

-- flush 80 · 1 RTT
-- [1] → 6 rows
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC

-- flush 81 · 1 RTT
-- [1] → 30 rows
SELECT
  attrelid,
  attnum,
  attname,
  pg_catalog.format_type(atttypid, atttypmod),
  attnotnull,
  attidentity,
  attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC
-- [2] → 3 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 46 rows
SELECT
  conrelid,
  conname,
  contype,
  convalidated,
  conkey,
  confrelid,
  confkey,
  confdeltype,
  confdelsetcols,
  conindid,
  pg_catalog.pg_get_constraintdef(oid),
  condeferrable,
  condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 10 rows
SELECT
  pg_index.indrelid,
  pg_index.indexrelid,
  idx_cls.relname,
  pg_index.indkey,
  pg_index.indnatts,
  pg_index.indnkeyatts,
  pg_index.indisunique,
  pg_index.indisprimary,
  pg_index.indisvalid,
  pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid),
  pg_am.amname,
  pg_catalog.pg_get_indexdef(pg_index.indexrelid),
  pg_index.indoption,
  pg_index.indnullsnotdistinct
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
SELECT
  view_nsp.nspname,
  view_cls.relname,
  view_cls.relkind,
  pg_depend.refobjid,
  pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4))
-- [7] → 4 rows
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC
-- [8] → 4 rows
SELECT species_type_id, code
FROM species_type
ORDER BY species_type_id ASC
-- [9] → 4 rows
SELECT room_category_type_id, code
FROM room_category_type
ORDER BY room_category_type_id ASC
-- [10] → 4 rows
SELECT loyalty_tier_type_id, code
FROM loyalty_tier_type
ORDER BY loyalty_tier_type_id ASC

-- flush 82 · 1 RTT
-- [1] → 1 row
SELECT pg_class.relname
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relname = $2

-- flush 83 · 1 RTT
-- [1] → 1 row
SELECT
  migration_id,
  target_schema,
  version,
  parent_version,
  title,
  migration_mode_type_id,
  migration_status_type_id,
  checksum,
  ops_json,
  schema_snapshot,
  locked_by,
  lease_expires_at,
  started_at,
  finished_at,
  duration_ms,
  error_detail
FROM _pgdorm.migration
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_id DESC
LIMIT $3

-- flush 84 · 1 RTT
-- [1] → 6 rows
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC

-- flush 85 · 1 RTT
-- [1] → 30 rows
SELECT
  attrelid,
  attnum,
  attname,
  pg_catalog.format_type(atttypid, atttypmod),
  attnotnull,
  attidentity,
  attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC
-- [2] → 3 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 46 rows
SELECT
  conrelid,
  conname,
  contype,
  convalidated,
  conkey,
  confrelid,
  confkey,
  confdeltype,
  confdelsetcols,
  conindid,
  pg_catalog.pg_get_constraintdef(oid),
  condeferrable,
  condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 10 rows
SELECT
  pg_index.indrelid,
  pg_index.indexrelid,
  idx_cls.relname,
  pg_index.indkey,
  pg_index.indnatts,
  pg_index.indnkeyatts,
  pg_index.indisunique,
  pg_index.indisprimary,
  pg_index.indisvalid,
  pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid),
  pg_am.amname,
  pg_catalog.pg_get_indexdef(pg_index.indexrelid),
  pg_index.indoption,
  pg_index.indnullsnotdistinct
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
SELECT
  view_nsp.nspname,
  view_cls.relname,
  view_cls.relkind,
  pg_depend.refobjid,
  pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4))
-- [7] → 4 rows
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC
-- [8] → 4 rows
SELECT species_type_id, code
FROM species_type
ORDER BY species_type_id ASC
-- [9] → 4 rows
SELECT room_category_type_id, code
FROM room_category_type
ORDER BY room_category_type_id ASC
-- [10] → 4 rows
SELECT loyalty_tier_type_id, code
FROM loyalty_tier_type
ORDER BY loyalty_tier_type_id ASC

-- flush 86 · 1 RTT
-- [1]
BEGIN
-- [2]
CREATE TEMP TABLE _pgdorm_canon_0 (
  dormitory_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  region_id BIGINT,
  code CHARACTER VARYING(8) NOT NULL,
  name TEXT NOT NULL,
  city TEXT NOT NULL,
  country CHARACTER VARYING(2) NOT NULL,
  timezone TEXT NOT NULL,
  check_in TIME WITHOUT TIME ZONE NOT NULL,
  check_out TIME WITHOUT TIME ZONE NOT NULL,
  city_tax NUMERIC(10,2) NOT NULL DEFAULT 2.50,
  opened_on DATE NOT NULL
) ON COMMIT DROP
-- [3]
CREATE TEMP TABLE _pgdorm_canon_1 (
  room_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  number CHARACTER VARYING(8) NOT NULL,
  floor SMALLINT NOT NULL,
  room_category_type_id INTEGER NOT NULL,
  max_weight_kg INTEGER NOT NULL DEFAULT 6000,
  max_guests SMALLINT NOT NULL,
  amenities TEXT[] NOT NULL,
  out_of_service BOOLEAN NOT NULL DEFAULT false,

  CONSTRAINT ck_pudrvrvh CHECK (max_guests BETWEEN 1 AND 8),
  CONSTRAINT ck_zbetsifn CHECK (max_weight_kg >= 500)
) ON COMMIT DROP
-- [4]
CREATE TEMP TABLE _pgdorm_canon_2 (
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
) ON COMMIT DROP

-- flush 87 · 1 RTT
-- [1] → 35 rows
SELECT pg_class.relname, pg_attribute.attnum, pg_attribute.attname
FROM pg_catalog.pg_attribute
JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1) AND pg_attribute.attnum > $2
-- [2] → 10 rows
SELECT pg_class.relname, pg_attrdef.adnum, pg_catalog.pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1)
-- [3] → 2 rows
SELECT pg_class.relname, pg_constraint.conname, pg_catalog.pg_get_constraintdef(pg_constraint.oid)
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1) AND pg_constraint.contype = $2

-- flush 88 · 1 RTT
-- [1] → 1 row
SELECT pg_class.relname
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relname = $2

-- flush 89 · 1 RTT
-- [1] → 1 row
SELECT
  migration_id,
  target_schema,
  version,
  parent_version,
  title,
  migration_mode_type_id,
  migration_status_type_id,
  checksum,
  ops_json,
  schema_snapshot,
  locked_by,
  lease_expires_at,
  started_at,
  finished_at,
  duration_ms,
  error_detail
FROM _pgdorm.migration
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_id DESC
LIMIT $3

-- flush 90 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))

-- flush 91 · 1 RTT
-- [1] → 1 row
SELECT oid, nspname
FROM pg_catalog.pg_namespace
WHERE nspname = $1

-- flush 92 · 1 RTT
-- [1] → 8 rows
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC

-- flush 93 · 1 RTT
-- [1] → 46 rows
SELECT
  attrelid,
  attnum,
  attname,
  pg_catalog.format_type(atttypid, atttypmod),
  attnotnull,
  attidentity,
  attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC
-- [2] → 3 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 54 rows
SELECT
  conrelid,
  conname,
  contype,
  convalidated,
  conkey,
  confrelid,
  confkey,
  confdeltype,
  confdelsetcols,
  conindid,
  pg_catalog.pg_get_constraintdef(oid),
  condeferrable,
  condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 17 rows
SELECT
  pg_index.indrelid,
  pg_index.indexrelid,
  idx_cls.relname,
  pg_index.indkey,
  pg_index.indnatts,
  pg_index.indnkeyatts,
  pg_index.indisunique,
  pg_index.indisprimary,
  pg_index.indisvalid,
  pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid),
  pg_am.amname,
  pg_catalog.pg_get_indexdef(pg_index.indexrelid),
  pg_index.indoption,
  pg_index.indnullsnotdistinct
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
SELECT
  view_nsp.nspname,
  view_cls.relname,
  view_cls.relkind,
  pg_depend.refobjid,
  pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4))
-- [7] → 4 rows
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC
-- [8] → 3 rows
SELECT migration_mode_type_id, code
FROM _pgdorm.migration_mode_type
ORDER BY migration_mode_type_id ASC
-- [9] → 4 rows
SELECT migration_status_type_id, code
FROM _pgdorm.migration_status_type
ORDER BY migration_status_type_id ASC
-- [10] → 7 rows
SELECT migration_event_type_id, code
FROM _pgdorm.migration_event_type
ORDER BY migration_event_type_id ASC
-- [11] → 4 rows
SELECT hazard_level_type_id, code
FROM _pgdorm.hazard_level_type
ORDER BY hazard_level_type_id ASC
-- [12] → 5 rows
SELECT lock_mode_type_id, code
FROM _pgdorm.lock_mode_type
ORDER BY lock_mode_type_id ASC

-- flush 94 · 1 RTT
-- [1]
COMMIT

-- flush 95 · 1 RTT
-- [1]
UPDATE _pgdorm.migration
SET
  migration_status_type_id = $1,
  finished_at = $2,
  error_detail = $3
WHERE target_schema = $4 AND migration_status_type_id = $5 AND lease_expires_at < $6

-- flush 96 · 1 RTT
-- [1] → 1 row
INSERT INTO _pgdorm.migration (
  target_schema,
  version,
  parent_version,
  title,
  migration_mode_type_id,
  migration_status_type_id,
  checksum,
  ops_json,
  schema_snapshot,
  locked_by,
  lease_expires_at,
  finished_at,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING
  migration_id,
  target_schema,
  version,
  parent_version,
  title,
  migration_mode_type_id,
  migration_status_type_id,
  checksum,
  ops_json,
  schema_snapshot,
  locked_by,
  lease_expires_at,
  started_at,
  finished_at,
  duration_ms,
  error_detail

-- flush 97 · 1 RTT
-- [1] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)

-- flush 98 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, true)
-- [3] → 1 row
SELECT set_config($1, $2, true)
-- [4] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))
-- [5]
CREATE TABLE IF NOT EXISTS guest (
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
    REFERENCES loyalty_tier_type (loyalty_tier_type_id) ON DELETE RESTRICT,
  CONSTRAINT fk_tfsdyncw FOREIGN KEY (species_type_id)
    REFERENCES species_type (species_type_id) ON DELETE RESTRICT
)
-- [6]
CREATE INDEX IF NOT EXISTS ix_ebqgezgc
  ON guest (species_type_id)
-- [7]
CREATE INDEX IF NOT EXISTS ix_hlopfaiy
  ON guest (last_name, guest_id)
-- [8]
CREATE INDEX IF NOT EXISTS ix_zklspgrt
  ON guest (loyalty_tier_type_id)
-- [9]
COMMIT

-- flush 99 · 1 RTT
-- [1] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [2] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [3] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [4] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [5] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [6] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [7] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [8] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)

-- flush 100 · 1 RTT
-- [1] → 7 rows
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC

-- flush 101 · 1 RTT
-- [1] → 45 rows
SELECT
  attrelid,
  attnum,
  attname,
  pg_catalog.format_type(atttypid, atttypmod),
  attnotnull,
  attidentity,
  attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC
-- [2] → 10 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 63 rows
SELECT
  conrelid,
  conname,
  contype,
  convalidated,
  conkey,
  confrelid,
  confkey,
  confdeltype,
  confdelsetcols,
  conindid,
  pg_catalog.pg_get_constraintdef(oid),
  condeferrable,
  condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 15 rows
SELECT
  pg_index.indrelid,
  pg_index.indexrelid,
  idx_cls.relname,
  pg_index.indkey,
  pg_index.indnatts,
  pg_index.indnkeyatts,
  pg_index.indisunique,
  pg_index.indisprimary,
  pg_index.indisvalid,
  pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid),
  pg_am.amname,
  pg_catalog.pg_get_indexdef(pg_index.indexrelid),
  pg_index.indoption,
  pg_index.indnullsnotdistinct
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
SELECT
  view_nsp.nspname,
  view_cls.relname,
  view_cls.relkind,
  pg_depend.refobjid,
  pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4))
-- [7] → 4 rows
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC
-- [8] → 4 rows
SELECT species_type_id, code
FROM species_type
ORDER BY species_type_id ASC
-- [9] → 4 rows
SELECT room_category_type_id, code
FROM room_category_type
ORDER BY room_category_type_id ASC
-- [10] → 4 rows
SELECT loyalty_tier_type_id, code
FROM loyalty_tier_type
ORDER BY loyalty_tier_type_id ASC

-- flush 102 · 1 RTT
-- [1] → 1 row
UPDATE _pgdorm.migration
SET
  migration_status_type_id = $1,
  schema_snapshot = $2,
  locked_by = $3,
  lease_expires_at = $4,
  finished_at = $5,
  duration_ms = $6
WHERE migration_id = $7
RETURNING
  migration_id,
  target_schema,
  version,
  parent_version,
  title,
  migration_mode_type_id,
  migration_status_type_id,
  checksum,
  ops_json,
  schema_snapshot,
  locked_by,
  lease_expires_at,
  started_at,
  finished_at,
  duration_ms,
  error_detail

-- flush 103 · 1 RTT
-- [1] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)

-- flush 104 · 1 RTT
-- [1] → 7 rows
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC

-- flush 105 · 1 RTT
-- [1] → 45 rows
SELECT
  attrelid,
  attnum,
  attname,
  pg_catalog.format_type(atttypid, atttypmod),
  attnotnull,
  attidentity,
  attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC
-- [2] → 10 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 63 rows
SELECT
  conrelid,
  conname,
  contype,
  convalidated,
  conkey,
  confrelid,
  confkey,
  confdeltype,
  confdelsetcols,
  conindid,
  pg_catalog.pg_get_constraintdef(oid),
  condeferrable,
  condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 15 rows
SELECT
  pg_index.indrelid,
  pg_index.indexrelid,
  idx_cls.relname,
  pg_index.indkey,
  pg_index.indnatts,
  pg_index.indnkeyatts,
  pg_index.indisunique,
  pg_index.indisprimary,
  pg_index.indisvalid,
  pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid),
  pg_am.amname,
  pg_catalog.pg_get_indexdef(pg_index.indexrelid),
  pg_index.indoption,
  pg_index.indnullsnotdistinct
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
SELECT
  view_nsp.nspname,
  view_cls.relname,
  view_cls.relkind,
  pg_depend.refobjid,
  pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4))
-- [7] → 4 rows
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC
-- [8] → 4 rows
SELECT species_type_id, code
FROM species_type
ORDER BY species_type_id ASC
-- [9] → 4 rows
SELECT room_category_type_id, code
FROM room_category_type
ORDER BY room_category_type_id ASC
-- [10] → 4 rows
SELECT loyalty_tier_type_id, code
FROM loyalty_tier_type
ORDER BY loyalty_tier_type_id ASC

-- flush 106 · 1 RTT
-- [1]
BEGIN
-- [2]
CREATE TEMP TABLE _pgdorm_canon_0 (
  dormitory_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  region_id BIGINT,
  code CHARACTER VARYING(8) NOT NULL,
  name TEXT NOT NULL,
  city TEXT NOT NULL,
  country CHARACTER VARYING(2) NOT NULL,
  timezone TEXT NOT NULL,
  check_in TIME WITHOUT TIME ZONE NOT NULL,
  check_out TIME WITHOUT TIME ZONE NOT NULL,
  city_tax NUMERIC(10,2) NOT NULL DEFAULT 2.50,
  opened_on DATE NOT NULL
) ON COMMIT DROP
-- [3]
CREATE TEMP TABLE _pgdorm_canon_1 (
  room_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  number CHARACTER VARYING(8) NOT NULL,
  floor SMALLINT NOT NULL,
  room_category_type_id INTEGER NOT NULL,
  max_weight_kg INTEGER NOT NULL DEFAULT 6000,
  max_guests SMALLINT NOT NULL,
  amenities TEXT[] NOT NULL,
  out_of_service BOOLEAN NOT NULL DEFAULT false,

  CONSTRAINT ck_pudrvrvh CHECK (max_guests BETWEEN 1 AND 8),
  CONSTRAINT ck_zbetsifn CHECK (max_weight_kg >= 500)
) ON COMMIT DROP
-- [4]
CREATE TEMP TABLE _pgdorm_canon_2 (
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
) ON COMMIT DROP
-- [5]
CREATE TEMP TABLE _pgdorm_canon_3 (
  booking_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  primary_guest_id BIGINT NOT NULL,
  booking_status_type_id INTEGER NOT NULL DEFAULT 2,
  booking_channel_type_id INTEGER NOT NULL DEFAULT 1,
  stay DATERANGE NOT NULL,
  reference_code TEXT NOT NULL,
  created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
  updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()
) ON COMMIT DROP

-- flush 107 · 1 RTT
-- [1] → 44 rows
SELECT pg_class.relname, pg_attribute.attnum, pg_attribute.attname
FROM pg_catalog.pg_attribute
JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1) AND pg_attribute.attnum > $2
-- [2] → 14 rows
SELECT pg_class.relname, pg_attrdef.adnum, pg_catalog.pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1)
-- [3] → 2 rows
SELECT pg_class.relname, pg_constraint.conname, pg_catalog.pg_get_constraintdef(pg_constraint.oid)
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1) AND pg_constraint.contype = $2

-- flush 108 · 1 RTT
-- [1] → 7 rows
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC

-- flush 109 · 1 RTT
-- [1] → 45 rows
SELECT
  attrelid,
  attnum,
  attname,
  pg_catalog.format_type(atttypid, atttypmod),
  attnotnull,
  attidentity,
  attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC
-- [2] → 10 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 63 rows
SELECT
  conrelid,
  conname,
  contype,
  convalidated,
  conkey,
  confrelid,
  confkey,
  confdeltype,
  confdelsetcols,
  conindid,
  pg_catalog.pg_get_constraintdef(oid),
  condeferrable,
  condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 15 rows
SELECT
  pg_index.indrelid,
  pg_index.indexrelid,
  idx_cls.relname,
  pg_index.indkey,
  pg_index.indnatts,
  pg_index.indnkeyatts,
  pg_index.indisunique,
  pg_index.indisprimary,
  pg_index.indisvalid,
  pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid),
  pg_am.amname,
  pg_catalog.pg_get_indexdef(pg_index.indexrelid),
  pg_index.indoption,
  pg_index.indnullsnotdistinct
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
SELECT
  view_nsp.nspname,
  view_cls.relname,
  view_cls.relkind,
  pg_depend.refobjid,
  pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4))
-- [7] → 4 rows
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC
-- [8] → 4 rows
SELECT species_type_id, code
FROM species_type
ORDER BY species_type_id ASC
-- [9] → 4 rows
SELECT room_category_type_id, code
FROM room_category_type
ORDER BY room_category_type_id ASC
-- [10] → 4 rows
SELECT loyalty_tier_type_id, code
FROM loyalty_tier_type
ORDER BY loyalty_tier_type_id ASC

-- flush 110 · 1 RTT
-- [1] → 1 row
SELECT pg_class.relname
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relname = $2

-- flush 111 · 1 RTT
-- [1] → 1 row
SELECT
  migration_id,
  target_schema,
  version,
  parent_version,
  title,
  migration_mode_type_id,
  migration_status_type_id,
  checksum,
  ops_json,
  schema_snapshot,
  locked_by,
  lease_expires_at,
  started_at,
  finished_at,
  duration_ms,
  error_detail
FROM _pgdorm.migration
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_id DESC
LIMIT $3

-- flush 112 · 1 RTT
-- [1] → 7 rows
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC

-- flush 113 · 1 RTT
-- [1] → 45 rows
SELECT
  attrelid,
  attnum,
  attname,
  pg_catalog.format_type(atttypid, atttypmod),
  attnotnull,
  attidentity,
  attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC
-- [2] → 10 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 63 rows
SELECT
  conrelid,
  conname,
  contype,
  convalidated,
  conkey,
  confrelid,
  confkey,
  confdeltype,
  confdelsetcols,
  conindid,
  pg_catalog.pg_get_constraintdef(oid),
  condeferrable,
  condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 15 rows
SELECT
  pg_index.indrelid,
  pg_index.indexrelid,
  idx_cls.relname,
  pg_index.indkey,
  pg_index.indnatts,
  pg_index.indnkeyatts,
  pg_index.indisunique,
  pg_index.indisprimary,
  pg_index.indisvalid,
  pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid),
  pg_am.amname,
  pg_catalog.pg_get_indexdef(pg_index.indexrelid),
  pg_index.indoption,
  pg_index.indnullsnotdistinct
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
SELECT
  view_nsp.nspname,
  view_cls.relname,
  view_cls.relkind,
  pg_depend.refobjid,
  pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4))
-- [7] → 4 rows
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC
-- [8] → 4 rows
SELECT species_type_id, code
FROM species_type
ORDER BY species_type_id ASC
-- [9] → 4 rows
SELECT room_category_type_id, code
FROM room_category_type
ORDER BY room_category_type_id ASC
-- [10] → 4 rows
SELECT loyalty_tier_type_id, code
FROM loyalty_tier_type
ORDER BY loyalty_tier_type_id ASC

-- flush 114 · 1 RTT
-- [1]
BEGIN
-- [2]
CREATE TEMP TABLE _pgdorm_canon_0 (
  dormitory_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  region_id BIGINT,
  code CHARACTER VARYING(8) NOT NULL,
  name TEXT NOT NULL,
  city TEXT NOT NULL,
  country CHARACTER VARYING(2) NOT NULL,
  timezone TEXT NOT NULL,
  check_in TIME WITHOUT TIME ZONE NOT NULL,
  check_out TIME WITHOUT TIME ZONE NOT NULL,
  city_tax NUMERIC(10,2) NOT NULL DEFAULT 2.50,
  opened_on DATE NOT NULL
) ON COMMIT DROP
-- [3]
CREATE TEMP TABLE _pgdorm_canon_1 (
  room_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  number CHARACTER VARYING(8) NOT NULL,
  floor SMALLINT NOT NULL,
  room_category_type_id INTEGER NOT NULL,
  max_weight_kg INTEGER NOT NULL DEFAULT 6000,
  max_guests SMALLINT NOT NULL,
  amenities TEXT[] NOT NULL,
  out_of_service BOOLEAN NOT NULL DEFAULT false,

  CONSTRAINT ck_pudrvrvh CHECK (max_guests BETWEEN 1 AND 8),
  CONSTRAINT ck_zbetsifn CHECK (max_weight_kg >= 500)
) ON COMMIT DROP
-- [4]
CREATE TEMP TABLE _pgdorm_canon_2 (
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
) ON COMMIT DROP
-- [5]
CREATE TEMP TABLE _pgdorm_canon_3 (
  booking_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  primary_guest_id BIGINT NOT NULL,
  booking_status_type_id INTEGER NOT NULL DEFAULT 2,
  booking_channel_type_id INTEGER NOT NULL DEFAULT 1,
  stay DATERANGE NOT NULL,
  reference_code TEXT NOT NULL,
  created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
  updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()
) ON COMMIT DROP

-- flush 115 · 1 RTT
-- [1] → 44 rows
SELECT pg_class.relname, pg_attribute.attnum, pg_attribute.attname
FROM pg_catalog.pg_attribute
JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1) AND pg_attribute.attnum > $2
-- [2] → 14 rows
SELECT pg_class.relname, pg_attrdef.adnum, pg_catalog.pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1)
-- [3] → 2 rows
SELECT pg_class.relname, pg_constraint.conname, pg_catalog.pg_get_constraintdef(pg_constraint.oid)
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1) AND pg_constraint.contype = $2

-- flush 116 · 1 RTT
-- [1] → 1 row
SELECT pg_class.relname
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relname = $2

-- flush 117 · 1 RTT
-- [1] → 1 row
SELECT
  migration_id,
  target_schema,
  version,
  parent_version,
  title,
  migration_mode_type_id,
  migration_status_type_id,
  checksum,
  ops_json,
  schema_snapshot,
  locked_by,
  lease_expires_at,
  started_at,
  finished_at,
  duration_ms,
  error_detail
FROM _pgdorm.migration
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_id DESC
LIMIT $3

-- flush 118 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))

-- flush 119 · 1 RTT
-- [1] → 1 row
SELECT oid, nspname
FROM pg_catalog.pg_namespace
WHERE nspname = $1

-- flush 120 · 1 RTT
-- [1] → 8 rows
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC

-- flush 121 · 1 RTT
-- [1] → 46 rows
SELECT
  attrelid,
  attnum,
  attname,
  pg_catalog.format_type(atttypid, atttypmod),
  attnotnull,
  attidentity,
  attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC
-- [2] → 3 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 54 rows
SELECT
  conrelid,
  conname,
  contype,
  convalidated,
  conkey,
  confrelid,
  confkey,
  confdeltype,
  confdelsetcols,
  conindid,
  pg_catalog.pg_get_constraintdef(oid),
  condeferrable,
  condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 17 rows
SELECT
  pg_index.indrelid,
  pg_index.indexrelid,
  idx_cls.relname,
  pg_index.indkey,
  pg_index.indnatts,
  pg_index.indnkeyatts,
  pg_index.indisunique,
  pg_index.indisprimary,
  pg_index.indisvalid,
  pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid),
  pg_am.amname,
  pg_catalog.pg_get_indexdef(pg_index.indexrelid),
  pg_index.indoption,
  pg_index.indnullsnotdistinct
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
SELECT
  view_nsp.nspname,
  view_cls.relname,
  view_cls.relkind,
  pg_depend.refobjid,
  pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4))
-- [7] → 4 rows
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC
-- [8] → 3 rows
SELECT migration_mode_type_id, code
FROM _pgdorm.migration_mode_type
ORDER BY migration_mode_type_id ASC
-- [9] → 4 rows
SELECT migration_status_type_id, code
FROM _pgdorm.migration_status_type
ORDER BY migration_status_type_id ASC
-- [10] → 7 rows
SELECT migration_event_type_id, code
FROM _pgdorm.migration_event_type
ORDER BY migration_event_type_id ASC
-- [11] → 4 rows
SELECT hazard_level_type_id, code
FROM _pgdorm.hazard_level_type
ORDER BY hazard_level_type_id ASC
-- [12] → 5 rows
SELECT lock_mode_type_id, code
FROM _pgdorm.lock_mode_type
ORDER BY lock_mode_type_id ASC

-- flush 122 · 1 RTT
-- [1]
COMMIT

-- flush 123 · 1 RTT
-- [1]
UPDATE _pgdorm.migration
SET
  migration_status_type_id = $1,
  finished_at = $2,
  error_detail = $3
WHERE target_schema = $4 AND migration_status_type_id = $5 AND lease_expires_at < $6

-- flush 124 · 1 RTT
-- [1] → 1 row
INSERT INTO _pgdorm.migration (
  target_schema,
  version,
  parent_version,
  title,
  migration_mode_type_id,
  migration_status_type_id,
  checksum,
  ops_json,
  schema_snapshot,
  locked_by,
  lease_expires_at,
  finished_at,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING
  migration_id,
  target_schema,
  version,
  parent_version,
  title,
  migration_mode_type_id,
  migration_status_type_id,
  checksum,
  ops_json,
  schema_snapshot,
  locked_by,
  lease_expires_at,
  started_at,
  finished_at,
  duration_ms,
  error_detail

-- flush 125 · 1 RTT
-- [1] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)

-- flush 126 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, true)
-- [3] → 1 row
SELECT set_config($1, $2, true)
-- [4] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))
-- [5]
CREATE TABLE IF NOT EXISTS booking_channel_type (
  booking_channel_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_syomxykx PRIMARY KEY (booking_channel_type_id),
  CONSTRAINT uq_ejhlwkrw UNIQUE (code)
)
-- [6] → 3 affected
INSERT INTO booking_channel_type (booking_channel_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6)
ON CONFLICT (booking_channel_type_id) DO NOTHING
-- [7]
CREATE TABLE IF NOT EXISTS booking_status_type (
  booking_status_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_tvoondlt PRIMARY KEY (booking_status_type_id),
  CONSTRAINT uq_dqtlqyuy UNIQUE (code)
)
-- [8] → 5 affected
INSERT INTO booking_status_type (booking_status_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8), ($9, $10)
ON CONFLICT (booking_status_type_id) DO NOTHING
-- [9]
CREATE TABLE IF NOT EXISTS rate (
  rate_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  room_category_type_id INTEGER NOT NULL,
  valid_during DATERANGE NOT NULL,
  nightly_price NUMERIC(10,2) NOT NULL,

  CONSTRAINT pk_kxdoprrl PRIMARY KEY (rate_id),
  CONSTRAINT tu_wvgwespn UNIQUE (dormitory_id, room_category_type_id, valid_during WITHOUT OVERLAPS),
  CONSTRAINT fk_btvqvwgh FOREIGN KEY (dormitory_id)
    REFERENCES dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT fk_etpolqpn FOREIGN KEY (room_category_type_id)
    REFERENCES room_category_type (room_category_type_id) ON DELETE RESTRICT
)
-- [10]
CREATE INDEX IF NOT EXISTS ix_miunbiwb
  ON rate (room_category_type_id)
-- [11]
CREATE INDEX IF NOT EXISTS ix_peqsrvxp
  ON rate (dormitory_id)
-- [12]
CREATE TABLE IF NOT EXISTS booking (
  booking_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  primary_guest_id BIGINT NOT NULL,
  booking_status_type_id INTEGER NOT NULL DEFAULT 2,
  booking_channel_type_id INTEGER NOT NULL DEFAULT 1,
  stay DATERANGE NOT NULL,
  reference_code TEXT NOT NULL,
  created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
  updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),

  CONSTRAINT pk_pqoixbdn PRIMARY KEY (booking_id),
  CONSTRAINT uq_jdwdrdoy UNIQUE (reference_code),
  CONSTRAINT fk_ehvcwbxj FOREIGN KEY (booking_status_type_id)
    REFERENCES booking_status_type (booking_status_type_id) ON DELETE RESTRICT,
  CONSTRAINT fk_kmdrxfhm FOREIGN KEY (dormitory_id)
    REFERENCES dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT fk_txdzmfwe FOREIGN KEY (primary_guest_id)
    REFERENCES guest (guest_id) ON DELETE RESTRICT,
  CONSTRAINT fk_yvntgxmo FOREIGN KEY (booking_channel_type_id)
    REFERENCES booking_channel_type (booking_channel_type_id) ON DELETE RESTRICT
)
-- [13]
CREATE INDEX IF NOT EXISTS ix_anoydxhl
  ON booking (primary_guest_id)
-- [14]
CREATE INDEX IF NOT EXISTS ix_mlojkudg
  ON booking (booking_status_type_id)
-- [15]
CREATE INDEX IF NOT EXISTS ix_tzapozhe
  ON booking (booking_channel_type_id)
-- [16]
CREATE INDEX IF NOT EXISTS ix_ypybwupj
  ON booking (dormitory_id)
-- [17]
CREATE TABLE IF NOT EXISTS booking_guest (
  booking_guest_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  booking_id BIGINT NOT NULL,
  guest_id BIGINT NOT NULL,

  CONSTRAINT pk_hpkocowq PRIMARY KEY (booking_guest_id),
  CONSTRAINT uq_shpxujmv UNIQUE (booking_id, guest_id),
  CONSTRAINT fk_kmscejts FOREIGN KEY (guest_id)
    REFERENCES guest (guest_id) ON DELETE RESTRICT,
  CONSTRAINT fk_owzaamxo FOREIGN KEY (booking_id)
    REFERENCES booking (booking_id) ON DELETE CASCADE
)
-- [18]
CREATE INDEX IF NOT EXISTS ix_tkafqkqu
  ON booking_guest (guest_id)
-- [19]
CREATE TABLE IF NOT EXISTS room_assignment (
  room_id BIGINT NOT NULL,
  stay DATERANGE NOT NULL,
  booking_id BIGINT NOT NULL,

  CONSTRAINT tp_wzmntgpa PRIMARY KEY (room_id, stay WITHOUT OVERLAPS),
  CONSTRAINT fk_dqbvthyd FOREIGN KEY (room_id)
    REFERENCES room (room_id) ON DELETE CASCADE,
  CONSTRAINT fk_ihznyawr FOREIGN KEY (booking_id)
    REFERENCES booking (booking_id) ON DELETE CASCADE
)
-- [20]
CREATE INDEX IF NOT EXISTS ix_jlmokwcq
  ON room_assignment (booking_id)
-- [21]
CREATE INDEX IF NOT EXISTS ix_xenndxug
  ON room_assignment (room_id)
-- [22]
COMMIT

-- flush 127 · 1 RTT
-- [1] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [2] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [3] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [4] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [5] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [6] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [7] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [8] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [9] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [10] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [11] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [12] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [13] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [14] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [15] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [16] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [17] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [18] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [19] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [20] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [21] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [22] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [23] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [24] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [25] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [26] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [27] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [28] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [29] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [30] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [31] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [32] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [33] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [34] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)

-- flush 128 · 1 RTT
-- [1] → 13 rows
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC

-- flush 129 · 1 RTT
-- [1] → 69 rows
SELECT
  attrelid,
  attnum,
  attname,
  pg_catalog.format_type(atttypid, atttypmod),
  attnotnull,
  attidentity,
  attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC
-- [2] → 14 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 108 rows
SELECT
  conrelid,
  conname,
  contype,
  convalidated,
  conkey,
  confrelid,
  confkey,
  confdeltype,
  confdelsetcols,
  conindid,
  pg_catalog.pg_get_constraintdef(oid),
  condeferrable,
  condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 29 rows
SELECT
  pg_index.indrelid,
  pg_index.indexrelid,
  idx_cls.relname,
  pg_index.indkey,
  pg_index.indnatts,
  pg_index.indnkeyatts,
  pg_index.indisunique,
  pg_index.indisprimary,
  pg_index.indisvalid,
  pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid),
  pg_am.amname,
  pg_catalog.pg_get_indexdef(pg_index.indexrelid),
  pg_index.indoption,
  pg_index.indnullsnotdistinct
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
SELECT
  view_nsp.nspname,
  view_cls.relname,
  view_cls.relkind,
  pg_depend.refobjid,
  pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4))
-- [7] → 4 rows
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC
-- [8] → 4 rows
SELECT species_type_id, code
FROM species_type
ORDER BY species_type_id ASC
-- [9] → 4 rows
SELECT room_category_type_id, code
FROM room_category_type
ORDER BY room_category_type_id ASC
-- [10] → 4 rows
SELECT loyalty_tier_type_id, code
FROM loyalty_tier_type
ORDER BY loyalty_tier_type_id ASC
-- [11] → 5 rows
SELECT booking_status_type_id, code
FROM booking_status_type
ORDER BY booking_status_type_id ASC
-- [12] → 3 rows
SELECT booking_channel_type_id, code
FROM booking_channel_type
ORDER BY booking_channel_type_id ASC

-- flush 130 · 1 RTT
-- [1] → 1 row
UPDATE _pgdorm.migration
SET
  migration_status_type_id = $1,
  schema_snapshot = $2,
  locked_by = $3,
  lease_expires_at = $4,
  finished_at = $5,
  duration_ms = $6
WHERE migration_id = $7
RETURNING
  migration_id,
  target_schema,
  version,
  parent_version,
  title,
  migration_mode_type_id,
  migration_status_type_id,
  checksum,
  ops_json,
  schema_snapshot,
  locked_by,
  lease_expires_at,
  started_at,
  finished_at,
  duration_ms,
  error_detail

-- flush 131 · 1 RTT
-- [1] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)

-- flush 132 · 1 RTT
-- [1] → 13 rows
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC

-- flush 133 · 1 RTT
-- [1] → 69 rows
SELECT
  attrelid,
  attnum,
  attname,
  pg_catalog.format_type(atttypid, atttypmod),
  attnotnull,
  attidentity,
  attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC
-- [2] → 14 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 108 rows
SELECT
  conrelid,
  conname,
  contype,
  convalidated,
  conkey,
  confrelid,
  confkey,
  confdeltype,
  confdelsetcols,
  conindid,
  pg_catalog.pg_get_constraintdef(oid),
  condeferrable,
  condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 29 rows
SELECT
  pg_index.indrelid,
  pg_index.indexrelid,
  idx_cls.relname,
  pg_index.indkey,
  pg_index.indnatts,
  pg_index.indnkeyatts,
  pg_index.indisunique,
  pg_index.indisprimary,
  pg_index.indisvalid,
  pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid),
  pg_am.amname,
  pg_catalog.pg_get_indexdef(pg_index.indexrelid),
  pg_index.indoption,
  pg_index.indnullsnotdistinct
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
SELECT
  view_nsp.nspname,
  view_cls.relname,
  view_cls.relkind,
  pg_depend.refobjid,
  pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4))
-- [7] → 4 rows
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC
-- [8] → 4 rows
SELECT species_type_id, code
FROM species_type
ORDER BY species_type_id ASC
-- [9] → 4 rows
SELECT room_category_type_id, code
FROM room_category_type
ORDER BY room_category_type_id ASC
-- [10] → 4 rows
SELECT loyalty_tier_type_id, code
FROM loyalty_tier_type
ORDER BY loyalty_tier_type_id ASC
-- [11] → 5 rows
SELECT booking_status_type_id, code
FROM booking_status_type
ORDER BY booking_status_type_id ASC
-- [12] → 3 rows
SELECT booking_channel_type_id, code
FROM booking_channel_type
ORDER BY booking_channel_type_id ASC

-- flush 134 · 1 RTT
-- [1]
BEGIN
-- [2]
CREATE TEMP TABLE _pgdorm_canon_0 (
  dormitory_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  region_id BIGINT,
  code CHARACTER VARYING(8) NOT NULL,
  name TEXT NOT NULL,
  city TEXT NOT NULL,
  country CHARACTER VARYING(2) NOT NULL,
  timezone TEXT NOT NULL,
  check_in TIME WITHOUT TIME ZONE NOT NULL,
  check_out TIME WITHOUT TIME ZONE NOT NULL,
  city_tax NUMERIC(10,2) NOT NULL DEFAULT 2.50,
  opened_on DATE NOT NULL
) ON COMMIT DROP
-- [3]
CREATE TEMP TABLE _pgdorm_canon_1 (
  room_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  number CHARACTER VARYING(8) NOT NULL,
  floor SMALLINT NOT NULL,
  room_category_type_id INTEGER NOT NULL,
  max_weight_kg INTEGER NOT NULL DEFAULT 6000,
  max_guests SMALLINT NOT NULL,
  amenities TEXT[] NOT NULL,
  out_of_service BOOLEAN NOT NULL DEFAULT false,

  CONSTRAINT ck_pudrvrvh CHECK (max_guests BETWEEN 1 AND 8),
  CONSTRAINT ck_zbetsifn CHECK (max_weight_kg >= 500)
) ON COMMIT DROP
-- [4]
CREATE TEMP TABLE _pgdorm_canon_2 (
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
) ON COMMIT DROP
-- [5]
CREATE TEMP TABLE _pgdorm_canon_3 (
  booking_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  primary_guest_id BIGINT NOT NULL,
  booking_status_type_id INTEGER NOT NULL DEFAULT 2,
  booking_channel_type_id INTEGER NOT NULL DEFAULT 1,
  stay DATERANGE NOT NULL,
  reference_code TEXT NOT NULL,
  created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
  updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()
) ON COMMIT DROP
-- [6]
CREATE TEMP TABLE _pgdorm_canon_4 (
  charge_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  booking_id BIGINT NOT NULL,
  charge_kind_type_id INTEGER NOT NULL,
  description TEXT NOT NULL,
  quantity SMALLINT NOT NULL DEFAULT 1,
  unit_price NUMERIC(10,2) NOT NULL,
  amount NUMERIC(10,2) GENERATED ALWAYS AS (quantity * unit_price) STORED NOT NULL
) ON COMMIT DROP
-- [7]
CREATE TEMP TABLE _pgdorm_canon_5 (
  payment_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  payment_method_type_id INTEGER NOT NULL,
  booking_id BIGINT NOT NULL,
  amount NUMERIC(10,2) NOT NULL,
  paid_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
  card_last4 TEXT,
  iban TEXT,
  voucher_code TEXT,

  CONSTRAINT ck_atygaxke CHECK (payment_method_type_id IN (1, 2, 3)),
  CONSTRAINT ck_lzbeeoik CHECK (payment_method_type_id <> 3 OR (voucher_code IS NOT NULL AND card_last4 IS NULL AND iban IS NULL)),
  CONSTRAINT ck_ryntgacf CHECK (payment_method_type_id <> 2 OR (iban IS NOT NULL AND card_last4 IS NULL AND voucher_code IS NULL)),
  CONSTRAINT ck_yyagstqt CHECK (payment_method_type_id <> 1 OR (card_last4 IS NOT NULL AND iban IS NULL AND voucher_code IS NULL))
) ON COMMIT DROP

-- flush 135 · 1 RTT
-- [1] → 59 rows
SELECT pg_class.relname, pg_attribute.attnum, pg_attribute.attname
FROM pg_catalog.pg_attribute
JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1) AND pg_attribute.attnum > $2
-- [2] → 17 rows
SELECT pg_class.relname, pg_attrdef.adnum, pg_catalog.pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1)
-- [3] → 6 rows
SELECT pg_class.relname, pg_constraint.conname, pg_catalog.pg_get_constraintdef(pg_constraint.oid)
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1) AND pg_constraint.contype = $2

-- flush 136 · 1 RTT
-- [1] → 13 rows
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC

-- flush 137 · 1 RTT
-- [1] → 69 rows
SELECT
  attrelid,
  attnum,
  attname,
  pg_catalog.format_type(atttypid, atttypmod),
  attnotnull,
  attidentity,
  attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC
-- [2] → 14 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 108 rows
SELECT
  conrelid,
  conname,
  contype,
  convalidated,
  conkey,
  confrelid,
  confkey,
  confdeltype,
  confdelsetcols,
  conindid,
  pg_catalog.pg_get_constraintdef(oid),
  condeferrable,
  condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 29 rows
SELECT
  pg_index.indrelid,
  pg_index.indexrelid,
  idx_cls.relname,
  pg_index.indkey,
  pg_index.indnatts,
  pg_index.indnkeyatts,
  pg_index.indisunique,
  pg_index.indisprimary,
  pg_index.indisvalid,
  pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid),
  pg_am.amname,
  pg_catalog.pg_get_indexdef(pg_index.indexrelid),
  pg_index.indoption,
  pg_index.indnullsnotdistinct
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
SELECT
  view_nsp.nspname,
  view_cls.relname,
  view_cls.relkind,
  pg_depend.refobjid,
  pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4))
-- [7] → 4 rows
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC
-- [8] → 4 rows
SELECT species_type_id, code
FROM species_type
ORDER BY species_type_id ASC
-- [9] → 4 rows
SELECT room_category_type_id, code
FROM room_category_type
ORDER BY room_category_type_id ASC
-- [10] → 4 rows
SELECT loyalty_tier_type_id, code
FROM loyalty_tier_type
ORDER BY loyalty_tier_type_id ASC
-- [11] → 5 rows
SELECT booking_status_type_id, code
FROM booking_status_type
ORDER BY booking_status_type_id ASC
-- [12] → 3 rows
SELECT booking_channel_type_id, code
FROM booking_channel_type
ORDER BY booking_channel_type_id ASC

-- flush 138 · 1 RTT
-- [1] → 1 row
SELECT pg_class.relname
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relname = $2

-- flush 139 · 1 RTT
-- [1] → 1 row
SELECT
  migration_id,
  target_schema,
  version,
  parent_version,
  title,
  migration_mode_type_id,
  migration_status_type_id,
  checksum,
  ops_json,
  schema_snapshot,
  locked_by,
  lease_expires_at,
  started_at,
  finished_at,
  duration_ms,
  error_detail
FROM _pgdorm.migration
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_id DESC
LIMIT $3

-- flush 140 · 1 RTT
-- [1] → 13 rows
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC

-- flush 141 · 1 RTT
-- [1] → 69 rows
SELECT
  attrelid,
  attnum,
  attname,
  pg_catalog.format_type(atttypid, atttypmod),
  attnotnull,
  attidentity,
  attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC
-- [2] → 14 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 108 rows
SELECT
  conrelid,
  conname,
  contype,
  convalidated,
  conkey,
  confrelid,
  confkey,
  confdeltype,
  confdelsetcols,
  conindid,
  pg_catalog.pg_get_constraintdef(oid),
  condeferrable,
  condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 29 rows
SELECT
  pg_index.indrelid,
  pg_index.indexrelid,
  idx_cls.relname,
  pg_index.indkey,
  pg_index.indnatts,
  pg_index.indnkeyatts,
  pg_index.indisunique,
  pg_index.indisprimary,
  pg_index.indisvalid,
  pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid),
  pg_am.amname,
  pg_catalog.pg_get_indexdef(pg_index.indexrelid),
  pg_index.indoption,
  pg_index.indnullsnotdistinct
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
SELECT
  view_nsp.nspname,
  view_cls.relname,
  view_cls.relkind,
  pg_depend.refobjid,
  pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4))
-- [7] → 4 rows
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC
-- [8] → 4 rows
SELECT species_type_id, code
FROM species_type
ORDER BY species_type_id ASC
-- [9] → 4 rows
SELECT room_category_type_id, code
FROM room_category_type
ORDER BY room_category_type_id ASC
-- [10] → 4 rows
SELECT loyalty_tier_type_id, code
FROM loyalty_tier_type
ORDER BY loyalty_tier_type_id ASC
-- [11] → 5 rows
SELECT booking_status_type_id, code
FROM booking_status_type
ORDER BY booking_status_type_id ASC
-- [12] → 3 rows
SELECT booking_channel_type_id, code
FROM booking_channel_type
ORDER BY booking_channel_type_id ASC

-- flush 142 · 1 RTT
-- [1]
BEGIN
-- [2]
CREATE TEMP TABLE _pgdorm_canon_0 (
  dormitory_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  region_id BIGINT,
  code CHARACTER VARYING(8) NOT NULL,
  name TEXT NOT NULL,
  city TEXT NOT NULL,
  country CHARACTER VARYING(2) NOT NULL,
  timezone TEXT NOT NULL,
  check_in TIME WITHOUT TIME ZONE NOT NULL,
  check_out TIME WITHOUT TIME ZONE NOT NULL,
  city_tax NUMERIC(10,2) NOT NULL DEFAULT 2.50,
  opened_on DATE NOT NULL
) ON COMMIT DROP
-- [3]
CREATE TEMP TABLE _pgdorm_canon_1 (
  room_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  number CHARACTER VARYING(8) NOT NULL,
  floor SMALLINT NOT NULL,
  room_category_type_id INTEGER NOT NULL,
  max_weight_kg INTEGER NOT NULL DEFAULT 6000,
  max_guests SMALLINT NOT NULL,
  amenities TEXT[] NOT NULL,
  out_of_service BOOLEAN NOT NULL DEFAULT false,

  CONSTRAINT ck_pudrvrvh CHECK (max_guests BETWEEN 1 AND 8),
  CONSTRAINT ck_zbetsifn CHECK (max_weight_kg >= 500)
) ON COMMIT DROP
-- [4]
CREATE TEMP TABLE _pgdorm_canon_2 (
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
) ON COMMIT DROP
-- [5]
CREATE TEMP TABLE _pgdorm_canon_3 (
  booking_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  primary_guest_id BIGINT NOT NULL,
  booking_status_type_id INTEGER NOT NULL DEFAULT 2,
  booking_channel_type_id INTEGER NOT NULL DEFAULT 1,
  stay DATERANGE NOT NULL,
  reference_code TEXT NOT NULL,
  created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
  updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()
) ON COMMIT DROP
-- [6]
CREATE TEMP TABLE _pgdorm_canon_4 (
  charge_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  booking_id BIGINT NOT NULL,
  charge_kind_type_id INTEGER NOT NULL,
  description TEXT NOT NULL,
  quantity SMALLINT NOT NULL DEFAULT 1,
  unit_price NUMERIC(10,2) NOT NULL,
  amount NUMERIC(10,2) GENERATED ALWAYS AS (quantity * unit_price) STORED NOT NULL
) ON COMMIT DROP
-- [7]
CREATE TEMP TABLE _pgdorm_canon_5 (
  payment_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  payment_method_type_id INTEGER NOT NULL,
  booking_id BIGINT NOT NULL,
  amount NUMERIC(10,2) NOT NULL,
  paid_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
  card_last4 TEXT,
  iban TEXT,
  voucher_code TEXT,

  CONSTRAINT ck_atygaxke CHECK (payment_method_type_id IN (1, 2, 3)),
  CONSTRAINT ck_lzbeeoik CHECK (payment_method_type_id <> 3 OR (voucher_code IS NOT NULL AND card_last4 IS NULL AND iban IS NULL)),
  CONSTRAINT ck_ryntgacf CHECK (payment_method_type_id <> 2 OR (iban IS NOT NULL AND card_last4 IS NULL AND voucher_code IS NULL)),
  CONSTRAINT ck_yyagstqt CHECK (payment_method_type_id <> 1 OR (card_last4 IS NOT NULL AND iban IS NULL AND voucher_code IS NULL))
) ON COMMIT DROP

-- flush 143 · 1 RTT
-- [1] → 59 rows
SELECT pg_class.relname, pg_attribute.attnum, pg_attribute.attname
FROM pg_catalog.pg_attribute
JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1) AND pg_attribute.attnum > $2
-- [2] → 17 rows
SELECT pg_class.relname, pg_attrdef.adnum, pg_catalog.pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1)
-- [3] → 6 rows
SELECT pg_class.relname, pg_constraint.conname, pg_catalog.pg_get_constraintdef(pg_constraint.oid)
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1) AND pg_constraint.contype = $2

-- flush 144 · 1 RTT
-- [1] → 1 row
SELECT pg_class.relname
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relname = $2

-- flush 145 · 1 RTT
-- [1] → 1 row
SELECT
  migration_id,
  target_schema,
  version,
  parent_version,
  title,
  migration_mode_type_id,
  migration_status_type_id,
  checksum,
  ops_json,
  schema_snapshot,
  locked_by,
  lease_expires_at,
  started_at,
  finished_at,
  duration_ms,
  error_detail
FROM _pgdorm.migration
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_id DESC
LIMIT $3

-- flush 146 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))

-- flush 147 · 1 RTT
-- [1] → 1 row
SELECT oid, nspname
FROM pg_catalog.pg_namespace
WHERE nspname = $1

-- flush 148 · 1 RTT
-- [1] → 8 rows
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC

-- flush 149 · 1 RTT
-- [1] → 46 rows
SELECT
  attrelid,
  attnum,
  attname,
  pg_catalog.format_type(atttypid, atttypmod),
  attnotnull,
  attidentity,
  attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC
-- [2] → 3 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 54 rows
SELECT
  conrelid,
  conname,
  contype,
  convalidated,
  conkey,
  confrelid,
  confkey,
  confdeltype,
  confdelsetcols,
  conindid,
  pg_catalog.pg_get_constraintdef(oid),
  condeferrable,
  condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 17 rows
SELECT
  pg_index.indrelid,
  pg_index.indexrelid,
  idx_cls.relname,
  pg_index.indkey,
  pg_index.indnatts,
  pg_index.indnkeyatts,
  pg_index.indisunique,
  pg_index.indisprimary,
  pg_index.indisvalid,
  pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid),
  pg_am.amname,
  pg_catalog.pg_get_indexdef(pg_index.indexrelid),
  pg_index.indoption,
  pg_index.indnullsnotdistinct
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
SELECT
  view_nsp.nspname,
  view_cls.relname,
  view_cls.relkind,
  pg_depend.refobjid,
  pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4))
-- [7] → 4 rows
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC
-- [8] → 3 rows
SELECT migration_mode_type_id, code
FROM _pgdorm.migration_mode_type
ORDER BY migration_mode_type_id ASC
-- [9] → 4 rows
SELECT migration_status_type_id, code
FROM _pgdorm.migration_status_type
ORDER BY migration_status_type_id ASC
-- [10] → 7 rows
SELECT migration_event_type_id, code
FROM _pgdorm.migration_event_type
ORDER BY migration_event_type_id ASC
-- [11] → 4 rows
SELECT hazard_level_type_id, code
FROM _pgdorm.hazard_level_type
ORDER BY hazard_level_type_id ASC
-- [12] → 5 rows
SELECT lock_mode_type_id, code
FROM _pgdorm.lock_mode_type
ORDER BY lock_mode_type_id ASC

-- flush 150 · 1 RTT
-- [1]
COMMIT

-- flush 151 · 1 RTT
-- [1]
UPDATE _pgdorm.migration
SET
  migration_status_type_id = $1,
  finished_at = $2,
  error_detail = $3
WHERE target_schema = $4 AND migration_status_type_id = $5 AND lease_expires_at < $6

-- flush 152 · 1 RTT
-- [1] → 1 row
INSERT INTO _pgdorm.migration (
  target_schema,
  version,
  parent_version,
  title,
  migration_mode_type_id,
  migration_status_type_id,
  checksum,
  ops_json,
  schema_snapshot,
  locked_by,
  lease_expires_at,
  finished_at,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING
  migration_id,
  target_schema,
  version,
  parent_version,
  title,
  migration_mode_type_id,
  migration_status_type_id,
  checksum,
  ops_json,
  schema_snapshot,
  locked_by,
  lease_expires_at,
  started_at,
  finished_at,
  duration_ms,
  error_detail

-- flush 153 · 1 RTT
-- [1] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)

-- flush 154 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, true)
-- [3] → 1 row
SELECT set_config($1, $2, true)
-- [4] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))
-- [5]
CREATE TABLE IF NOT EXISTS charge_kind_type (
  charge_kind_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_wumoiojt PRIMARY KEY (charge_kind_type_id),
  CONSTRAINT uq_goztnivt UNIQUE (code)
)
-- [6] → 4 affected
INSERT INTO charge_kind_type (charge_kind_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (charge_kind_type_id) DO NOTHING
-- [7]
CREATE TABLE IF NOT EXISTS payment_method_type (
  payment_method_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_glwwving PRIMARY KEY (payment_method_type_id),
  CONSTRAINT uq_wvevhspk UNIQUE (code)
)
-- [8] → 3 affected
INSERT INTO payment_method_type (payment_method_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6)
ON CONFLICT (payment_method_type_id) DO NOTHING
-- [9]
CREATE TABLE IF NOT EXISTS charge (
  charge_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  booking_id BIGINT NOT NULL,
  charge_kind_type_id INTEGER NOT NULL,
  description TEXT NOT NULL,
  quantity SMALLINT NOT NULL DEFAULT 1,
  unit_price NUMERIC(10,2) NOT NULL,
  amount NUMERIC(10,2) GENERATED ALWAYS AS (quantity * unit_price) STORED NOT NULL,

  CONSTRAINT pk_supbyifk PRIMARY KEY (charge_id),
  CONSTRAINT fk_jfqpchoa FOREIGN KEY (charge_kind_type_id)
    REFERENCES charge_kind_type (charge_kind_type_id) ON DELETE RESTRICT,
  CONSTRAINT fk_jlslsoah FOREIGN KEY (booking_id)
    REFERENCES booking (booking_id) ON DELETE CASCADE
)
-- [10]
CREATE INDEX IF NOT EXISTS ix_mbrvrehx
  ON charge (charge_kind_type_id)
-- [11]
CREATE INDEX IF NOT EXISTS ix_ncwhvopn
  ON charge (booking_id)
-- [12]
CREATE TABLE IF NOT EXISTS payment (
  payment_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  payment_method_type_id INTEGER NOT NULL,
  booking_id BIGINT NOT NULL,
  amount NUMERIC(10,2) NOT NULL,
  paid_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
  card_last4 TEXT,
  iban TEXT,
  voucher_code TEXT,

  CONSTRAINT pk_xhzdjgew PRIMARY KEY (payment_id),
  CONSTRAINT fk_ecitomuj FOREIGN KEY (payment_method_type_id)
    REFERENCES payment_method_type (payment_method_type_id) ON DELETE RESTRICT,
  CONSTRAINT fk_glkhjuul FOREIGN KEY (booking_id)
    REFERENCES booking (booking_id) ON DELETE CASCADE,
  CONSTRAINT ck_atygaxke CHECK (payment_method_type_id IN (1, 2, 3)),
  CONSTRAINT ck_lzbeeoik CHECK (payment_method_type_id <> 3 OR (voucher_code IS NOT NULL AND card_last4 IS NULL AND iban IS NULL)),
  CONSTRAINT ck_ryntgacf CHECK (payment_method_type_id <> 2 OR (iban IS NOT NULL AND card_last4 IS NULL AND voucher_code IS NULL)),
  CONSTRAINT ck_yyagstqt CHECK (payment_method_type_id <> 1 OR (card_last4 IS NOT NULL AND iban IS NULL AND voucher_code IS NULL))
)
-- [13]
CREATE INDEX IF NOT EXISTS ix_jxncxkqt
  ON payment (booking_id)
-- [14]
CREATE INDEX IF NOT EXISTS ix_wiytzcyc
  ON payment (payment_method_type_id)
-- [15]
COMMIT

-- flush 155 · 1 RTT
-- [1] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [2] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [3] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [4] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [5] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [6] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [7] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [8] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [9] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [10] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [11] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [12] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [13] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [14] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [15] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [16] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [17] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [18] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [19] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [20] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)

-- flush 156 · 1 RTT
-- [1] → 17 rows
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC

-- flush 157 · 1 RTT
-- [1] → 88 rows
SELECT
  attrelid,
  attnum,
  attname,
  pg_catalog.format_type(atttypid, atttypmod),
  attnotnull,
  attidentity,
  attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC
-- [2] → 17 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 138 rows
SELECT
  conrelid,
  conname,
  contype,
  convalidated,
  conkey,
  confrelid,
  confkey,
  confdeltype,
  confdelsetcols,
  conindid,
  pg_catalog.pg_get_constraintdef(oid),
  condeferrable,
  condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 35 rows
SELECT
  pg_index.indrelid,
  pg_index.indexrelid,
  idx_cls.relname,
  pg_index.indkey,
  pg_index.indnatts,
  pg_index.indnkeyatts,
  pg_index.indisunique,
  pg_index.indisprimary,
  pg_index.indisvalid,
  pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid),
  pg_am.amname,
  pg_catalog.pg_get_indexdef(pg_index.indexrelid),
  pg_index.indoption,
  pg_index.indnullsnotdistinct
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
SELECT
  view_nsp.nspname,
  view_cls.relname,
  view_cls.relkind,
  pg_depend.refobjid,
  pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4))
-- [7] → 4 rows
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC
-- [8] → 4 rows
SELECT species_type_id, code
FROM species_type
ORDER BY species_type_id ASC
-- [9] → 4 rows
SELECT room_category_type_id, code
FROM room_category_type
ORDER BY room_category_type_id ASC
-- [10] → 4 rows
SELECT loyalty_tier_type_id, code
FROM loyalty_tier_type
ORDER BY loyalty_tier_type_id ASC
-- [11] → 5 rows
SELECT booking_status_type_id, code
FROM booking_status_type
ORDER BY booking_status_type_id ASC
-- [12] → 3 rows
SELECT booking_channel_type_id, code
FROM booking_channel_type
ORDER BY booking_channel_type_id ASC
-- [13] → 4 rows
SELECT charge_kind_type_id, code
FROM charge_kind_type
ORDER BY charge_kind_type_id ASC
-- [14] → 3 rows
SELECT payment_method_type_id, code
FROM payment_method_type
ORDER BY payment_method_type_id ASC

-- flush 158 · 1 RTT
-- [1] → 1 row
UPDATE _pgdorm.migration
SET
  migration_status_type_id = $1,
  schema_snapshot = $2,
  locked_by = $3,
  lease_expires_at = $4,
  finished_at = $5,
  duration_ms = $6
WHERE migration_id = $7
RETURNING
  migration_id,
  target_schema,
  version,
  parent_version,
  title,
  migration_mode_type_id,
  migration_status_type_id,
  checksum,
  ops_json,
  schema_snapshot,
  locked_by,
  lease_expires_at,
  started_at,
  finished_at,
  duration_ms,
  error_detail

-- flush 159 · 1 RTT
-- [1] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)

-- flush 160 · 1 RTT
-- [1] → 17 rows
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC

-- flush 161 · 1 RTT
-- [1] → 88 rows
SELECT
  attrelid,
  attnum,
  attname,
  pg_catalog.format_type(atttypid, atttypmod),
  attnotnull,
  attidentity,
  attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC
-- [2] → 17 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 138 rows
SELECT
  conrelid,
  conname,
  contype,
  convalidated,
  conkey,
  confrelid,
  confkey,
  confdeltype,
  confdelsetcols,
  conindid,
  pg_catalog.pg_get_constraintdef(oid),
  condeferrable,
  condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 35 rows
SELECT
  pg_index.indrelid,
  pg_index.indexrelid,
  idx_cls.relname,
  pg_index.indkey,
  pg_index.indnatts,
  pg_index.indnkeyatts,
  pg_index.indisunique,
  pg_index.indisprimary,
  pg_index.indisvalid,
  pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid),
  pg_am.amname,
  pg_catalog.pg_get_indexdef(pg_index.indexrelid),
  pg_index.indoption,
  pg_index.indnullsnotdistinct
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
SELECT
  view_nsp.nspname,
  view_cls.relname,
  view_cls.relkind,
  pg_depend.refobjid,
  pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4))
-- [7] → 4 rows
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC
-- [8] → 4 rows
SELECT species_type_id, code
FROM species_type
ORDER BY species_type_id ASC
-- [9] → 4 rows
SELECT room_category_type_id, code
FROM room_category_type
ORDER BY room_category_type_id ASC
-- [10] → 4 rows
SELECT loyalty_tier_type_id, code
FROM loyalty_tier_type
ORDER BY loyalty_tier_type_id ASC
-- [11] → 5 rows
SELECT booking_status_type_id, code
FROM booking_status_type
ORDER BY booking_status_type_id ASC
-- [12] → 3 rows
SELECT booking_channel_type_id, code
FROM booking_channel_type
ORDER BY booking_channel_type_id ASC
-- [13] → 4 rows
SELECT charge_kind_type_id, code
FROM charge_kind_type
ORDER BY charge_kind_type_id ASC
-- [14] → 3 rows
SELECT payment_method_type_id, code
FROM payment_method_type
ORDER BY payment_method_type_id ASC

-- flush 162 · 1 RTT
-- [1]
BEGIN
-- [2]
CREATE TEMP TABLE _pgdorm_canon_0 (
  dormitory_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  region_id BIGINT,
  code CHARACTER VARYING(8) NOT NULL,
  name TEXT NOT NULL,
  city TEXT NOT NULL,
  country CHARACTER VARYING(2) NOT NULL,
  timezone TEXT NOT NULL,
  check_in TIME WITHOUT TIME ZONE NOT NULL,
  check_out TIME WITHOUT TIME ZONE NOT NULL,
  city_tax NUMERIC(10,2) NOT NULL DEFAULT 2.50,
  opened_on DATE NOT NULL
) ON COMMIT DROP
-- [3]
CREATE TEMP TABLE _pgdorm_canon_1 (
  room_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  number CHARACTER VARYING(8) NOT NULL,
  floor SMALLINT NOT NULL,
  room_category_type_id INTEGER NOT NULL,
  max_weight_kg INTEGER NOT NULL DEFAULT 6000,
  max_guests SMALLINT NOT NULL,
  amenities TEXT[] NOT NULL,
  out_of_service BOOLEAN NOT NULL DEFAULT false,

  CONSTRAINT ck_pudrvrvh CHECK (max_guests BETWEEN 1 AND 8),
  CONSTRAINT ck_zbetsifn CHECK (max_weight_kg >= 500)
) ON COMMIT DROP
-- [4]
CREATE TEMP TABLE _pgdorm_canon_2 (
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
) ON COMMIT DROP
-- [5]
CREATE TEMP TABLE _pgdorm_canon_3 (
  booking_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  primary_guest_id BIGINT NOT NULL,
  booking_status_type_id INTEGER NOT NULL DEFAULT 2,
  booking_channel_type_id INTEGER NOT NULL DEFAULT 1,
  stay DATERANGE NOT NULL,
  reference_code TEXT NOT NULL,
  created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
  updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()
) ON COMMIT DROP
-- [6]
CREATE TEMP TABLE _pgdorm_canon_4 (
  charge_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  booking_id BIGINT NOT NULL,
  charge_kind_type_id INTEGER NOT NULL,
  description TEXT NOT NULL,
  quantity SMALLINT NOT NULL DEFAULT 1,
  unit_price NUMERIC(10,2) NOT NULL,
  amount NUMERIC(10,2) GENERATED ALWAYS AS (quantity * unit_price) STORED NOT NULL
) ON COMMIT DROP
-- [7]
CREATE TEMP TABLE _pgdorm_canon_5 (
  payment_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  payment_method_type_id INTEGER NOT NULL,
  booking_id BIGINT NOT NULL,
  amount NUMERIC(10,2) NOT NULL,
  paid_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
  card_last4 TEXT,
  iban TEXT,
  voucher_code TEXT,

  CONSTRAINT ck_atygaxke CHECK (payment_method_type_id IN (1, 2, 3)),
  CONSTRAINT ck_lzbeeoik CHECK (payment_method_type_id <> 3 OR (voucher_code IS NOT NULL AND card_last4 IS NULL AND iban IS NULL)),
  CONSTRAINT ck_ryntgacf CHECK (payment_method_type_id <> 2 OR (iban IS NOT NULL AND card_last4 IS NULL AND voucher_code IS NULL)),
  CONSTRAINT ck_yyagstqt CHECK (payment_method_type_id <> 1 OR (card_last4 IS NOT NULL AND iban IS NULL AND voucher_code IS NULL))
) ON COMMIT DROP
-- [8]
CREATE TEMP TABLE _pgdorm_canon_6 (
  task_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  task_kind_type_id INTEGER NOT NULL,
  room_id BIGINT NOT NULL,
  summary TEXT NOT NULL,
  claimed_by TEXT,
  done BOOLEAN NOT NULL DEFAULT false,

  CONSTRAINT ck_uriyjvsi CHECK (task_kind_type_id IN (1, 2))
) ON COMMIT DROP
-- [9]
CREATE TEMP TABLE _pgdorm_canon_7 (
  task_id BIGINT NOT NULL,
  task_kind_type_id INTEGER NOT NULL DEFAULT 1,
  extra_towels SMALLINT NOT NULL DEFAULT 2,
  peanut_refill_kg SMALLINT NOT NULL DEFAULT 5,

  CONSTRAINT ck_diblexrr CHECK (task_kind_type_id = 1)
) ON COMMIT DROP
-- [10]
CREATE TEMP TABLE _pgdorm_canon_8 (
  task_id BIGINT NOT NULL,
  task_kind_type_id INTEGER NOT NULL DEFAULT 2,
  requires_welder BOOLEAN NOT NULL DEFAULT false,
  parts_cost NUMERIC(10,2) NOT NULL DEFAULT 0.00,

  CONSTRAINT ck_zfbkqsie CHECK (task_kind_type_id = 2)
) ON COMMIT DROP
-- [11]
CREATE TEMP TABLE _pgdorm_canon_9 (
  guest_review_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  guest_id BIGINT NOT NULL,
  title TEXT NOT NULL,
  body TEXT NOT NULL,
  score NUMERIC NOT NULL,
  featured BOOLEAN NOT NULL DEFAULT false,
  meta JSONB NOT NULL,
  created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()
) ON COMMIT DROP
-- [12]
CREATE TEMP TABLE _pgdorm_canon_10 (
  guest_review_archive_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  guest_id BIGINT NOT NULL,
  title TEXT NOT NULL,
  score NUMERIC NOT NULL,
  archived_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()
) ON COMMIT DROP

-- flush 163 · 1 RTT
-- [1] → 86 rows
SELECT pg_class.relname, pg_attribute.attnum, pg_attribute.attname
FROM pg_catalog.pg_attribute
JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1) AND pg_attribute.attnum > $2
-- [2] → 27 rows
SELECT pg_class.relname, pg_attrdef.adnum, pg_catalog.pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1)
-- [3] → 9 rows
SELECT pg_class.relname, pg_constraint.conname, pg_catalog.pg_get_constraintdef(pg_constraint.oid)
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1) AND pg_constraint.contype = $2

-- flush 164 · 1 RTT
-- [1] → 17 rows
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC

-- flush 165 · 1 RTT
-- [1] → 88 rows
SELECT
  attrelid,
  attnum,
  attname,
  pg_catalog.format_type(atttypid, atttypmod),
  attnotnull,
  attidentity,
  attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC
-- [2] → 17 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 138 rows
SELECT
  conrelid,
  conname,
  contype,
  convalidated,
  conkey,
  confrelid,
  confkey,
  confdeltype,
  confdelsetcols,
  conindid,
  pg_catalog.pg_get_constraintdef(oid),
  condeferrable,
  condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 35 rows
SELECT
  pg_index.indrelid,
  pg_index.indexrelid,
  idx_cls.relname,
  pg_index.indkey,
  pg_index.indnatts,
  pg_index.indnkeyatts,
  pg_index.indisunique,
  pg_index.indisprimary,
  pg_index.indisvalid,
  pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid),
  pg_am.amname,
  pg_catalog.pg_get_indexdef(pg_index.indexrelid),
  pg_index.indoption,
  pg_index.indnullsnotdistinct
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
SELECT
  view_nsp.nspname,
  view_cls.relname,
  view_cls.relkind,
  pg_depend.refobjid,
  pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4))
-- [7] → 4 rows
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC
-- [8] → 4 rows
SELECT species_type_id, code
FROM species_type
ORDER BY species_type_id ASC
-- [9] → 4 rows
SELECT room_category_type_id, code
FROM room_category_type
ORDER BY room_category_type_id ASC
-- [10] → 4 rows
SELECT loyalty_tier_type_id, code
FROM loyalty_tier_type
ORDER BY loyalty_tier_type_id ASC
-- [11] → 5 rows
SELECT booking_status_type_id, code
FROM booking_status_type
ORDER BY booking_status_type_id ASC
-- [12] → 3 rows
SELECT booking_channel_type_id, code
FROM booking_channel_type
ORDER BY booking_channel_type_id ASC
-- [13] → 4 rows
SELECT charge_kind_type_id, code
FROM charge_kind_type
ORDER BY charge_kind_type_id ASC
-- [14] → 3 rows
SELECT payment_method_type_id, code
FROM payment_method_type
ORDER BY payment_method_type_id ASC

-- flush 166 · 1 RTT
-- [1] → 1 row
SELECT pg_class.relname
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relname = $2

-- flush 167 · 1 RTT
-- [1] → 1 row
SELECT
  migration_id,
  target_schema,
  version,
  parent_version,
  title,
  migration_mode_type_id,
  migration_status_type_id,
  checksum,
  ops_json,
  schema_snapshot,
  locked_by,
  lease_expires_at,
  started_at,
  finished_at,
  duration_ms,
  error_detail
FROM _pgdorm.migration
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_id DESC
LIMIT $3

-- flush 168 · 1 RTT
-- [1] → 17 rows
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC

-- flush 169 · 1 RTT
-- [1] → 88 rows
SELECT
  attrelid,
  attnum,
  attname,
  pg_catalog.format_type(atttypid, atttypmod),
  attnotnull,
  attidentity,
  attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC
-- [2] → 17 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 138 rows
SELECT
  conrelid,
  conname,
  contype,
  convalidated,
  conkey,
  confrelid,
  confkey,
  confdeltype,
  confdelsetcols,
  conindid,
  pg_catalog.pg_get_constraintdef(oid),
  condeferrable,
  condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 35 rows
SELECT
  pg_index.indrelid,
  pg_index.indexrelid,
  idx_cls.relname,
  pg_index.indkey,
  pg_index.indnatts,
  pg_index.indnkeyatts,
  pg_index.indisunique,
  pg_index.indisprimary,
  pg_index.indisvalid,
  pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid),
  pg_am.amname,
  pg_catalog.pg_get_indexdef(pg_index.indexrelid),
  pg_index.indoption,
  pg_index.indnullsnotdistinct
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
SELECT
  view_nsp.nspname,
  view_cls.relname,
  view_cls.relkind,
  pg_depend.refobjid,
  pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4))
-- [7] → 4 rows
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC
-- [8] → 4 rows
SELECT species_type_id, code
FROM species_type
ORDER BY species_type_id ASC
-- [9] → 4 rows
SELECT room_category_type_id, code
FROM room_category_type
ORDER BY room_category_type_id ASC
-- [10] → 4 rows
SELECT loyalty_tier_type_id, code
FROM loyalty_tier_type
ORDER BY loyalty_tier_type_id ASC
-- [11] → 5 rows
SELECT booking_status_type_id, code
FROM booking_status_type
ORDER BY booking_status_type_id ASC
-- [12] → 3 rows
SELECT booking_channel_type_id, code
FROM booking_channel_type
ORDER BY booking_channel_type_id ASC
-- [13] → 4 rows
SELECT charge_kind_type_id, code
FROM charge_kind_type
ORDER BY charge_kind_type_id ASC
-- [14] → 3 rows
SELECT payment_method_type_id, code
FROM payment_method_type
ORDER BY payment_method_type_id ASC

-- flush 170 · 1 RTT
-- [1]
BEGIN
-- [2]
CREATE TEMP TABLE _pgdorm_canon_0 (
  dormitory_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  region_id BIGINT,
  code CHARACTER VARYING(8) NOT NULL,
  name TEXT NOT NULL,
  city TEXT NOT NULL,
  country CHARACTER VARYING(2) NOT NULL,
  timezone TEXT NOT NULL,
  check_in TIME WITHOUT TIME ZONE NOT NULL,
  check_out TIME WITHOUT TIME ZONE NOT NULL,
  city_tax NUMERIC(10,2) NOT NULL DEFAULT 2.50,
  opened_on DATE NOT NULL
) ON COMMIT DROP
-- [3]
CREATE TEMP TABLE _pgdorm_canon_1 (
  room_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  number CHARACTER VARYING(8) NOT NULL,
  floor SMALLINT NOT NULL,
  room_category_type_id INTEGER NOT NULL,
  max_weight_kg INTEGER NOT NULL DEFAULT 6000,
  max_guests SMALLINT NOT NULL,
  amenities TEXT[] NOT NULL,
  out_of_service BOOLEAN NOT NULL DEFAULT false,

  CONSTRAINT ck_pudrvrvh CHECK (max_guests BETWEEN 1 AND 8),
  CONSTRAINT ck_zbetsifn CHECK (max_weight_kg >= 500)
) ON COMMIT DROP
-- [4]
CREATE TEMP TABLE _pgdorm_canon_2 (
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
) ON COMMIT DROP
-- [5]
CREATE TEMP TABLE _pgdorm_canon_3 (
  booking_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  primary_guest_id BIGINT NOT NULL,
  booking_status_type_id INTEGER NOT NULL DEFAULT 2,
  booking_channel_type_id INTEGER NOT NULL DEFAULT 1,
  stay DATERANGE NOT NULL,
  reference_code TEXT NOT NULL,
  created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
  updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()
) ON COMMIT DROP
-- [6]
CREATE TEMP TABLE _pgdorm_canon_4 (
  charge_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  booking_id BIGINT NOT NULL,
  charge_kind_type_id INTEGER NOT NULL,
  description TEXT NOT NULL,
  quantity SMALLINT NOT NULL DEFAULT 1,
  unit_price NUMERIC(10,2) NOT NULL,
  amount NUMERIC(10,2) GENERATED ALWAYS AS (quantity * unit_price) STORED NOT NULL
) ON COMMIT DROP
-- [7]
CREATE TEMP TABLE _pgdorm_canon_5 (
  payment_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  payment_method_type_id INTEGER NOT NULL,
  booking_id BIGINT NOT NULL,
  amount NUMERIC(10,2) NOT NULL,
  paid_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
  card_last4 TEXT,
  iban TEXT,
  voucher_code TEXT,

  CONSTRAINT ck_atygaxke CHECK (payment_method_type_id IN (1, 2, 3)),
  CONSTRAINT ck_lzbeeoik CHECK (payment_method_type_id <> 3 OR (voucher_code IS NOT NULL AND card_last4 IS NULL AND iban IS NULL)),
  CONSTRAINT ck_ryntgacf CHECK (payment_method_type_id <> 2 OR (iban IS NOT NULL AND card_last4 IS NULL AND voucher_code IS NULL)),
  CONSTRAINT ck_yyagstqt CHECK (payment_method_type_id <> 1 OR (card_last4 IS NOT NULL AND iban IS NULL AND voucher_code IS NULL))
) ON COMMIT DROP
-- [8]
CREATE TEMP TABLE _pgdorm_canon_6 (
  task_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  task_kind_type_id INTEGER NOT NULL,
  room_id BIGINT NOT NULL,
  summary TEXT NOT NULL,
  claimed_by TEXT,
  done BOOLEAN NOT NULL DEFAULT false,

  CONSTRAINT ck_uriyjvsi CHECK (task_kind_type_id IN (1, 2))
) ON COMMIT DROP
-- [9]
CREATE TEMP TABLE _pgdorm_canon_7 (
  task_id BIGINT NOT NULL,
  task_kind_type_id INTEGER NOT NULL DEFAULT 1,
  extra_towels SMALLINT NOT NULL DEFAULT 2,
  peanut_refill_kg SMALLINT NOT NULL DEFAULT 5,

  CONSTRAINT ck_diblexrr CHECK (task_kind_type_id = 1)
) ON COMMIT DROP
-- [10]
CREATE TEMP TABLE _pgdorm_canon_8 (
  task_id BIGINT NOT NULL,
  task_kind_type_id INTEGER NOT NULL DEFAULT 2,
  requires_welder BOOLEAN NOT NULL DEFAULT false,
  parts_cost NUMERIC(10,2) NOT NULL DEFAULT 0.00,

  CONSTRAINT ck_zfbkqsie CHECK (task_kind_type_id = 2)
) ON COMMIT DROP
-- [11]
CREATE TEMP TABLE _pgdorm_canon_9 (
  guest_review_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  guest_id BIGINT NOT NULL,
  title TEXT NOT NULL,
  body TEXT NOT NULL,
  score NUMERIC NOT NULL,
  featured BOOLEAN NOT NULL DEFAULT false,
  meta JSONB NOT NULL,
  created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()
) ON COMMIT DROP
-- [12]
CREATE TEMP TABLE _pgdorm_canon_10 (
  guest_review_archive_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  guest_id BIGINT NOT NULL,
  title TEXT NOT NULL,
  score NUMERIC NOT NULL,
  archived_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()
) ON COMMIT DROP

-- flush 171 · 1 RTT
-- [1] → 86 rows
SELECT pg_class.relname, pg_attribute.attnum, pg_attribute.attname
FROM pg_catalog.pg_attribute
JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1) AND pg_attribute.attnum > $2
-- [2] → 27 rows
SELECT pg_class.relname, pg_attrdef.adnum, pg_catalog.pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1)
-- [3] → 9 rows
SELECT pg_class.relname, pg_constraint.conname, pg_catalog.pg_get_constraintdef(pg_constraint.oid)
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1) AND pg_constraint.contype = $2

-- flush 172 · 1 RTT
-- [1] → 1 row
SELECT pg_class.relname
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relname = $2

-- flush 173 · 1 RTT
-- [1] → 1 row
SELECT
  migration_id,
  target_schema,
  version,
  parent_version,
  title,
  migration_mode_type_id,
  migration_status_type_id,
  checksum,
  ops_json,
  schema_snapshot,
  locked_by,
  lease_expires_at,
  started_at,
  finished_at,
  duration_ms,
  error_detail
FROM _pgdorm.migration
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_id DESC
LIMIT $3

-- flush 174 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))

-- flush 175 · 1 RTT
-- [1] → 1 row
SELECT oid, nspname
FROM pg_catalog.pg_namespace
WHERE nspname = $1

-- flush 176 · 1 RTT
-- [1] → 8 rows
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC

-- flush 177 · 1 RTT
-- [1] → 46 rows
SELECT
  attrelid,
  attnum,
  attname,
  pg_catalog.format_type(atttypid, atttypmod),
  attnotnull,
  attidentity,
  attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC
-- [2] → 3 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 54 rows
SELECT
  conrelid,
  conname,
  contype,
  convalidated,
  conkey,
  confrelid,
  confkey,
  confdeltype,
  confdelsetcols,
  conindid,
  pg_catalog.pg_get_constraintdef(oid),
  condeferrable,
  condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 17 rows
SELECT
  pg_index.indrelid,
  pg_index.indexrelid,
  idx_cls.relname,
  pg_index.indkey,
  pg_index.indnatts,
  pg_index.indnkeyatts,
  pg_index.indisunique,
  pg_index.indisprimary,
  pg_index.indisvalid,
  pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid),
  pg_am.amname,
  pg_catalog.pg_get_indexdef(pg_index.indexrelid),
  pg_index.indoption,
  pg_index.indnullsnotdistinct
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
SELECT
  view_nsp.nspname,
  view_cls.relname,
  view_cls.relkind,
  pg_depend.refobjid,
  pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4))
-- [7] → 4 rows
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC
-- [8] → 3 rows
SELECT migration_mode_type_id, code
FROM _pgdorm.migration_mode_type
ORDER BY migration_mode_type_id ASC
-- [9] → 4 rows
SELECT migration_status_type_id, code
FROM _pgdorm.migration_status_type
ORDER BY migration_status_type_id ASC
-- [10] → 7 rows
SELECT migration_event_type_id, code
FROM _pgdorm.migration_event_type
ORDER BY migration_event_type_id ASC
-- [11] → 4 rows
SELECT hazard_level_type_id, code
FROM _pgdorm.hazard_level_type
ORDER BY hazard_level_type_id ASC
-- [12] → 5 rows
SELECT lock_mode_type_id, code
FROM _pgdorm.lock_mode_type
ORDER BY lock_mode_type_id ASC

-- flush 178 · 1 RTT
-- [1]
COMMIT

-- flush 179 · 1 RTT
-- [1]
UPDATE _pgdorm.migration
SET
  migration_status_type_id = $1,
  finished_at = $2,
  error_detail = $3
WHERE target_schema = $4 AND migration_status_type_id = $5 AND lease_expires_at < $6

-- flush 180 · 1 RTT
-- [1] → 1 row
INSERT INTO _pgdorm.migration (
  target_schema,
  version,
  parent_version,
  title,
  migration_mode_type_id,
  migration_status_type_id,
  checksum,
  ops_json,
  schema_snapshot,
  locked_by,
  lease_expires_at,
  finished_at,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING
  migration_id,
  target_schema,
  version,
  parent_version,
  title,
  migration_mode_type_id,
  migration_status_type_id,
  checksum,
  ops_json,
  schema_snapshot,
  locked_by,
  lease_expires_at,
  started_at,
  finished_at,
  duration_ms,
  error_detail

-- flush 181 · 1 RTT
-- [1] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)

-- flush 182 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, true)
-- [3] → 1 row
SELECT set_config($1, $2, true)
-- [4] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))
-- [5]
CREATE TABLE IF NOT EXISTS door_event (
  door_event_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  scanned_at TIMESTAMP WITH TIME ZONE NOT NULL,
  dormitory_id BIGINT NOT NULL,
  room_id BIGINT NOT NULL,
  badge_code TEXT NOT NULL,
  species_type_id INTEGER NOT NULL,
  granted BOOLEAN NOT NULL,
  weight_kg DOUBLE PRECISION NOT NULL,
  tariff_eur NUMERIC(10,2) NOT NULL,
  tags TEXT[] NOT NULL,

  CONSTRAINT pk_ptfkqscu PRIMARY KEY (door_event_id, scanned_at),
  CONSTRAINT fk_hiuktnzy FOREIGN KEY (dormitory_id)
    REFERENCES dormitory (dormitory_id) ON DELETE RESTRICT,
  CONSTRAINT fk_orwehxtt FOREIGN KEY (species_type_id)
    REFERENCES species_type (species_type_id) ON DELETE RESTRICT,
  CONSTRAINT fk_ydtfoiww FOREIGN KEY (room_id)
    REFERENCES room (room_id) ON DELETE RESTRICT
) PARTITION BY RANGE (scanned_at)
-- [6]
CREATE INDEX IF NOT EXISTS ix_gqpwlohi
  ON door_event (room_id)
-- [7]
CREATE INDEX IF NOT EXISTS ix_sjxhenuf
  ON door_event (species_type_id)
-- [8]
CREATE INDEX IF NOT EXISTS ix_vvlsihzt
  ON door_event (dormitory_id)
-- [9]
CREATE TABLE IF NOT EXISTS front_desk_note (
  front_desk_note_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  room_id BIGINT,
  message TEXT NOT NULL,

  CONSTRAINT pk_tqjhzfev PRIMARY KEY (front_desk_note_id),
  CONSTRAINT fk_nxfxutbe FOREIGN KEY (dormitory_id)
    REFERENCES dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT fk_vaarujcd FOREIGN KEY (room_id)
    REFERENCES room (room_id) ON DELETE SET NULL
)
-- [10]
CREATE INDEX IF NOT EXISTS ix_bjarnyne
  ON front_desk_note (dormitory_id, room_id)
-- [11]
CREATE INDEX IF NOT EXISTS ix_mapetmqh
  ON front_desk_note (room_id)
  WHERE room_id IS NOT NULL
-- [12]
CREATE TABLE IF NOT EXISTS guest_review (
  guest_review_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  guest_id BIGINT NOT NULL,
  title TEXT NOT NULL,
  body TEXT NOT NULL,
  score NUMERIC NOT NULL,
  featured BOOLEAN NOT NULL DEFAULT false,
  meta JSONB NOT NULL,
  created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),

  CONSTRAINT pk_iydhuaso PRIMARY KEY (guest_review_id),
  CONSTRAINT fk_wayqbqtl FOREIGN KEY (guest_id)
    REFERENCES guest (guest_id) ON DELETE CASCADE
)
-- [13]
CREATE INDEX IF NOT EXISTS ix_csobsljh
  ON guest_review (guest_id)
-- [14]
CREATE TABLE IF NOT EXISTS guest_review_archive (
  guest_review_archive_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  guest_id BIGINT NOT NULL,
  title TEXT NOT NULL,
  score NUMERIC NOT NULL,
  archived_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),

  CONSTRAINT pk_oitowyfx PRIMARY KEY (guest_review_archive_id),
  CONSTRAINT fk_jcpradxi FOREIGN KEY (guest_id)
    REFERENCES guest (guest_id) ON DELETE CASCADE
)
-- [15]
CREATE INDEX IF NOT EXISTS ix_prohtqha
  ON guest_review_archive (guest_id)
-- [16]
CREATE TABLE IF NOT EXISTS task_kind_type (
  task_kind_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_umkvyitr PRIMARY KEY (task_kind_type_id),
  CONSTRAINT uq_saqyhgcl UNIQUE (code)
)
-- [17] → 2 affected
INSERT INTO task_kind_type (task_kind_type_id, code)
VALUES ($1, $2), ($3, $4)
ON CONFLICT (task_kind_type_id) DO NOTHING
-- [18]
CREATE TABLE IF NOT EXISTS task (
  task_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  task_kind_type_id INTEGER NOT NULL,
  room_id BIGINT NOT NULL,
  summary TEXT NOT NULL,
  claimed_by TEXT,
  done BOOLEAN NOT NULL DEFAULT false,

  CONSTRAINT pk_gjebsfgw PRIMARY KEY (task_id),
  CONSTRAINT uq_zeycthav UNIQUE (task_id, task_kind_type_id),
  CONSTRAINT fk_fhiwczny FOREIGN KEY (room_id)
    REFERENCES room (room_id) ON DELETE CASCADE,
  CONSTRAINT fk_mkqjrtgu FOREIGN KEY (task_kind_type_id)
    REFERENCES task_kind_type (task_kind_type_id) ON DELETE RESTRICT,
  CONSTRAINT ck_uriyjvsi CHECK (task_kind_type_id IN (1, 2))
)
-- [19]
CREATE INDEX IF NOT EXISTS ix_aedcgeqy
  ON task (room_id)
-- [20]
CREATE INDEX IF NOT EXISTS ix_htrdtxsl
  ON task (task_kind_type_id)
-- [21]
CREATE TABLE IF NOT EXISTS cleaning_task (
  task_id BIGINT NOT NULL,
  task_kind_type_id INTEGER NOT NULL DEFAULT 1,
  extra_towels SMALLINT NOT NULL DEFAULT 2,
  peanut_refill_kg SMALLINT NOT NULL DEFAULT 5,

  CONSTRAINT pk_hbyqsjbo PRIMARY KEY (task_id),
  CONSTRAINT fk_raxruhzq FOREIGN KEY (task_id, task_kind_type_id)
    REFERENCES task (task_id, task_kind_type_id) ON DELETE CASCADE,
  CONSTRAINT ck_diblexrr CHECK (task_kind_type_id = 1)
)
-- [22]
CREATE TABLE IF NOT EXISTS maintenance_task (
  task_id BIGINT NOT NULL,
  task_kind_type_id INTEGER NOT NULL DEFAULT 2,
  requires_welder BOOLEAN NOT NULL DEFAULT false,
  parts_cost NUMERIC(10,2) NOT NULL DEFAULT 0.00,

  CONSTRAINT pk_slfxspyd PRIMARY KEY (task_id),
  CONSTRAINT fk_hdzbrrqh FOREIGN KEY (task_id, task_kind_type_id)
    REFERENCES task (task_id, task_kind_type_id) ON DELETE CASCADE,
  CONSTRAINT ck_zfbkqsie CHECK (task_kind_type_id = 2)
)
-- [23]
COMMIT

-- flush 183 · 1 RTT
-- [1] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [2] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [3] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [4] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [5] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [6] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [7] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [8] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [9] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [10] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [11] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [12] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [13] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [14] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [15] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [16] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [17] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [18] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [19] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [20] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [21] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [22] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [23] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [24] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [25] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [26] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [27] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [28] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [29] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [30] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [31] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [32] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [33] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [34] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)
-- [35] → 1 affected
INSERT INTO _pgdorm.migration_step (
  migration_id,
  step_index,
  op_kind,
  target_table,
  sql_text,
  lock_mode_type_id,
  hazard_level_type_id,
  transactional,
  migration_status_type_id,
  duration_ms,
  error_detail
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [36] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)

-- flush 184 · 1 RTT
-- [1] → 25 rows
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC

-- flush 185 · 1 RTT
-- [1] → 131 rows
SELECT
  attrelid,
  attnum,
  attname,
  pg_catalog.format_type(atttypid, atttypmod),
  attnotnull,
  attidentity,
  attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC
-- [2] → 27 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 203 rows
SELECT
  conrelid,
  conname,
  contype,
  convalidated,
  conkey,
  confrelid,
  confkey,
  confdeltype,
  confdelsetcols,
  conindid,
  pg_catalog.pg_get_constraintdef(oid),
  condeferrable,
  condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 46 rows
SELECT
  pg_index.indrelid,
  pg_index.indexrelid,
  idx_cls.relname,
  pg_index.indkey,
  pg_index.indnatts,
  pg_index.indnkeyatts,
  pg_index.indisunique,
  pg_index.indisprimary,
  pg_index.indisvalid,
  pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid),
  pg_am.amname,
  pg_catalog.pg_get_indexdef(pg_index.indexrelid),
  pg_index.indoption,
  pg_index.indnullsnotdistinct
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS idx_cls ON pg_index.indexrelid = idx_cls.oid
JOIN pg_catalog.pg_am ON idx_cls.relam = pg_am.oid
WHERE pg_index.indrelid = ANY($1) AND pg_index.indisprimary = $2
ORDER BY idx_cls.relname ASC
-- [5] → 1 row
SELECT partrelid, partstrat, partattrs
FROM pg_catalog.pg_partitioned_table
WHERE partrelid = ANY($1)
-- [6]
SELECT
  view_nsp.nspname,
  view_cls.relname,
  view_cls.relkind,
  pg_depend.refobjid,
  pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4))
-- [7] → 4 rows
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC
-- [8] → 4 rows
SELECT species_type_id, code
FROM species_type
ORDER BY species_type_id ASC
-- [9] → 4 rows
SELECT room_category_type_id, code
FROM room_category_type
ORDER BY room_category_type_id ASC
-- [10] → 4 rows
SELECT loyalty_tier_type_id, code
FROM loyalty_tier_type
ORDER BY loyalty_tier_type_id ASC
-- [11] → 5 rows
SELECT booking_status_type_id, code
FROM booking_status_type
ORDER BY booking_status_type_id ASC
-- [12] → 3 rows
SELECT booking_channel_type_id, code
FROM booking_channel_type
ORDER BY booking_channel_type_id ASC
-- [13] → 4 rows
SELECT charge_kind_type_id, code
FROM charge_kind_type
ORDER BY charge_kind_type_id ASC
-- [14] → 3 rows
SELECT payment_method_type_id, code
FROM payment_method_type
ORDER BY payment_method_type_id ASC
-- [15] → 2 rows
SELECT task_kind_type_id, code
FROM task_kind_type
ORDER BY task_kind_type_id ASC

-- flush 186 · 1 RTT
-- [1] → 1 row
UPDATE _pgdorm.migration
SET
  migration_status_type_id = $1,
  schema_snapshot = $2,
  locked_by = $3,
  lease_expires_at = $4,
  finished_at = $5,
  duration_ms = $6
WHERE migration_id = $7
RETURNING
  migration_id,
  target_schema,
  version,
  parent_version,
  title,
  migration_mode_type_id,
  migration_status_type_id,
  checksum,
  ops_json,
  schema_snapshot,
  locked_by,
  lease_expires_at,
  started_at,
  finished_at,
  duration_ms,
  error_detail

-- flush 187 · 1 RTT
-- [1] → 1 affected
INSERT INTO _pgdorm.migration_event (
  migration_id,
  migration_event_type_id,
  step_index,
  duration_ms,
  detail
)
VALUES ($1, $2, $3, $4, $5)

-- flush 188 · 1 RTT
-- [1] → 1 row
SELECT pg_class.relname
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relname = $2

-- flush 189 · 1 RTT
-- [1] → 7 rows
SELECT
  migration_id,
  target_schema,
  version,
  parent_version,
  title,
  migration_mode_type_id,
  migration_status_type_id,
  checksum,
  ops_json,
  schema_snapshot,
  locked_by,
  lease_expires_at,
  started_at,
  finished_at,
  duration_ms,
  error_detail
FROM _pgdorm.migration
WHERE target_schema = $1
ORDER BY migration_id ASC

-- flush 190 · 1 RTT
-- [1] → 25 rows
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC

-- flush 191 · 1 RTT
-- [1] → 131 rows
SELECT
  attrelid,
  attnum,
  attname,
  pg_catalog.format_type(atttypid, atttypmod),
  attnotnull,
  attidentity,
  attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC
-- [2] → 27 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 203 rows
SELECT
  conrelid,
  conname,
  contype,
  convalidated,
  conkey,
  confrelid,
  confkey,
  confdeltype,
  confdelsetcols,
  conindid,
  pg_catalog.pg_get_constraintdef(oid),
  condeferrable,
  condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 46 rows
SELECT
  pg_index.indrelid,
  pg_index.indexrelid,
  idx_cls.relname,
  pg_index.indkey,
  pg_index.indnatts,
  pg_index.indnkeyatts,
  pg_index.indisunique,
  pg_index.indisprimary,
  pg_index.indisvalid,
  pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid),
  pg_am.amname,
  pg_catalog.pg_get_indexdef(pg_index.indexrelid),
  pg_index.indoption,
  pg_index.indnullsnotdistinct
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS idx_cls ON pg_index.indexrelid = idx_cls.oid
JOIN pg_catalog.pg_am ON idx_cls.relam = pg_am.oid
WHERE pg_index.indrelid = ANY($1) AND pg_index.indisprimary = $2
ORDER BY idx_cls.relname ASC
-- [5] → 1 row
SELECT partrelid, partstrat, partattrs
FROM pg_catalog.pg_partitioned_table
WHERE partrelid = ANY($1)
-- [6]
SELECT
  view_nsp.nspname,
  view_cls.relname,
  view_cls.relkind,
  pg_depend.refobjid,
  pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4))
-- [7] → 4 rows
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC
-- [8] → 4 rows
SELECT species_type_id, code
FROM species_type
ORDER BY species_type_id ASC
-- [9] → 4 rows
SELECT room_category_type_id, code
FROM room_category_type
ORDER BY room_category_type_id ASC
-- [10] → 4 rows
SELECT loyalty_tier_type_id, code
FROM loyalty_tier_type
ORDER BY loyalty_tier_type_id ASC
-- [11] → 5 rows
SELECT booking_status_type_id, code
FROM booking_status_type
ORDER BY booking_status_type_id ASC
-- [12] → 3 rows
SELECT booking_channel_type_id, code
FROM booking_channel_type
ORDER BY booking_channel_type_id ASC
-- [13] → 4 rows
SELECT charge_kind_type_id, code
FROM charge_kind_type
ORDER BY charge_kind_type_id ASC
-- [14] → 3 rows
SELECT payment_method_type_id, code
FROM payment_method_type
ORDER BY payment_method_type_id ASC
-- [15] → 2 rows
SELECT task_kind_type_id, code
FROM task_kind_type
ORDER BY task_kind_type_id ASC

-- flush 192 · 1 RTT
-- [1] → 1 row
SELECT pg_class.relname
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relname = $2

-- flush 193 · 1 RTT
-- [1] → 1 row
SELECT
  migration_id,
  target_schema,
  version,
  parent_version,
  title,
  migration_mode_type_id,
  migration_status_type_id,
  checksum,
  ops_json,
  schema_snapshot,
  locked_by,
  lease_expires_at,
  started_at,
  finished_at,
  duration_ms,
  error_detail
FROM _pgdorm.migration
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_id DESC
LIMIT $3
