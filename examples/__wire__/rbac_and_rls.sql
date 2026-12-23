-- pgdorm wire transcript · example `rbac_and_rls`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 16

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
ROLLBACK

-- flush · 1 RTT
-- [1]
BEGIN READ ONLY
-- [2] → 1 row
SELECT set_config($1, $2, true)
-- [3] → 1 row
SELECT bool_or((is_public OR EXISTS (
  SELECT 1
  FROM rbac_wing.wing_staff
  WHERE wing_staff.dorm_wing_id = wing_journal.dorm_wing_id AND wing_staff.staff_handle = nullif(current_setting($1, $2), $3)
)) IS TRUE), bool_or((is_public OR EXISTS (
  SELECT 1
  FROM rbac_wing.wing_staff
  WHERE wing_staff.dorm_wing_id = wing_journal.dorm_wing_id AND wing_staff.staff_handle = nullif(current_setting($4, $5), $6)
)) IS NOT TRUE)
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
SELECT nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1)
ORDER BY nspname ASC
-- [2] → 4 rows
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
-- [1] → 12 rows
SELECT pg_attribute.attrelid, pg_attribute.attnum, pg_attribute.attname, pg_catalog.format_type(pg_attribute.atttypid, pg_attribute.atttypmod), pg_attribute.attnotnull, pg_attribute.attidentity, pg_attribute.attgenerated, pg_attribute.atttypid, pg_attribute.attndims, pg_namespace.nspname, pg_collation.collname, coll_ns.nspname
FROM pg_catalog.pg_attribute
LEFT JOIN pg_catalog.pg_type ON pg_attribute.atttypid = pg_type.oid
LEFT JOIN pg_catalog.pg_namespace ON pg_type.typnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_collation ON pg_attribute.attcollation = pg_collation.oid
LEFT JOIN pg_catalog.pg_namespace AS coll_ns ON pg_collation.collnamespace = coll_ns.oid
WHERE pg_attribute.attrelid = ANY($1) AND pg_attribute.attnum > $2 AND pg_attribute.attisdropped = $3
ORDER BY pg_attribute.attrelid ASC, pg_attribute.attnum ASC
-- [2] → 1 row
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 21 rows
SELECT conrelid, conname, contype, convalidated, conkey, confrelid, confkey, confdeltype, confdelsetcols, conindid, pg_catalog.pg_get_constraintdef(oid), condeferrable, condeferred, conenforced, conperiod
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 5 rows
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
-- [6] → 3 rows
SELECT polrelid, polname, polcmd, polpermissive, pg_catalog.pg_get_expr(polqual, polrelid), pg_catalog.pg_get_expr(polwithcheck, polrelid), cast(polroles AS BIGINT[])
FROM pg_catalog.pg_policy
WHERE polrelid = ANY($1)
ORDER BY polname ASC
-- [7]
SELECT objoid, objsubid, description
FROM pg_catalog.pg_description
WHERE classoid = $1 AND objoid = ANY($2)

-- flush · 1 RTT
-- [1] → 2 rows
SELECT oid, rolname
FROM pg_catalog.pg_roles
WHERE oid = ANY($1)

-- flush · 1 RTT
-- [1] → 2 rows
SELECT rolname
FROM pg_catalog.pg_roles
WHERE rolname = ANY($1)
ORDER BY rolname ASC
-- [2] → 1 row
SELECT nspname, cast(nspacl AS TEXT[])
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1)
-- [3] → 8 rows
SELECT pg_roles.rolname, pg_namespace.nspname, pg_class.relname, pg_catalog.has_table_privilege(pg_roles.oid, pg_class.oid, $1), pg_catalog.has_table_privilege(pg_roles.oid, pg_class.oid, $2), pg_catalog.has_table_privilege(pg_roles.oid, pg_class.oid, $3), pg_catalog.has_table_privilege(pg_roles.oid, pg_class.oid, $4), pg_catalog.has_table_privilege(pg_roles.oid, pg_class.oid, $5), pg_catalog.has_table_privilege(pg_roles.oid, pg_class.oid, $6), pg_catalog.has_table_privilege(pg_roles.oid, pg_class.oid, $7)
FROM pg_catalog.pg_roles
CROSS JOIN pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_roles.rolname = ANY($8) AND pg_class.oid = ANY($9)
-- [4] → 8 rows
SELECT pg_roles.rolname, pg_namespace.nspname, pg_class.relname, pg_catalog.has_sequence_privilege(pg_roles.oid, pg_class.oid, $1), pg_catalog.has_sequence_privilege(pg_roles.oid, pg_class.oid, $2), pg_catalog.has_sequence_privilege(pg_roles.oid, pg_class.oid, $3)
FROM pg_catalog.pg_roles
CROSS JOIN pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_roles.rolname = ANY($4) AND pg_namespace.nspname = ANY($5) AND pg_class.relkind = $6
-- [5] → 2 rows
SELECT pg_namespace.nspname, pg_default_acl.defaclobjtype, cast(pg_default_acl.defaclacl AS TEXT[])
FROM pg_catalog.pg_default_acl
JOIN pg_catalog.pg_namespace ON pg_default_acl.defaclnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1)

-- flush · 1 RTT
-- [1]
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
BEGIN
-- [2]
CREATE TEMP TABLE _pgdorm_canon_0 (
  wing_journal_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dorm_wing_id BIGINT NOT NULL,
  is_public BOOLEAN NOT NULL DEFAULT false,
  entry TEXT NOT NULL
) ON COMMIT DROP
-- [3] → 4 rows
SELECT pg_class.relname, pg_attribute.attnum, pg_attribute.attname
FROM pg_catalog.pg_attribute
JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1) AND pg_attribute.attnum > $2
-- [4] → 1 row
SELECT pg_class.relname, pg_attrdef.adnum, pg_catalog.pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1)
-- [5]
SELECT pg_class.relname, pg_constraint.conname, pg_catalog.pg_get_constraintdef(pg_constraint.oid)
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1) AND pg_constraint.contype = $2
-- [6]
COMMIT

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT pg_advisory_xact_lock(hashtext($1))
-- [3]
CREATE TEMP TABLE wing_journal (
  wing_journal_id BIGINT NOT NULL,
  dorm_wing_id BIGINT NOT NULL,
  is_public BOOLEAN NOT NULL,
  entry TEXT NOT NULL
) ON COMMIT DROP
-- [4]
CREATE POLICY wing_read ON pg_temp.wing_journal FOR SELECT USING (is_public OR EXISTS ( SELECT 1 FROM rbac_wing.wing_staff WHERE wing_staff.dorm_wing_id = wing_journal.dorm_wing_id AND wing_staff.staff_handle = nullif(current_setting('app.staff_handle', TRUE), '') ))
-- [5]
CREATE POLICY wing_write ON pg_temp.wing_journal FOR INSERT WITH CHECK (dorm_wing_id = cast(nullif(current_setting('app.wing_id', TRUE), '') AS BIGINT))
-- [6] → 2 rows
SELECT pg_policy.polname, pg_catalog.pg_get_expr(pg_policy.polqual, pg_policy.polrelid), pg_catalog.pg_get_expr(pg_policy.polwithcheck, pg_policy.polrelid)
FROM pg_catalog.pg_policy
JOIN pg_catalog.pg_class ON pg_policy.polrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema()
-- [7]
DROP TABLE IF EXISTS pg_temp.wing_journal
-- [8]
CREATE TEMP TABLE wing_journal_note (
  wing_journal_note_id BIGINT NOT NULL,
  wing_journal_id BIGINT NOT NULL,
  note TEXT NOT NULL
) ON COMMIT DROP
-- [9]
CREATE POLICY note_read ON pg_temp.wing_journal_note FOR SELECT USING (EXISTS ( SELECT 1 FROM rbac_wing.wing_journal WHERE wing_journal.wing_journal_id = wing_journal_note.wing_journal_id AND (wing_journal.is_public OR EXISTS ( SELECT 1 FROM rbac_wing.wing_staff WHERE wing_staff.dorm_wing_id = wing_journal.dorm_wing_id AND wing_staff.staff_handle = nullif(current_setting('app.staff_handle', TRUE), '') )) ))
-- [10] → 1 row
SELECT pg_policy.polname, pg_catalog.pg_get_expr(pg_policy.polqual, pg_policy.polrelid), pg_catalog.pg_get_expr(pg_policy.polwithcheck, pg_policy.polrelid)
FROM pg_catalog.pg_policy
JOIN pg_catalog.pg_class ON pg_policy.polrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema()
-- [11]
DROP TABLE IF EXISTS pg_temp.wing_journal_note

-- flush · 1 RTT
-- [1]
ROLLBACK
