-- pgdorm wire transcript · example `extensions_and_jsonb`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 22

-- flush 1 · 1 RTT
-- [1] → 2 rows
SELECT guest_preference_id, guest_handle, bio, is_active, prefs
FROM ext_jsonb.guest_preference
WHERE is_active AND prefs @> $1 AND prefs ? $2
ORDER BY guest_handle ASC

-- flush 2 · 1 RTT
-- [1] → 1 row
SELECT guest_handle
FROM ext_jsonb.guest_preference
WHERE prefs ?& $1 AND prefs ->> $2 = $3

-- flush 3 · 1 RTT
-- [1] → 1 row
SELECT guest_handle, ts_headline(cast($1 AS REGCONFIG), bio, plainto_tsquery(cast($2 AS REGCONFIG), $3)) AS snippet
FROM ext_jsonb.guest_preference
WHERE bio %> $4
ORDER BY bio <-> $5 ASC

-- flush 4 · 1 RTT
-- [1] → 3 rows
SELECT gs.gs
FROM generate_series($1, $2) AS gs

-- flush 5 · 1 RTT
-- [1] → 2 rows
SELECT tag.tag
FROM unnest($1) AS tag

-- flush 6 · 1 RTT · error 23P01
-- [1]
INSERT INTO ext_jsonb.cabana_hold (cabana_code, during, confirmed)
VALUES ($1, $2, $3)

-- flush 7 · 1 RTT · error 23503
-- [1]
INSERT INTO ext_jsonb.cabana_hold (cabana_code, during, confirmed)
VALUES ($1, $2, $3)

-- flush 8 · 1 RTT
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

-- flush 9 · 1 RTT
-- [1] → 20 rows
SELECT pg_attribute.attrelid, pg_attribute.attnum, pg_attribute.attname, pg_catalog.format_type(pg_attribute.atttypid, pg_attribute.atttypmod), pg_attribute.attnotnull, pg_attribute.attidentity, pg_attribute.attgenerated, pg_attribute.atttypid, pg_attribute.attndims, pg_namespace.nspname, pg_collation.collname, coll_ns.nspname
FROM pg_catalog.pg_attribute
LEFT JOIN pg_catalog.pg_type ON pg_attribute.atttypid = pg_type.oid
LEFT JOIN pg_catalog.pg_namespace ON pg_type.typnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_collation ON pg_attribute.attcollation = pg_collation.oid
LEFT JOIN pg_catalog.pg_namespace AS coll_ns ON pg_collation.collnamespace = coll_ns.oid
WHERE pg_attribute.attrelid = ANY($1) AND pg_attribute.attnum > $2 AND pg_attribute.attisdropped = $3
ORDER BY pg_attribute.attrelid ASC, pg_attribute.attnum ASC
-- [2] → 4 rows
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
-- [7]
SELECT objoid, objsubid, description
FROM pg_catalog.pg_description
WHERE classoid = $1 AND objoid = ANY($2)

-- flush 10 · 1 RTT
-- [1]
COMMIT

-- flush 11 · 1 RTT
-- [1]
BEGIN ISOLATION LEVEL SERIALIZABLE
-- [2] → 1 row
SELECT count(*)
FROM ext_jsonb.guest_preference
WHERE is_active

-- flush 12 · 1 RTT
-- [1]
COMMIT

-- flush 13 · 1 RTT
-- [1] → 1 row
SELECT legacy_customer_id, email
FROM ext_legacy.legacy_customer
ORDER BY legacy_customer_id ASC

-- flush 14 · 1 RTT
-- [1] → 1 row
INSERT INTO ext_jsonb.external_order (order_uuid, legacy_customer_id, origin_code, delta_cents, notes)
VALUES ($1, $2, $3, $4, $5)
RETURNING external_order_id, order_uuid, legacy_customer_id, origin_code, delta_cents, notes

-- flush 15 · 1 RTT
-- [1] → 1 row
SELECT legacy_customer.email, -external_order.delta_cents
FROM ext_jsonb.external_order
JOIN ext_legacy.legacy_customer USING (legacy_customer_id)
WHERE external_order.order_uuid = $1

-- flush 16 · 1 RTT
-- [1] → 1 row
INSERT INTO ext_jsonb.external_order (order_uuid, legacy_customer_id, origin_code, delta_cents, notes)
VALUES ($1, $2, $3, $4, $5)
ON CONFLICT (order_uuid) DO UPDATE SET
  delta_cents = EXCLUDED.delta_cents,
  notes = EXCLUDED.notes
RETURNING external_order_id, order_uuid, legacy_customer_id, origin_code, delta_cents, notes

-- flush 17 · 1 RTT
-- [1]
BEGIN
-- [2]
CREATE TEMP TABLE IF NOT EXISTS stage_node_root (
  node_id BIGINT NOT NULL,
  root_id BIGINT NOT NULL,

  CONSTRAINT pk__stage_node_root__gjcnrg PRIMARY KEY (node_id)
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

-- flush 18 · 1 RTT
-- [1] → 2 affected
UPDATE pg_temp.stage_node_root
SET root_id = gp.root_id
FROM pg_temp.stage_node_root AS gp
WHERE stage_node_root.root_id = gp.node_id AND gp.root_id <> stage_node_root.root_id

-- flush 19 · 1 RTT
-- [1]
UPDATE pg_temp.stage_node_root
SET root_id = gp.root_id
FROM pg_temp.stage_node_root AS gp
WHERE stage_node_root.root_id = gp.node_id AND gp.root_id <> stage_node_root.root_id

-- flush 20 · 1 RTT
-- [1] → 1 row
SELECT count(*)
FROM pg_temp.stage_node_root

-- flush 21 · 1 RTT
-- [1] → 5 rows
SELECT node_id, root_id
FROM pg_temp.stage_node_root
ORDER BY node_id ASC

-- flush 22 · 1 RTT
-- [1]
COMMIT
