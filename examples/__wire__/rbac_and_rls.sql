-- pgdorm wire transcript · example `rbac_and_rls`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 10

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 3 rows
SELECT set_config(u.k, u.v, true) FROM (SELECT k, v, ord FROM unnest($1, $2) WITH ORDINALITY AS t(k, v, ord) ORDER BY ord) AS u
-- [3] → 1 row
INSERT INTO rbac_wing.wing_journal (dorm_wing_id, is_public, entry)
VALUES ($1, $2, $3)
RETURNING wing_journal_id, dorm_wing_id, is_public, entry
-- [4]
COMMIT

-- flush · 1 RTT
-- [1]
BEGIN READ ONLY
-- [2] → 3 rows
SELECT set_config(u.k, u.v, true) FROM (SELECT k, v, ord FROM unnest($1, $2) WITH ORDINALITY AS t(k, v, ord) ORDER BY ord) AS u
-- [3] → 2 rows
SELECT wing_journal_id, dorm_wing_id, is_public, entry
FROM rbac_wing.wing_journal
ORDER BY entry ASC
-- [4]
COMMIT

-- flush · 1 RTT
-- [1]
BEGIN READ ONLY
-- [2] → 3 rows
SELECT set_config(u.k, u.v, true) FROM (SELECT k, v, ord FROM unnest($1, $2) WITH ORDINALITY AS t(k, v, ord) ORDER BY ord) AS u
-- [3] → 1 row
SELECT wing_journal_note_id, wing_journal_id, note
FROM rbac_wing.wing_journal_note
ORDER BY note ASC
-- [4]
COMMIT

-- flush · 1 RTT · error 42501
-- [1]
BEGIN
-- [2]
SELECT set_config(u.k, u.v, true) FROM (SELECT k, v, ord FROM unnest($1, $2) WITH ORDINALITY AS t(k, v, ord) ORDER BY ord) AS u
-- [3]
INSERT INTO rbac_wing.wing_journal (dorm_wing_id, is_public, entry)
VALUES ($1, $2, $3)
-- [4]
COMMIT

-- flush · 1 RTT
-- [1]
BEGIN READ ONLY
-- [2] → 1 row
SELECT set_config(u.k, u.v, true) FROM (SELECT k, v, ord FROM unnest($1, $2) WITH ORDINALITY AS t(k, v, ord) ORDER BY ord) AS u
-- [3] → 1 row
SELECT count(*) FILTER (WHERE is_public OR EXISTS (
  SELECT 1
  FROM rbac_wing.wing_staff
  WHERE wing_staff.dorm_wing_id = wing_journal.dorm_wing_id AND wing_staff.staff_handle = nullif(current_setting($1, $2), $3)
)), count(*) FILTER (WHERE NOT (is_public OR EXISTS (
  SELECT 1
  FROM rbac_wing.wing_staff
  WHERE wing_staff.dorm_wing_id = wing_journal.dorm_wing_id AND wing_staff.staff_handle = nullif(current_setting($4, $5), $6)
)))
FROM rbac_wing.wing_journal

-- flush · 1 RTT
-- [1]
COMMIT

-- flush · 1 RTT
-- [1]
BEGIN READ ONLY
-- [2] → 2 rows
SELECT set_config(u.k, u.v, true) FROM (SELECT k, v, ord FROM unnest($1, $2) WITH ORDINALITY AS t(k, v, ord) ORDER BY ord) AS u
-- [3] → 2 rows
SELECT entry
FROM rbac_wing.wing_journal
ORDER BY entry ASC
-- [4] → 1 row
SELECT count(*), CURRENT_USER, CURRENT_ROLE, SESSION_USER, CURRENT_CATALOG
FROM rbac_wing.wing_journal
-- [5]
COMMIT

-- flush · 1 RTT
-- [1] → 1 row
SELECT oid, nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1)
-- [2] → 4 rows
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relkind, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity, pg_class.relispartition, pg_class.reloptions
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2)
-- [3] → 4 rows
SELECT extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC
-- [4]
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, managed_roles, before_snapshot_hash, after_snapshot_hash, snapshot_verified, locked_by, lease_expires_at, backend_pid, backend_start, started_at, finished_at, duration_ms, error_detail
FROM _pgdm.migration_record
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_record_id DESC
LIMIT $3

-- flush · 1 RTT
-- [1] → 1 row
SELECT set_config($1, current_setting($2), $3), set_config($4, $5, $6)
-- [2] → 12 rows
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
-- [3] → 1 row
SELECT pg_attrdef.adrelid, pg_attrdef.adnum, pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1)
-- [4] → 21 rows
SELECT pg_constraint.conrelid, pg_constraint.conname, pg_constraint.contype, pg_constraint.conkey, pg_constraint.confrelid, pg_constraint.confkey, pg_constraint.convalidated, pg_constraint.conenforced, pg_constraint.condeferrable, pg_constraint.condeferred, pg_constraint.conperiod, pg_get_constraintdef(pg_constraint.oid, $1), ref_ns.nspname AS ref_schema, ref_cls.relname AS ref_table
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
LEFT JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
WHERE pg_namespace.nspname = ANY($2) AND pg_constraint.conparentid = $3
-- [5] → 9 rows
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
-- [7] → 3 rows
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
-- [11] → 2 rows
SELECT rolname
FROM pg_catalog.pg_roles
WHERE rolname = ANY($1)
ORDER BY rolname ASC
-- [12]
SELECT r_parent.rolname AS parent_role, r_member.rolname AS member_role
FROM pg_catalog.pg_auth_members
JOIN pg_catalog.pg_roles AS r_parent ON pg_auth_members.roleid = r_parent.oid
JOIN pg_catalog.pg_roles AS r_member ON pg_auth_members.member = r_member.oid
WHERE r_parent.rolname = ANY($1) AND r_member.rolname = ANY($2)
-- [13] → 1 row
SELECT nspname, cast(nspacl AS TEXT[])
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1)
-- [14] → 8 rows
SELECT pg_namespace.nspname, pg_class.relname, pg_class.relkind, cast(pg_class.relacl AS TEXT[])
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2)
-- [15]
SELECT pg_namespace.nspname, pg_class.relname, pg_attribute.attname, cast(pg_attribute.attacl AS TEXT[])
FROM pg_catalog.pg_attribute
JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_attribute.attnum > $3 AND pg_attribute.attisdropped = $4 AND pg_attribute.attacl IS NOT NULL
-- [16] → 2 rows
SELECT pg_namespace.nspname, pg_default_acl.defaclobjtype, cast(pg_default_acl.defaclacl AS TEXT[])
FROM pg_catalog.pg_default_acl
JOIN pg_catalog.pg_namespace ON pg_default_acl.defaclnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1)
-- [17] → 11 rows
SELECT src_ns.nspname, src_cls.relname, pg_constraint.conname, ref_ns.nspname, ref_cls.relname
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class AS src_cls ON pg_constraint.conrelid = src_cls.oid
JOIN pg_catalog.pg_namespace AS src_ns ON src_cls.relnamespace = src_ns.oid
JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
WHERE pg_constraint.conparentid = $1

-- flush · 1 RTT
-- [1]
BEGIN
-- [2]
CREATE TEMP TABLE wing_journal (
  wing_journal_id BIGINT,
  dorm_wing_id BIGINT,
  is_public BOOLEAN DEFAULT false,
  entry TEXT
) ON COMMIT DROP
-- [3]
CREATE POLICY wing_read ON pg_temp.wing_journal FOR SELECT TO PUBLIC USING (is_public OR EXISTS (
  SELECT wing_staff.wing_staff_id
  FROM rbac_wing.wing_staff
  WHERE wing_staff.dorm_wing_id = wing_journal.dorm_wing_id AND wing_staff.staff_handle = nullif(current_setting('app.staff_handle', TRUE), '')
))
-- [4]
CREATE POLICY wing_write ON pg_temp.wing_journal FOR INSERT TO PUBLIC WITH CHECK (dorm_wing_id = (SELECT cast(nullif(current_setting('app.wing_id', TRUE), '') AS BIGINT)))
-- [5]
CREATE TEMP TABLE wing_journal_note (
  wing_journal_note_id BIGINT,
  wing_journal_id BIGINT,
  note TEXT
) ON COMMIT DROP
-- [6]
CREATE POLICY note_read ON pg_temp.wing_journal_note FOR SELECT TO PUBLIC USING (EXISTS (SELECT 1 FROM rbac_wing.wing_journal WHERE wing_journal.wing_journal_id = wing_journal_note.wing_journal_id AND ((is_public OR EXISTS (
  SELECT wing_staff.wing_staff_id
  FROM rbac_wing.wing_staff
  WHERE wing_staff.dorm_wing_id = wing_journal.dorm_wing_id AND wing_staff.staff_handle = nullif(current_setting('app.staff_handle', TRUE), '')
)))))
-- [7] → 1 row
SELECT set_config($1, current_setting($2), $3), set_config($4, $5, $6)
-- [8] → 7 rows
SELECT pg_class.relname, pg_attribute.attnum, pg_attribute.attname, pg_attribute.attgenerated
FROM pg_catalog.pg_attribute
JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
WHERE pg_class.relpersistence = $1 AND pg_class.relname = ANY($2) AND pg_attribute.attnum > $3
-- [9] → 1 row
SELECT pg_class.relname, pg_attrdef.adnum, pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
WHERE pg_class.relpersistence = $1 AND pg_class.relname = ANY($2)
-- [10]
SELECT pg_class.relname, pg_constraint.conname, pg_get_constraintdef(pg_constraint.oid, $1)
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
WHERE pg_class.relpersistence = $2 AND pg_class.relname = ANY($3)
-- [11]
SELECT tbl_rel.relname AS tbl_relname, idx_rel.relname AS idx_relname, pg_index.indisunique, pg_index.indnullsnotdistinct, idx_rel.reloptions, pg_get_indexdef(pg_index.indexrelid)
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS tbl_rel ON pg_index.indrelid = tbl_rel.oid
JOIN pg_catalog.pg_class AS idx_rel ON pg_index.indexrelid = idx_rel.oid
WHERE tbl_rel.relpersistence = $1 AND tbl_rel.relname = ANY($2)
-- [12] → 3 rows
SELECT pg_class.relname, pg_policy.polname, pg_get_expr(pg_policy.polqual, pg_policy.polrelid), pg_get_expr(pg_policy.polwithcheck, pg_policy.polrelid)
FROM pg_catalog.pg_policy
JOIN pg_catalog.pg_class ON pg_policy.polrelid = pg_class.oid
WHERE pg_class.relpersistence = $1 AND pg_class.relname = ANY($2)
-- [13] → 1 row
SELECT set_config($1, current_setting($2), $3)
-- [14]
COMMIT
