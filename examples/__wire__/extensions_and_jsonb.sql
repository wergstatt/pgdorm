-- pgdorm wire transcript · example `extensions_and_jsonb`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 22

-- flush · 1 RTT
-- [1] → 2 rows
SELECT guest_preference_id, guest_handle, bio, is_active, prefs_version, quiet_hours, prefs
FROM ext_jsonb.guest_preference
WHERE is_active AND quiet_hours
ORDER BY guest_handle ASC

-- flush · 1 RTT
-- [1] → 1 row
SELECT guest_preference_id, guest_handle, bio, is_active, prefs_version, quiet_hours, prefs
FROM ext_jsonb.guest_preference
WHERE prefs_version = $1
ORDER BY guest_handle ASC

-- flush · 1 RTT
-- [1] → 1 row
SELECT guest_handle, ts_headline(cast($1 AS REGCONFIG), bio, plainto_tsquery(cast($2 AS REGCONFIG), $3)) AS snippet
FROM ext_jsonb.guest_preference
WHERE bio %> $4
ORDER BY bio <-> $5 ASC

-- flush · 1 RTT
-- [1] → 3 rows
SELECT gs.gs
FROM generate_series($1, $2) AS gs

-- flush · 1 RTT
-- [1] → 2 rows
SELECT tag.tag
FROM unnest($1) AS tag

-- flush · 1 RTT · error 23P01
-- [1]
INSERT INTO ext_jsonb.cabana_hold (cabana_code, during, confirmed)
VALUES ($1, $2, $3)

-- flush · 1 RTT · error 23503
-- [1]
INSERT INTO ext_jsonb.cabana_hold (cabana_code, during, confirmed)
VALUES ($1, $2, $3)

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

-- flush · 1 RTT
-- [1] → 1 row
SELECT set_config($1, current_setting($2), $3), set_config($4, $5, $6)
-- [2] → 22 rows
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
-- [4] → 29 rows
SELECT pg_constraint.conrelid, pg_constraint.conname, pg_constraint.contype, pg_constraint.conkey, pg_constraint.confrelid, pg_constraint.confkey, pg_constraint.convalidated, pg_constraint.conenforced, pg_constraint.condeferrable, pg_constraint.condeferred, pg_constraint.conperiod, pg_get_constraintdef(pg_constraint.oid, $1), ref_ns.nspname AS ref_schema, ref_cls.relname AS ref_table
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
LEFT JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
WHERE pg_namespace.nspname = ANY($2) AND pg_constraint.conparentid = $3
-- [5] → 12 rows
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
COMMIT

-- flush · 1 RTT
-- [1]
BEGIN ISOLATION LEVEL SERIALIZABLE
-- [2] → 1 row
SELECT count(*)
FROM ext_jsonb.guest_preference
WHERE is_active

-- flush · 1 RTT
-- [1]
COMMIT

-- flush · 1 RTT
-- [1] → 1 row
SELECT legacy_customer_id, email
FROM ext_legacy.legacy_customer
ORDER BY legacy_customer_id ASC

-- flush · 1 RTT
-- [1] → 1 row
INSERT INTO ext_jsonb.external_order (order_uuid, legacy_customer_id, origin_code, delta_cents, notes)
VALUES ($1, $2, $3, $4, $5)
RETURNING external_order_id, order_uuid, legacy_customer_id, origin_code, delta_cents, notes

-- flush · 1 RTT
-- [1] → 1 row
SELECT legacy_customer.email, -external_order.delta_cents
FROM ext_jsonb.external_order
JOIN ext_legacy.legacy_customer USING (legacy_customer_id)
WHERE external_order.order_uuid = $1

-- flush · 1 RTT
-- [1] → 1 row
INSERT INTO ext_jsonb.external_order (order_uuid, legacy_customer_id, origin_code, delta_cents, notes)
VALUES ($1, $2, $3, $4, $5)
ON CONFLICT (order_uuid) DO UPDATE SET
  delta_cents = EXCLUDED.delta_cents,
  notes = EXCLUDED.notes
RETURNING external_order_id, order_uuid, legacy_customer_id, origin_code, delta_cents, notes

-- flush · 1 RTT
-- [1]
BEGIN
-- [2]
CREATE TEMP TABLE IF NOT EXISTS stage_node_root (
  node_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  root_id BIGINT NOT NULL,

  CONSTRAINT pk__stage_node_root__node_id__vihmcy PRIMARY KEY (node_id)
) ON COMMIT DROP
-- [3] → 5 affected
INSERT INTO pg_temp.stage_node_root (node_id, root_id)
SELECT u.c0, u.c1
FROM unnest($1, $2) WITH ORDINALITY AS u(c0, c1, ord)
ORDER BY u.ord
-- [4] → 3 affected
UPDATE pg_temp.stage_node_root
SET root_id = gp.root_id
FROM pg_temp.stage_node_root AS gp
WHERE stage_node_root.root_id = gp.node_id AND gp.root_id <> stage_node_root.root_id

-- flush · 1 RTT
-- [1] → 2 affected
UPDATE pg_temp.stage_node_root
SET root_id = gp.root_id
FROM pg_temp.stage_node_root AS gp
WHERE stage_node_root.root_id = gp.node_id AND gp.root_id <> stage_node_root.root_id

-- flush · 1 RTT
-- [1]
UPDATE pg_temp.stage_node_root
SET root_id = gp.root_id
FROM pg_temp.stage_node_root AS gp
WHERE stage_node_root.root_id = gp.node_id AND gp.root_id <> stage_node_root.root_id

-- flush · 1 RTT
-- [1] → 1 row
SELECT count(*)
FROM pg_temp.stage_node_root

-- flush · 1 RTT
-- [1] → 5 rows
SELECT node_id, root_id
FROM pg_temp.stage_node_root
ORDER BY node_id ASC

-- flush · 1 RTT
-- [1]
COMMIT
