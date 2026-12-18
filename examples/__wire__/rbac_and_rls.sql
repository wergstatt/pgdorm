-- pgdorm wire transcript · example `rbac_and_rls`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 17

-- flush 1 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, true)
-- [3] → 1 row
SELECT set_config($1, $2, true)
-- [4] → 1 row
SELECT set_config($1, $2, true)
-- [5] → 1 row
INSERT INTO rbac_wing.wing_journal (dorm_wing_id, is_public, entry)
VALUES ($1, $2, $3)
RETURNING wing_journal_id, dorm_wing_id, is_public, entry
-- [6]
COMMIT

-- flush 2 · 1 RTT
-- [1]
BEGIN READ ONLY
-- [2] → 1 row
SELECT set_config($1, $2, true)
-- [3] → 1 row
SELECT set_config($1, $2, true)
-- [4] → 1 row
SELECT set_config($1, $2, true)
-- [5] → 2 rows
SELECT wing_journal_id, dorm_wing_id, is_public, entry
FROM rbac_wing.wing_journal
ORDER BY entry ASC
-- [6]
COMMIT

-- flush 3 · 1 RTT · error 42501
-- [1]
BEGIN
-- [2] → 1 row
SELECT set_config($1, $2, true)
-- [3] → 1 row
SELECT set_config($1, $2, true)
-- [4] → 1 row
SELECT set_config($1, $2, true)
-- [5]
INSERT INTO rbac_wing.wing_journal (dorm_wing_id, is_public, entry)
VALUES ($1, $2, $3)
-- [6]
COMMIT

-- flush 4 · 1 RTT
-- [1]
ROLLBACK

-- flush 5 · 1 RTT
-- [1]
BEGIN READ ONLY
-- [2] → 1 row
SELECT set_config($1, $2, true)
-- [3] → 1 row
SELECT bool_or((is_public OR EXISTS (
  SELECT 1
  FROM rbac_wing.wing_staff
  WHERE wing_staff.dorm_wing_id = wing_journal.dorm_wing_id AND wing_staff.staff_handle = current_setting($1, $2)
)) IS TRUE), bool_or((is_public OR EXISTS (
  SELECT 1
  FROM rbac_wing.wing_staff
  WHERE wing_staff.dorm_wing_id = wing_journal.dorm_wing_id AND wing_staff.staff_handle = current_setting($3, $4)
)) IS NOT TRUE)
FROM rbac_wing.wing_journal

-- flush 6 · 1 RTT
-- [1]
COMMIT

-- flush 7 · 1 RTT
-- [1]
BEGIN READ ONLY
-- [2] → 1 row
SELECT set_config($1, $2, true)
-- [3] → 1 row
SELECT set_config($1, $2, true)
-- [4] → 2 rows
SELECT entry
FROM rbac_wing.wing_journal
ORDER BY entry ASC
-- [5] → 1 row
SELECT count(*)
FROM rbac_wing.wing_journal
-- [6]
COMMIT

-- flush 8 · 1 RTT
-- [1] → 1 row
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
-- [3] → 348 rows
SELECT objid, refobjid
FROM pg_catalog.pg_depend
WHERE deptype = $1
-- [4] → 4 rows
SELECT oid, extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC

-- flush 9 · 1 RTT
-- [1] → 9 rows
SELECT attrelid, attnum, attname, pg_catalog.format_type(atttypid, atttypmod), attnotnull, attidentity, attgenerated, atttypid, attndims
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC
-- [2] → 1 row
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1)
-- [3] → 16 rows
SELECT conrelid, conname, contype, convalidated, conkey, confrelid, confkey, confdeltype, confdelsetcols, conindid, pg_catalog.pg_get_constraintdef(oid), condeferrable, condeferred, conenforced, conperiod
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC
-- [4] → 4 rows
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
-- [6] → 192 rows
SELECT pg_type.oid, pg_namespace.nspname
FROM pg_catalog.pg_type
JOIN pg_catalog.pg_namespace ON pg_type.typnamespace = pg_namespace.oid
WHERE pg_namespace.nspname <> $1
-- [7] → 2 rows
SELECT polrelid, polname, polcmd, polpermissive, pg_catalog.pg_get_expr(polqual, polrelid), pg_catalog.pg_get_expr(polwithcheck, polrelid), cast(polroles AS BIGINT[])
FROM pg_catalog.pg_policy
WHERE polrelid = ANY($1)
ORDER BY polname ASC
-- [8]
SELECT objoid, objsubid, description
FROM pg_catalog.pg_description
WHERE classoid = $1 AND objoid = ANY($2)

-- flush 10 · 1 RTT
-- [1] → 2 rows
SELECT oid, rolname
FROM pg_catalog.pg_roles
WHERE oid = ANY($1)

-- flush 11 · 1 RTT
-- [1] → 2 rows
SELECT rolname
FROM pg_catalog.pg_roles
WHERE rolname = ANY($1)
ORDER BY rolname ASC
-- [2] → 2 rows
SELECT pg_roles.rolname, pg_namespace.nspname, pg_catalog.has_schema_privilege(pg_roles.oid, pg_namespace.oid, $1), pg_catalog.has_schema_privilege(pg_roles.oid, pg_namespace.oid, $2)
FROM pg_catalog.pg_roles
CROSS JOIN pg_catalog.pg_namespace
WHERE pg_roles.rolname = ANY($3) AND pg_namespace.nspname = ANY($4)
-- [3] → 6 rows
SELECT pg_roles.rolname, pg_namespace.nspname, pg_class.relname, pg_catalog.has_table_privilege(pg_roles.oid, pg_class.oid, $1), pg_catalog.has_table_privilege(pg_roles.oid, pg_class.oid, $2), pg_catalog.has_table_privilege(pg_roles.oid, pg_class.oid, $3), pg_catalog.has_table_privilege(pg_roles.oid, pg_class.oid, $4), pg_catalog.has_table_privilege(pg_roles.oid, pg_class.oid, $5), pg_catalog.has_table_privilege(pg_roles.oid, pg_class.oid, $6), pg_catalog.has_table_privilege(pg_roles.oid, pg_class.oid, $7)
FROM pg_catalog.pg_roles
CROSS JOIN pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_roles.rolname = ANY($8) AND pg_class.oid = ANY($9)
-- [4] → 6 rows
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

-- flush 12 · 1 RTT
-- [1] → 3 rows
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2)

-- flush 13 · 1 RTT
-- [1] → 2 rows
SELECT conname, conrelid, confrelid
FROM pg_catalog.pg_constraint
WHERE contype = $1 AND conparentid = $2 AND (conrelid = ANY($3) OR confrelid = ANY($4))
ORDER BY conname ASC

-- flush 14 · 1 RTT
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

-- flush 15 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
SELECT nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1)
-- [3] → 3 rows
SELECT pg_namespace.nspname, pg_class.relname
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2)

-- flush 16 · 1 RTT
-- [1]
CREATE TEMP TABLE wing_journal (
  wing_journal_id BIGINT NOT NULL,
  dorm_wing_id BIGINT NOT NULL,
  is_public BOOLEAN NOT NULL,
  entry TEXT NOT NULL
) ON COMMIT DROP
-- [2]
CREATE POLICY wing_read ON pg_temp.wing_journal FOR SELECT USING (is_public OR EXISTS ( SELECT 1 FROM rbac_wing.wing_staff WHERE wing_staff.dorm_wing_id = wing_journal.dorm_wing_id AND wing_staff.staff_handle = current_setting('app.staff_handle', TRUE) ))
-- [3]
CREATE POLICY wing_write ON pg_temp.wing_journal FOR INSERT WITH CHECK (dorm_wing_id = cast(current_setting('app.wing_id', TRUE) AS BIGINT))
-- [4] → 2 rows
SELECT pg_policy.polname, pg_catalog.pg_get_expr(pg_policy.polqual, pg_policy.polrelid), pg_catalog.pg_get_expr(pg_policy.polwithcheck, pg_policy.polrelid)
FROM pg_catalog.pg_policy
JOIN pg_catalog.pg_class ON pg_policy.polrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema()
-- [5]
DROP TABLE IF EXISTS pg_temp.wing_journal

-- flush 17 · 1 RTT
-- [1]
ROLLBACK
