-- pgdorm wire transcript · example `mig_advanced_pg_evolution`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 53

-- flush · 1 RTT
-- [1]
SELECT oid, nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1)
-- [2]
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relkind, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity, pg_class.relispartition, pg_class.reloptions
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2)
-- [3] → 4 rows
SELECT extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC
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
-- [5]
SELECT DISTINCT ON (migration_status_type_id) migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, managed_roles, before_snapshot_hash, after_snapshot_hash, snapshot_verified, locked_by, lease_expires_at, backend_pid, backend_start, started_at, finished_at, duration_ms, error_detail
FROM _pgdm.migration_record
WHERE target_schema = $1
ORDER BY migration_status_type_id ASC, migration_record_id DESC

-- flush · 1 RTT
-- [1]
BEGIN
-- [2]
CREATE TEMP TABLE dormitory (
  dormitory_id BIGINT,
  region_id BIGINT,
  code VARCHAR(8),
  name TEXT,
  city TEXT,
  country VARCHAR(2),
  timezone TEXT,
  check_in TIME DEFAULT '15:00:00'::time,
  check_out TIME DEFAULT '11:00:00'::time,
  city_tax NUMERIC(10, 2) DEFAULT 2.50,
  opened_on DATE
) ON COMMIT DROP
-- [3]
CREATE INDEX _pgd_cix_0_0
  ON pg_temp.dormitory (region_id)
  WHERE region_id IS NOT NULL
-- [4]
CREATE TEMP TABLE region (
  region_id BIGINT,
  code VARCHAR(8),
  name TEXT,
  parent_region_id BIGINT
) ON COMMIT DROP
-- [5]
CREATE INDEX _pgd_cix_1_0
  ON pg_temp.region (parent_region_id)
  WHERE parent_region_id IS NOT NULL
-- [6]
CREATE TEMP TABLE front_desk_note (
  front_desk_note_id BIGINT,
  dormitory_id BIGINT,
  room_id BIGINT,
  message TEXT
) ON COMMIT DROP
-- [7]
CREATE INDEX _pgd_cix_2_1
  ON pg_temp.front_desk_note (room_id)
  WHERE room_id IS NOT NULL
-- [8]
CREATE TEMP TABLE room (
  room_id BIGINT,
  dormitory_id BIGINT,
  number VARCHAR(8),
  floor SMALLINT,
  room_category_type_id INTEGER,
  max_weight_kg INTEGER DEFAULT 6000,
  max_guests SMALLINT,
  amenities TEXT[],
  out_of_service BOOLEAN DEFAULT false,

  CONSTRAINT ck__room__max_weight_kg_500__ympyuu CHECK (max_weight_kg >= 500),
  CONSTRAINT ck__room__max_guests_between_1_and_8__rklvfl CHECK (max_guests BETWEEN 1 AND 8)
) ON COMMIT DROP
-- [9]
CREATE INDEX _pgd_cix_3_0
  ON pg_temp.room (dormitory_id, room_category_type_id)
  WHERE out_of_service IS FALSE
-- [10] → 1 row
SELECT set_config($1, current_setting($2), $3), set_config($4, $5, $6)
-- [11] → 28 rows
SELECT pg_class.relname, pg_attribute.attnum, pg_attribute.attname, pg_attribute.attgenerated
FROM pg_catalog.pg_attribute
JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
WHERE pg_class.relpersistence = $1 AND pg_class.relname = ANY($2) AND pg_attribute.attnum > $3
-- [12] → 5 rows
SELECT pg_class.relname, pg_attrdef.adnum, pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
WHERE pg_class.relpersistence = $1 AND pg_class.relname = ANY($2)
-- [13] → 2 rows
SELECT pg_class.relname, pg_constraint.conname, pg_get_constraintdef(pg_constraint.oid, $1)
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
WHERE pg_class.relpersistence = $2 AND pg_class.relname = ANY($3)
-- [14] → 4 rows
SELECT tbl_rel.relname AS tbl_relname, idx_rel.relname AS idx_relname, pg_index.indisunique, pg_index.indnullsnotdistinct, idx_rel.reloptions, pg_get_indexdef(pg_index.indexrelid)
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS tbl_rel ON pg_index.indrelid = tbl_rel.oid
JOIN pg_catalog.pg_class AS idx_rel ON pg_index.indexrelid = idx_rel.oid
WHERE tbl_rel.relpersistence = $1 AND tbl_rel.relname = ANY($2)
-- [15] → 1 row
SELECT set_config($1, current_setting($2), $3)
-- [16]
COMMIT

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
SELECT set_config($1, $2, $3), set_config($4, $5, $6), set_config($7, $8, $9), pg_advisory_xact_lock(hashtext($10)), pg_advisory_xact_lock(hashtext($11)), pg_advisory_xact_lock(hashtext($12))
-- [3]
CREATE SCHEMA IF NOT EXISTS core
-- [4]
CREATE SCHEMA IF NOT EXISTS ops
-- [5]
CREATE SCHEMA IF NOT EXISTS security
-- [6]
CREATE TABLE IF NOT EXISTS core.region (
  region_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  code VARCHAR(8) NOT NULL,
  name TEXT NOT NULL,
  parent_region_id BIGINT,

  CONSTRAINT pk__region__region_id__adiowi PRIMARY KEY (region_id),
  CONSTRAINT uq__region__code__rywsgy UNIQUE (code),
  CONSTRAINT fk__region__parent_region_id__region__nrebes FOREIGN KEY (parent_region_id)
    REFERENCES core.region (region_id) ON DELETE SET NULL DEFERRABLE INITIALLY DEFERRED
)
-- [7]
CREATE INDEX IF NOT EXISTS ix__region__parent_region_id__ihjjnf
  ON core.region (parent_region_id)
  WHERE parent_region_id IS NOT NULL
-- [8]
CREATE TABLE IF NOT EXISTS core.dormitory (
  dormitory_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  region_id BIGINT,
  code VARCHAR(8) NOT NULL,
  name TEXT NOT NULL,
  city TEXT NOT NULL,
  country VARCHAR(2) NOT NULL,
  timezone TEXT NOT NULL,
  check_in TIME NOT NULL DEFAULT '15:00:00'::time,
  check_out TIME NOT NULL DEFAULT '11:00:00'::time,
  city_tax NUMERIC(10, 2) NOT NULL DEFAULT 2.50,
  opened_on DATE NOT NULL,

  CONSTRAINT pk__dormitory__dormitory_id__fzjbbm PRIMARY KEY (dormitory_id),
  CONSTRAINT uq__dormitory__code__fyjzeu UNIQUE (code),
  CONSTRAINT fk__dormitory__region_id__region__gsfbnb FOREIGN KEY (region_id)
    REFERENCES core.region (region_id) ON DELETE SET NULL
)
-- [9]
CREATE INDEX IF NOT EXISTS ix__dormitory__region_id__jzaebs
  ON core.dormitory (region_id)
  WHERE region_id IS NOT NULL
-- [10]
CREATE TABLE IF NOT EXISTS core.room_category_type (
  room_category_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk__room_category_type__room_category_type_id__rumjiz PRIMARY KEY (room_category_type_id),
  CONSTRAINT uq__room_category_type__code__trwdru UNIQUE (code)
)
-- [11] → 4 affected
INSERT INTO core.room_category_type (room_category_type_id, code)
SELECT u.room_category_type_id, u.code
FROM UNNEST($1::INTEGER[], $2::TEXT[]) AS u(room_category_type_id, code)
ON CONFLICT (room_category_type_id) DO NOTHING
-- [12]
CREATE TABLE IF NOT EXISTS core.species_type (
  species_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk__species_type__species_type_id__cpzxhf PRIMARY KEY (species_type_id),
  CONSTRAINT uq__species_type__code__esgpov UNIQUE (code)
)
-- [13] → 4 affected
INSERT INTO core.species_type (species_type_id, code)
SELECT u.species_type_id, u.code
FROM UNNEST($1::INTEGER[], $2::TEXT[]) AS u(species_type_id, code)
ON CONFLICT (species_type_id) DO NOTHING
-- [14]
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

  CONSTRAINT pk__room__room_id__esevvp PRIMARY KEY (room_id),
  CONSTRAINT uq__room__dormitory_id__number__zpapyc UNIQUE (dormitory_id, number),
  CONSTRAINT fk__room__dormitory_id__dormitory__mwnhzk FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT fk__room__room_category_type_id__room_category_type__uehotz FOREIGN KEY (room_category_type_id)
    REFERENCES core.room_category_type (room_category_type_id) ON DELETE RESTRICT,
  CONSTRAINT ck__room__max_weight_kg_500__ympyuu CHECK (max_weight_kg >= 500),
  CONSTRAINT ck__room__max_guests_between_1_and_8__rklvfl CHECK (max_guests BETWEEN 1 AND 8)
)
-- [15]
CREATE INDEX IF NOT EXISTS ix__room__dormitory_id__room_category_type_id__juosxo
  ON ops.room (dormitory_id, room_category_type_id)
  WHERE out_of_service IS FALSE
-- [16]
CREATE INDEX IF NOT EXISTS ix__room__room_category_type_id__zasvpx
  ON ops.room (room_category_type_id)
-- [17]
CREATE TABLE IF NOT EXISTS ops.front_desk_note (
  front_desk_note_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  room_id BIGINT,
  message TEXT NOT NULL,

  CONSTRAINT pk__front_desk_note__front_desk_note_id__tovjhz PRIMARY KEY (front_desk_note_id),
  CONSTRAINT fk__front_desk_note__dormitory_id__dormitory__lqpyam FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT fk__front_desk_note__room_id__room__lqzsmw FOREIGN KEY (room_id)
    REFERENCES ops.room (room_id) ON DELETE SET NULL
)
-- [18]
CREATE INDEX IF NOT EXISTS ix__front_desk_note__dormitory_id__room_id__oiwxpd
  ON ops.front_desk_note (dormitory_id, room_id)
-- [19]
CREATE INDEX IF NOT EXISTS ix__front_desk_note__room_id__pzynri
  ON ops.front_desk_note (room_id)
  WHERE room_id IS NOT NULL
-- [20]
CREATE TABLE IF NOT EXISTS security.door_event (
  door_event_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  scanned_at TIMESTAMPTZ NOT NULL,
  dormitory_id BIGINT NOT NULL,
  room_id BIGINT NOT NULL,
  badge_code TEXT NOT NULL,
  species_type_id INTEGER NOT NULL,
  granted BOOLEAN NOT NULL,
  weight_kg DOUBLE PRECISION NOT NULL,
  tariff_eur NUMERIC(10, 2) NOT NULL,
  tags TEXT[] NOT NULL,

  CONSTRAINT pk__door_event__door_event_id__scanned_at__tsddel PRIMARY KEY (door_event_id, scanned_at),
  CONSTRAINT fk__door_event__dormitory_id__dormitory__pccmtc FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE RESTRICT,
  CONSTRAINT fk__door_event__room_id__room__bpzaim FOREIGN KEY (room_id)
    REFERENCES ops.room (room_id) ON DELETE RESTRICT,
  CONSTRAINT fk__door_event__species_type_id__species_type__wfqeql FOREIGN KEY (species_type_id)
    REFERENCES core.species_type (species_type_id) ON DELETE RESTRICT
) PARTITION BY RANGE (scanned_at)
-- [21]
CREATE INDEX IF NOT EXISTS ix__door_event__dormitory_id__rbzvmp
  ON security.door_event (dormitory_id)
-- [22]
CREATE INDEX IF NOT EXISTS ix__door_event__room_id__dposxu
  ON security.door_event (room_id)
-- [23]
CREATE INDEX IF NOT EXISTS ix__door_event__species_type_id__egwcvl
  ON security.door_event (species_type_id)
-- [24] → 21 affected
INSERT INTO _pgdm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms, error_detail)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5, u.c6, u.c7, u.c8, u.c9, u.c10
FROM unnest($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, c6, c7, c8, c9, c10, ord)
ORDER BY u.ord
-- [25] → 21 affected
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4
FROM unnest($1, $2, $3, $4, $5) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, ord)
ORDER BY u.ord
-- [26]
COMMIT

-- flush · 1 RTT
-- [1] → 3 rows · ref:aa97dff4
-- [2] → 7 rows · ref:c9c652a6
-- [3] → 4 rows · ref:fe19c7cd

-- flush · 1 RTT
-- [1] → 1 row
SELECT set_config($1, current_setting($2), $3), set_config($4, $5, $6)
-- [2] → 42 rows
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
-- [3] → 5 rows
SELECT pg_attrdef.adrelid, pg_attrdef.adnum, pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1)
-- [4] → 62 rows
SELECT pg_constraint.conrelid, pg_constraint.conname, pg_constraint.contype, pg_constraint.conkey, pg_constraint.confrelid, pg_constraint.confkey, pg_constraint.convalidated, pg_constraint.conenforced, pg_constraint.condeferrable, pg_constraint.condeferred, pg_constraint.conperiod, pg_get_constraintdef(pg_constraint.oid, $1), ref_ns.nspname AS ref_schema, ref_cls.relname AS ref_table
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
LEFT JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
WHERE pg_namespace.nspname = ANY($2) AND pg_constraint.conparentid = $3
-- [5] → 21 rows
SELECT pg_index.indrelid, idx_rel.relname, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_index.indnullsnotdistinct, idx_rel.reloptions, pg_get_indexdef(pg_index.indexrelid)
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS tbl_rel ON pg_index.indrelid = tbl_rel.oid
JOIN pg_catalog.pg_namespace ON tbl_rel.relnamespace = pg_namespace.oid
JOIN pg_catalog.pg_class AS idx_rel ON pg_index.indexrelid = idx_rel.oid
WHERE pg_namespace.nspname = ANY($1)
-- [6] → 1 row
SELECT pg_partitioned_table.partrelid, pg_partitioned_table.partstrat, pg_partitioned_table.partattrs, pg_get_partkeydef(pg_partitioned_table.partrelid)
FROM pg_catalog.pg_partitioned_table
JOIN pg_catalog.pg_class ON pg_partitioned_table.partrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1)
-- [7]
SELECT schemaname, tablename, policyname, permissive, roles, cmd, qual, with_check
FROM pg_catalog.pg_policies
WHERE schemaname = ANY($1)
-- [8]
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
-- [1] → 3 rows · ref:aa97dff4
-- [2] → 7 rows · ref:c9c652a6
-- [3] → 4 rows · ref:fe19c7cd
-- [4] → 1 row
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, managed_roles, before_snapshot_hash, after_snapshot_hash, snapshot_verified, locked_by, lease_expires_at, backend_pid, backend_start, started_at, finished_at, duration_ms, error_detail
FROM _pgdm.migration_record
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_record_id DESC
LIMIT $3

-- flush · 1 RTT
-- [1] → 1 row
SELECT set_config($1, current_setting($2), $3), set_config($4, $5, $6)
-- [2] → 42 rows · ref:f178d251
-- [3] → 5 rows · ref:47ea948d
-- [4] → 62 rows · ref:6e4dd791
-- [5] → 21 rows · ref:bf922a32
-- [6] → 1 row · ref:4381fad2
-- [7] · ref:5641e40e
-- [8] · ref:89b646b1
-- [9] · ref:5d7dd917
-- [10] → 1 row
SELECT set_config($1, current_setting($2), $3)
-- [11] → 4 rows
SELECT cast(species_type_id AS TEXT), code
FROM core.species_type
-- [12] → 4 rows
SELECT cast(room_category_type_id AS TEXT), code
FROM core.room_category_type
-- [13] → 17 rows
SELECT src_ns.nspname, src_cls.relname, pg_constraint.conname, ref_ns.nspname, ref_cls.relname
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class AS src_cls ON pg_constraint.conrelid = src_cls.oid
JOIN pg_catalog.pg_namespace AS src_ns ON src_cls.relnamespace = src_ns.oid
JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
WHERE pg_constraint.conparentid = $1

-- flush · 1 RTT
-- [1] → 3 rows · ref:aa97dff4
-- [2] → 7 rows · ref:c9c652a6
-- [3] → 4 rows · ref:fe19c7cd
-- [4] · ref:318af039
-- [5] → 1 row · ref:501347b2

-- flush · 1 RTT
-- [1] → 1 row
SELECT set_config($1, current_setting($2), $3), set_config($4, $5, $6)
-- [2] → 42 rows · ref:f178d251
-- [3] → 5 rows · ref:47ea948d
-- [4] → 62 rows · ref:6e4dd791
-- [5] → 21 rows · ref:bf922a32
-- [6] → 1 row · ref:4381fad2
-- [7] · ref:5641e40e
-- [8] · ref:89b646b1
-- [9] · ref:5d7dd917
-- [10] → 1 row
SELECT set_config($1, current_setting($2), $3)
-- [11] → 4 rows
SELECT cast(species_type_id AS TEXT), code
FROM core.species_type
-- [12] → 4 rows
SELECT cast(room_category_type_id AS TEXT), code
FROM core.room_category_type
-- [13] → 17 rows · ref:d0bebd89

-- flush · 1 RTT
-- [1] · ref:318af039
-- [2] → 1 row · ref:8cee2855
-- [3] → 1 affected · ref:018b797f

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, $3), set_config($4, $5, $6), set_config($7, $8, $9), pg_advisory_xact_lock(hashtext($10)), pg_advisory_xact_lock(hashtext($11)), pg_advisory_xact_lock(hashtext($12))
-- [3] → 1 affected
INSERT INTO core.room_category_type (room_category_type_id, code)
SELECT u.room_category_type_id, u.code
FROM UNNEST($1::INTEGER[], $2::TEXT[]) AS u(room_category_type_id, code)
ON CONFLICT (room_category_type_id) DO NOTHING
-- [4] → 1 affected
INSERT INTO _pgdm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
-- [5] → 1 affected
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES ($1, $2, $3, $4, $5)
-- [6]
COMMIT

-- flush · 1 RTT
-- [1] → 3 rows · ref:aa97dff4
-- [2] → 7 rows · ref:c9c652a6
-- [3] → 4 rows · ref:fe19c7cd

-- flush · 1 RTT
-- [1] → 1 row
SELECT set_config($1, current_setting($2), $3), set_config($4, $5, $6)
-- [2] → 42 rows · ref:f178d251
-- [3] → 5 rows · ref:47ea948d
-- [4] → 62 rows · ref:6e4dd791
-- [5] → 21 rows · ref:bf922a32
-- [6] → 1 row · ref:4381fad2
-- [7] · ref:5641e40e
-- [8] · ref:89b646b1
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
-- [1] → 5 rows
SELECT room_category_type_id, code
FROM core.room_category_type
ORDER BY room_category_type_id ASC

-- flush · 1 RTT
-- [1] → 1 row
INSERT INTO core.region (code, name, parent_region_id)
VALUES ($1, $2, $3)
RETURNING region_id

-- flush · 1 RTT
-- [1] → 1 affected
INSERT INTO core.region (code, name, parent_region_id)
VALUES ($1, $2, $3)

-- flush · 1 RTT
-- [1] → 1 row
SELECT count(*)
FROM core.region

-- flush · 1 RTT
-- [1] · ref:318af039
-- [2]
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, managed_roles, before_snapshot_hash, after_snapshot_hash, snapshot_verified, locked_by, lease_expires_at, backend_pid, backend_start, started_at, finished_at, duration_ms, error_detail
FROM _pgdm.migration_record
WHERE target_schema = $1
ORDER BY migration_record_id ASC
-- [3] → 17 rows · ref:d0bebd89

-- flush · 1 RTT
-- [1] · ref:318af039
-- [2] → 1 row · ref:8cee2855
-- [3] → 1 affected · ref:018b797f

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, $3), set_config($4, $5, $6), set_config($7, $8, $9), pg_advisory_xact_lock(hashtext($10)), pg_advisory_xact_lock(hashtext($11)), pg_advisory_xact_lock(hashtext($12)), pg_advisory_xact_lock(hashtext($13))
-- [3]
ALTER TABLE ops.front_desk_note
  ENABLE ROW LEVEL SECURITY
-- [4]
ALTER TABLE ops.front_desk_note
  FORCE ROW LEVEL SECURITY
-- [5]
CREATE POLICY front_desk_note_dorm_iso ON ops.front_desk_note FOR ALL TO PUBLIC USING (cast(dormitory_id AS TEXT) = (SELECT current_setting('app.dormitory_id', TRUE)))
-- [6] → 3 affected · ref:362ce3e2
-- [7] → 3 affected · ref:168bdce8
-- [8]
COMMIT

-- flush · 1 RTT
-- [1] → 3 rows · ref:aa97dff4
-- [2] → 7 rows · ref:c9c652a6
-- [3] → 4 rows · ref:fe19c7cd

-- flush · 1 RTT
-- [1] → 1 row
SELECT set_config($1, current_setting($2), $3), set_config($4, $5, $6)
-- [2] → 42 rows · ref:f178d251
-- [3] → 5 rows · ref:47ea948d
-- [4] → 62 rows · ref:6e4dd791
-- [5] → 21 rows · ref:bf922a32
-- [6] → 1 row · ref:4381fad2
-- [7] → 1 row · ref:5641e40e
-- [8] · ref:89b646b1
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
-- [1]
BEGIN READ ONLY
-- [2] → 1 row
SELECT pg_class.oid, pg_class.relname, pg_class.relnamespace, pg_class.relkind, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity, pg_class.relispartition, pg_class.reloptions
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relname = $2
-- [3]
COMMIT

-- flush · 1 RTT
-- [1] → 1 row · ref:aa97dff4
-- [2] → 1 row · ref:c9c652a6
-- [3] → 4 rows · ref:fe19c7cd

-- flush · 1 RTT
-- [1] → 1 row
SELECT set_config($1, current_setting($2), $3), set_config($4, $5, $6)
-- [2] → 10 rows · ref:f178d251
-- [3] · ref:47ea948d
-- [4] → 14 rows · ref:6e4dd791
-- [5] → 4 rows · ref:bf922a32
-- [6] → 1 row · ref:4381fad2
-- [7] · ref:5641e40e
-- [8] · ref:89b646b1
-- [9] · ref:5d7dd917
-- [10] → 1 row
SELECT set_config($1, current_setting($2), $3)

-- flush · 1 RTT
-- [1] → 1 row · ref:aa97dff4
-- [2] → 2 rows · ref:c9c652a6
-- [3] → 4 rows · ref:fe19c7cd

-- flush · 1 RTT
-- [1] → 1 row
SELECT set_config($1, current_setting($2), $3), set_config($4, $5, $6)
-- [2] → 13 rows · ref:f178d251
-- [3] → 2 rows · ref:47ea948d
-- [4] → 21 rows · ref:6e4dd791
-- [5] → 7 rows · ref:bf922a32
-- [6] · ref:4381fad2
-- [7] → 1 row · ref:5641e40e
-- [8] · ref:89b646b1
-- [9] · ref:5d7dd917
-- [10] → 1 row
SELECT set_config($1, current_setting($2), $3)

-- flush · 1 RTT
-- [1] · ref:318af039
-- [2] → 1 row · ref:d49281d3
-- [3] → 17 rows · ref:d0bebd89

-- flush · 1 RTT
-- [1] · ref:318af039
-- [2] → 1 row · ref:8cee2855
-- [3] → 1 affected · ref:018b797f

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, $3), set_config($4, $5, $6), set_config($7, $8, $9), pg_advisory_xact_lock(hashtext($10)), pg_advisory_xact_lock(hashtext($11)), pg_advisory_xact_lock(hashtext($12)), pg_advisory_xact_lock(hashtext($13))
-- [3]
CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public
-- [4] → 1 affected · ref:36060b48
-- [5] → 1 affected · ref:775ab41a
-- [6]
COMMIT

-- flush · 1 RTT
-- [1] → 3 rows · ref:aa97dff4
-- [2] → 7 rows · ref:c9c652a6
-- [3] → 4 rows · ref:fe19c7cd

-- flush · 1 RTT
-- [1] → 1 row
SELECT set_config($1, current_setting($2), $3), set_config($4, $5, $6)
-- [2] → 42 rows · ref:f178d251
-- [3] → 5 rows · ref:47ea948d
-- [4] → 62 rows · ref:6e4dd791
-- [5] → 21 rows · ref:bf922a32
-- [6] → 1 row · ref:4381fad2
-- [7] → 1 row · ref:5641e40e
-- [8] · ref:89b646b1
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
-- [1] → 3 rows · ref:aa97dff4
-- [2] → 7 rows · ref:c9c652a6
-- [3] → 4 rows · ref:fe19c7cd
-- [4] → 1 row · ref:5654fb66

-- flush · 1 RTT
-- [1] → 1 row
SELECT set_config($1, current_setting($2), $3), set_config($4, $5, $6)
-- [2] → 42 rows · ref:f178d251
-- [3] → 5 rows · ref:47ea948d
-- [4] → 62 rows · ref:6e4dd791
-- [5] → 21 rows · ref:bf922a32
-- [6] → 1 row · ref:4381fad2
-- [7] → 1 row · ref:5641e40e
-- [8] · ref:89b646b1
-- [9] · ref:5d7dd917
-- [10] → 1 row
SELECT set_config($1, current_setting($2), $3)
-- [11] → 4 rows
SELECT cast(species_type_id AS TEXT), code
FROM core.species_type
-- [12] → 5 rows
SELECT cast(room_category_type_id AS TEXT), code
FROM core.room_category_type
-- [13] → 17 rows · ref:d0bebd89

-- flush · 1 RTT
-- [1]
BEGIN
-- [2]
CREATE TEMP TABLE front_desk_note (
  front_desk_note_id BIGINT,
  dormitory_id BIGINT,
  room_id BIGINT,
  message TEXT
) ON COMMIT DROP
-- [3]
CREATE INDEX _pgd_cix_0_1
  ON pg_temp.front_desk_note (room_id)
  WHERE room_id IS NOT NULL
-- [4]
CREATE POLICY front_desk_note_dorm_iso ON pg_temp.front_desk_note FOR ALL TO PUBLIC USING (cast(dormitory_id AS TEXT) = (SELECT current_setting('app.dormitory_id', TRUE)))
-- [5] → 1 row
SELECT set_config($1, current_setting($2), $3), set_config($4, $5, $6)
-- [6] → 4 rows · ref:92bad176
-- [7] · ref:b6151e0c
-- [8] · ref:ed02906b
-- [9] → 1 row · ref:289ec0c2
-- [10] → 1 row
SELECT pg_class.relname, pg_policy.polname, pg_get_expr(pg_policy.polqual, pg_policy.polrelid), pg_get_expr(pg_policy.polwithcheck, pg_policy.polrelid)
FROM pg_catalog.pg_policy
JOIN pg_catalog.pg_class ON pg_policy.polrelid = pg_class.oid
WHERE pg_class.relpersistence = $1 AND pg_class.relname = ANY($2)
-- [11] → 1 row
SELECT set_config($1, current_setting($2), $3)
-- [12]
COMMIT

-- flush · 1 RTT
-- [1] · ref:318af039
-- [2] → 2 rows · ref:d49281d3
-- [3] → 17 rows · ref:d0bebd89

-- flush · 1 RTT
-- [1] · ref:318af039
-- [2] → 1 row · ref:8cee2855
-- [3] → 1 affected · ref:018b797f

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, $3), set_config($4, $5, $6), set_config($7, $8, $9), pg_advisory_xact_lock(hashtext($10)), pg_advisory_xact_lock(hashtext($11)), pg_advisory_xact_lock(hashtext($12)), pg_advisory_xact_lock(hashtext($13))
-- [3]
CREATE SCHEMA IF NOT EXISTS desk
-- [4]
CREATE TABLE IF NOT EXISTS desk.rate (
  rate_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  room_category_type_id INTEGER NOT NULL,
  valid_during DATERANGE NOT NULL,
  nightly_price NUMERIC(10, 2) NOT NULL,

  CONSTRAINT pk__rate__rate_id__tyinaz PRIMARY KEY (rate_id),
  CONSTRAINT tu__rate__dormitory_id__room_category_type_id__valid_d___lguhvv UNIQUE (dormitory_id, room_category_type_id, valid_during WITHOUT OVERLAPS),
  CONSTRAINT fk__rate__dormitory_id__dormitory__glhgfk FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT fk__rate__room_category_type_id__room_category_type__skbzwa FOREIGN KEY (room_category_type_id)
    REFERENCES core.room_category_type (room_category_type_id) ON DELETE RESTRICT
)
-- [5]
CREATE INDEX IF NOT EXISTS ix__rate__dormitory_id__plccrb
  ON desk.rate (dormitory_id)
-- [6]
CREATE INDEX IF NOT EXISTS ix__rate__room_category_type_id__jtjvja
  ON desk.rate (room_category_type_id)
-- [7] → 4 affected · ref:362ce3e2
-- [8] → 4 affected · ref:168bdce8
-- [9]
COMMIT

-- flush · 1 RTT
-- [1] → 4 rows · ref:aa97dff4
-- [2] → 8 rows · ref:c9c652a6
-- [3] → 4 rows · ref:fe19c7cd

-- flush · 1 RTT
-- [1] → 1 row
SELECT set_config($1, current_setting($2), $3), set_config($4, $5, $6)
-- [2] → 47 rows · ref:f178d251
-- [3] → 5 rows · ref:47ea948d
-- [4] → 71 rows · ref:6e4dd791
-- [5] → 25 rows · ref:bf922a32
-- [6] → 1 row · ref:4381fad2
-- [7] → 1 row · ref:5641e40e
-- [8] · ref:89b646b1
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
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, $3), set_config($4, $5, $6)
-- [3]
CREATE COLLATION IF NOT EXISTS ops.room_natural (provider = icu, locale = 'und-u-kn-true', deterministic = false)
-- [4]
COMMIT

-- flush · 1 RTT
-- [1]
BEGIN
-- [2]
CREATE SCHEMA IF NOT EXISTS ops
-- [3]
CREATE TABLE IF NOT EXISTS ops.room_label (
  room_label_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  code TEXT NOT NULL,
  label TEXT COLLATE ops.room_natural NOT NULL,
  wing TEXT NOT NULL,

  CONSTRAINT pk__room_label__room_label_id__eamtly PRIMARY KEY (room_label_id)
)
-- [4]
CREATE INDEX IF NOT EXISTS ix__room_label__code__label__xjjibh
  ON ops.room_label (code text_pattern_ops, label) INCLUDE (wing)
-- [5]
COMMIT

-- flush · 1 RTT
-- [1] → 3 affected
INSERT INTO ops.room_label (code, label, wing)
SELECT u.c0, u.c1, u.c2
FROM unnest($1, $2, $3) WITH ORDINALITY AS u(c0, c1, c2, ord)
ORDER BY u.ord

-- flush · 1 RTT
-- [1] → 3 rows
SELECT label
FROM ops.room_label
ORDER BY label ASC

-- flush · 1 RTT
-- [1] → 1 row · ref:aa97dff4
-- [2] → 3 rows · ref:c9c652a6
-- [3] → 4 rows · ref:fe19c7cd

-- flush · 1 RTT
-- [1] → 1 row
SELECT set_config($1, current_setting($2), $3), set_config($4, $5, $6)
-- [2] → 17 rows · ref:f178d251
-- [3] → 2 rows · ref:47ea948d
-- [4] → 26 rows · ref:6e4dd791
-- [5] → 9 rows · ref:bf922a32
-- [6] · ref:4381fad2
-- [7] → 1 row · ref:5641e40e
-- [8] · ref:89b646b1
-- [9] · ref:5d7dd917
-- [10] → 1 row
SELECT set_config($1, current_setting($2), $3)

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, $3), set_config($4, $5, $6)
-- [3]
DROP TABLE IF EXISTS ops.room_label
-- [4]
DROP COLLATION IF EXISTS ops.room_natural
-- [5]
COMMIT
