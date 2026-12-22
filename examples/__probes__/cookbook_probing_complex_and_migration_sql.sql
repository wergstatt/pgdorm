-- pgdorm coverage probes · example `cookbook_probing_complex_and_migration_sql`
-- Captured live from PostgreSQL by tests/docs/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/docs/test_examples.py --update-examples
-- summary: 129/160 branches (80.6%) · 33 queries · 11 branchless · 1 unprobeable · 0 probe errors

-- ══ query 1 · examples/cookbook_probing_complex_and_migration_sql.py:91 (probe_cte_aggregates_and_having) ══
-- coverage: 19/19 branches (100.0%) · 3 execs · timing: read_only
--
-- application SQL:
--   WITH dorm_stays AS (
--     SELECT dormitory_id, count(*) AS total_stays, count(*) FILTER (WHERE booking_status_type_id = $1) AS confirmed_stays
--     FROM desk.booking
--     WHERE reference_code <> $2
--     GROUP BY dormitory_id
--   )
--   SELECT dormitory.code, count(room.room_id), coalesce(dorm_stays.confirmed_stays, $3), CASE WHEN count(room.room_id) >= $4 THEN $5 WHEN count(room.room_id) >= $6 THEN $7 ELSE $8 END
--   FROM core.dormitory
--   LEFT JOIN ops.room USING (dormitory_id)
--   LEFT JOIN dorm_stays ON dormitory.dormitory_id = dorm_stays.dormitory_id
--   WHERE dormitory.country = ANY($9)
--   GROUP BY dormitory.dormitory_id, dormitory.code, dorm_stays.confirmed_stays
--   HAVING count(room.room_id) >= $10
--   ORDER BY dormitory.code ASC
--
-- branches (19 total):
--   [ 1] [HIT  3x] where_predicate:true       — reference_code <> $1
--   [ 2] [HIT  2x] where_predicate:false      — reference_code <> $1
--   [ 3] [HIT  3x] agg_filter_predicate:true  — booking_status_type_id = $1
--   [ 4] [HIT  2x] agg_filter_predicate:false — booking_status_type_id = $1
--   [ 5] [HIT  3x] join_match:matched         — LEFT JOIN room
--   [ 6] [HIT  2x] join_match:unmatched       — LEFT JOIN room
--   [ 7] [HIT  3x] join_match:matched         — LEFT JOIN dorm_stays
--   [ 8] [HIT  2x] join_match:unmatched       — LEFT JOIN dorm_stays
--   [ 9] [HIT  3x] join_predicate:true        — dormitory.dormitory_id = dorm_stays.dormitory_id
--   [10] [HIT  2x] join_predicate:false       — dormitory.dormitory_id = dorm_stays.dormitory_id
--   [11] [HIT  3x] where_predicate:true       — dormitory.country = ANY($1)
--   [12] [HIT  2x] where_predicate:false      — dormitory.country = ANY($1)
--   [13] [HIT  3x] coalesce_arg:arg[0]        — dorm_stays.confirmed_stays
--   [14] [HIT  1x] coalesce_arg:arg[1]        — $1
--   [15] [HIT  3x] case_arm:when[0]           — count(room.room_id) >= $1
--   [16] [HIT  1x] case_arm:when[1]           — count(room.room_id) >= $1
--   [17] [HIT  1x] case_arm:else              — ELSE $1
--   [18] [HIT  3x] having_predicate:true      — count(room.room_id) >= $1
--   [19] [HIT  1x] having_predicate:false     — count(room.room_id) >= $1
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
WITH dorm_stays AS (
  SELECT dormitory_id, count(*) AS total_stays, count(*) FILTER (WHERE booking_status_type_id = $1) AS confirmed_stays -- [ 1] HIT
  FROM desk.booking
  WHERE reference_code <> $2
  GROUP BY dormitory_id
),
_cov_p0 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (reference_code <> $2) IS TRUE) > 0, -- [ 2] HIT
    count(*) FILTER (WHERE (reference_code <> $2) IS FALSE) > 0, -- [ 3] HIT
    count(*) FILTER (WHERE CASE WHEN (reference_code <> $2) IS TRUE THEN (booking_status_type_id = $1) IS TRUE ELSE false END) > 0, -- [ 4] HIT
    count(*) FILTER (WHERE CASE WHEN (reference_code <> $2) IS TRUE THEN (booking_status_type_id = $1) IS FALSE ELSE false END) > 0 -- [ 5] HIT
  ] AS b
  FROM desk.booking
),
_cov_p1 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (dormitory.dormitory_id = dorm_stays.dormitory_id) IS TRUE) > 0, -- [ 6] HIT
    count(*) FILTER (WHERE (dormitory.dormitory_id = dorm_stays.dormitory_id) IS FALSE) > 0 -- [ 7] HIT
  ] AS b
  FROM core.dormitory
  LEFT JOIN ops.room USING (dormitory_id)
  CROSS JOIN dorm_stays
),
_cov_p2 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE room.room_id IS NOT NULL) > 0, -- [ 8] HIT
    count(*) FILTER (WHERE room.room_id IS NULL) > 0, -- [ 9] HIT
    count(*) FILTER (WHERE dorm_stays._cov_j1 IS NOT NULL) > 0, -- [10] HIT
    count(*) FILTER (WHERE dorm_stays._cov_j1 IS NULL) > 0, -- [11] HIT
    count(*) FILTER (WHERE (dormitory.country = ANY($3)) IS TRUE) > 0, -- [12] HIT
    count(*) FILTER (WHERE (dormitory.country = ANY($3)) IS FALSE) > 0 -- [13] HIT
  ] AS b
  FROM core.dormitory
  LEFT JOIN ops.room USING (dormitory_id)
  LEFT JOIN (SELECT true AS _cov_j1, * FROM dorm_stays) AS dorm_stays ON dormitory.dormitory_id = dorm_stays.dormitory_id
),
_cov_p3 AS (
  SELECT ARRAY[count(*) FILTER (WHERE _c0) > 0, count(*) FILTER (WHERE _c1) > 0, count(*) FILTER (WHERE _c2) > 0, count(*) FILTER (WHERE _c3) > 0, count(*) FILTER (WHERE _c4) > 0, count(*) FILTER (WHERE _c5) > 0, count(*) FILTER (WHERE _c6) > 0] AS b -- [14] HIT
  FROM (
    SELECT ((count(room.room_id) >= $4) IS TRUE) AS _c0, ((count(room.room_id) >= $4) IS FALSE) AS _c1, (CASE WHEN (count(room.room_id) >= $4) IS TRUE THEN (dorm_stays.confirmed_stays) IS NOT NULL ELSE false END) AS _c2, (CASE WHEN (count(room.room_id) >= $4) IS TRUE THEN CASE WHEN (dorm_stays.confirmed_stays) IS NULL THEN ($4) IS NOT NULL ELSE false END ELSE false END) AS _c3, (CASE WHEN (count(room.room_id) >= $4) IS TRUE THEN (count(room.room_id) >= $5) IS TRUE ELSE false END) AS _c4, (CASE WHEN (count(room.room_id) >= $4) IS TRUE THEN CASE WHEN (count(room.room_id) >= $5) IS NOT TRUE THEN (count(room.room_id) >= $6) IS TRUE ELSE false END ELSE false END) AS _c5, (CASE WHEN (count(room.room_id) >= $4) IS TRUE THEN CASE WHEN (count(room.room_id) >= $5) IS NOT TRUE THEN CASE WHEN (count(room.room_id) >= $6) IS NOT TRUE THEN true ELSE false END ELSE false END ELSE false END) AS _c6
    FROM core.dormitory
    LEFT JOIN ops.room USING (dormitory_id)
    LEFT JOIN dorm_stays ON dormitory.dormitory_id = dorm_stays.dormitory_id
    WHERE dormitory.country = ANY($3)
    GROUP BY dormitory.dormitory_id, dormitory.code, dorm_stays.confirmed_stays
  ) AS _cov_g
)
SELECT _cov_p0.b || _cov_p1.b || _cov_p2.b || _cov_p3.b
FROM _cov_p0, _cov_p1, _cov_p2, _cov_p3;

-- ══ query 2 · examples/cookbook_probing_complex_and_migration_sql.py:100 (probe_cte_aggregates_and_having) ══
-- coverage: 2/2 branches (100.0%) · 1 exec · timing: read_only
--
-- application SQL:
--   SELECT guest_id
--   FROM desk.guest
--   WHERE email = $1
--
-- branches (2 total):
--   [ 1] [HIT  1x] where_predicate:true  — email = $1
--   [ 2] [HIT  1x] where_predicate:false — email = $1
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (email = $1) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (email = $1) IS FALSE) > 0 -- [ 2] HIT
]
FROM desk.guest;

-- ══ query 3 · examples/cookbook_probing_complex_and_migration_sql.py:104 (probe_cte_aggregates_and_having) ══
-- coverage: 0/0 branches (100.0%) · 1 exec
--
-- application SQL:
--   INSERT INTO core.dormitory (region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on)
--   SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5, u.c6, u.c7, u.c8, u.c9
--   FROM unnest($1, $2, $3, $4, $5, $6, $7, $8, $9, $10) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, c6, c7, c8, c9, ord)
--   ORDER BY u.ord
--   RETURNING dormitory_id, region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 4 · examples/cookbook_probing_complex_and_migration_sql.py:139 (probe_cte_aggregates_and_having) ══
-- coverage: 0/0 branches (100.0%) · 1 exec
--
-- application SQL:
--   INSERT INTO ops.room (dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service)
--   VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 5 · examples/cookbook_probing_complex_and_migration_sql.py:151 (probe_cte_aggregates_and_having) ══
-- coverage: 0/0 branches (100.0%) · 1 exec
--
-- application SQL:
--   INSERT INTO desk.booking (dormitory_id, primary_guest_id, booking_status_type_id, booking_channel_type_id, stay, reference_code)
--   SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5
--   FROM unnest($1, $2, $3, $4, $5, $6) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, ord)
--   ORDER BY u.ord
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 6 · examples/cookbook_probing_complex_and_migration_sql.py:231 (probe_pipelined_merge_arms) [cookbook.merge_loyalty_feed] ══
-- coverage: 4/4 branches (100.0%) · 1 exec · timing: before_main
--
-- application SQL:
--   MERGE INTO desk.guest AS t
--   USING pg_temp.stage_guest_feed AS s
--   ON t.email = s.email
--   WHEN MATCHED THEN
--     UPDATE SET peanut_points = greatest(t.peanut_points, s.peanut_points)
--   WHEN NOT MATCHED THEN
--     INSERT (email, first_name, last_name, species_type_id, country, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in)
--     VALUES (s.email, s.first_name, s.last_name, s.species_type_id, s.country, s.loyalty_tier_type_id, s.peanut_points, s.reinforced_floor, s.extra_peanuts, s.mud_bath_access, s.pillow, s.marketing_opt_in)
--   RETURNING merge_action(), t.email
--   /* op:cookbook.merge_loyalty_feed */
--
-- branches (4 total):
--   [ 1] [HIT  1x] merge_arm:clause[0]:matched   — WHEN MATCHED
--   [ 2] [HIT  1x] greatest_least_arg:arg[0]     — guest.peanut_points
--   [ 3] [HIT  1x] greatest_least_arg:arg[1]     — stage_guest_feed.peanut_points
--   [ 4] [HIT  1x] merge_arm:clause[1]:unmatched — WHEN NOT MATCHED
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
WITH _cov_mgsrc_0 AS (
  SELECT * FROM pg_temp.stage_guest_feed AS _ms
),
_cov_p0 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE t.email IS NOT NULL) > 0, -- [ 1] HIT
    count(*) FILTER (WHERE CASE WHEN t.email IS NOT NULL THEN ((t.peanut_points) IS NOT NULL AND ((t.peanut_points) = (greatest(t.peanut_points, s.peanut_points))) IS TRUE) ELSE false END) > 0, -- [ 2] HIT
    count(*) FILTER (WHERE CASE WHEN t.email IS NOT NULL THEN ((s.peanut_points) IS NOT NULL AND ((s.peanut_points) = (greatest(t.peanut_points, s.peanut_points))) IS TRUE) ELSE false END) > 0, -- [ 3] HIT
    count(*) FILTER (WHERE NOT (t.email IS NOT NULL)) > 0 -- [ 4] HIT
  ] AS b
  FROM _cov_mgsrc_0 AS s
  LEFT JOIN desk.guest AS t ON t.email = s.email
)
SELECT _cov_p0.b
FROM _cov_p0;

-- ══ query 7 · examples/schema/ops.py:10 (Room) [schema_check:ops.room:ck__room__max_guests_between_1_and_8__pudrvr] ══
-- coverage: 1/2 branches (50.0%) · 1 exec
--
-- application SQL:
--   -- schema_check:ops.room:ck__room__max_guests_between_1_and_8__pudrvr
--
-- branches (2 total):
--   [ 1] [HIT  1x] where_predicate:passed   — max_guests BETWEEN 1 AND 8
--   [ 2] [MISS 0x] where_predicate:violated — max_guests BETWEEN 1 AND 8  (always passed)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 8 · examples/schema/ops.py:10 (Room) [schema_check:ops.room:ck__room__max_weight_kg_500__zbetsi] ══
-- coverage: 1/2 branches (50.0%) · 1 exec
--
-- application SQL:
--   -- schema_check:ops.room:ck__room__max_weight_kg_500__zbetsi
--
-- branches (2 total):
--   [ 1] [HIT  1x] where_predicate:passed   — max_weight_kg >= 500
--   [ 2] [MISS 0x] where_predicate:violated — max_weight_kg >= 500  (always passed)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 9 · python/pgdorm/migrate/_catalog/_ext_filter.py:136 (fetch_schemas_rels_and_exts) ══
-- coverage: 2/2 branches (100.0%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT nspname
--   FROM pg_catalog.pg_namespace
--   WHERE nspname = ANY($1)
--   ORDER BY nspname ASC
--
-- branches (2 total):
--   [ 1] [HIT  3x] where_predicate:true  — nspname = ANY($1)
--   [ 2] [HIT  3x] where_predicate:false — nspname = ANY($1)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (nspname = ANY($1)) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (nspname = ANY($1)) IS FALSE) > 0 -- [ 2] HIT
]
FROM pg_catalog.pg_namespace;

-- ══ query 10 · python/pgdorm/migrate/_catalog/_ext_filter.py:142 (fetch_schemas_rels_and_exts) ══
-- coverage: 9/10 branches (90.0%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity
--   FROM pg_catalog.pg_class
--   JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
--   WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
--   ORDER BY pg_namespace.nspname ASC, pg_class.relname ASC
--
-- branches (10 total):
--   [ 1] [HIT  3x] join_predicate:true       — pg_class.relnamespace = pg_namespace.oid
--   [ 2] [HIT  3x] join_predicate:false      — pg_class.relnamespace = pg_namespace.oid
--   [ 3] [HIT  3x] where_clause:kept         — pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
--   [ 4] [HIT  3x] where_clause:filtered_out — pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
--   [ 5] [HIT  3x] where_predicate:true      — pg_namespace.nspname = ANY($1)
--   [ 6] [HIT  3x] where_predicate:false     — pg_namespace.nspname = ANY($1)
--   [ 7] [HIT  3x] where_predicate:true      — pg_class.relkind = ANY($1)
--   [ 8] [HIT  3x] where_predicate:false     — pg_class.relkind = ANY($1)
--   [ 9] [HIT  3x] where_predicate:true      — pg_class.relispartition = $1
--   [10] [MISS 0x] where_predicate:false     — pg_class.relispartition = $1                                                                    (always true)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
WITH _cov_p0 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_class.relnamespace = pg_namespace.oid) IS TRUE) > 0, -- [ 1] HIT
    count(*) FILTER (WHERE (pg_class.relnamespace = pg_namespace.oid) IS FALSE) > 0 -- [ 2] HIT
  ] AS b
  FROM pg_catalog.pg_class
  CROSS JOIN pg_catalog.pg_namespace
),
_cov_p1 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3) IS TRUE) > 0, -- [ 3] HIT
    count(*) FILTER (WHERE (pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3) IS NOT TRUE) > 0, -- [ 4] HIT
    count(*) FILTER (WHERE (pg_namespace.nspname = ANY($1)) IS TRUE) > 0, -- [ 5] HIT
    count(*) FILTER (WHERE (pg_namespace.nspname = ANY($1)) IS FALSE) > 0, -- [ 6] HIT
    count(*) FILTER (WHERE CASE WHEN (pg_namespace.nspname = ANY($1)) IS NOT FALSE THEN (pg_class.relkind = ANY($2)) IS TRUE ELSE false END) > 0, -- [ 7] HIT
    count(*) FILTER (WHERE CASE WHEN (pg_namespace.nspname = ANY($1)) IS NOT FALSE THEN (pg_class.relkind = ANY($2)) IS FALSE ELSE false END) > 0, -- [ 8] HIT
    count(*) FILTER (WHERE CASE WHEN (pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2)) IS NOT FALSE THEN (pg_class.relispartition = $3) IS TRUE ELSE false END) > 0, -- [ 9] HIT
    count(*) FILTER (WHERE CASE WHEN (pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2)) IS NOT FALSE THEN (pg_class.relispartition = $3) IS FALSE ELSE false END) > 0 -- [10] MISS
  ] AS b
  FROM pg_catalog.pg_class
  JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
)
SELECT _cov_p0.b || _cov_p1.b
FROM _cov_p0, _cov_p1;

-- ══ query 11 · python/pgdorm/migrate/_catalog/_ext_filter.py:160 (fetch_schemas_rels_and_exts) ══
-- coverage: 6/6 branches (100.0%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT objid, refobjid
--   FROM pg_catalog.pg_depend
--   WHERE deptype = $1 AND classid = $2
--
-- branches (6 total):
--   [ 1] [HIT  3x] where_clause:kept         — deptype = $1 AND classid = $2
--   [ 2] [HIT  3x] where_clause:filtered_out — deptype = $1 AND classid = $2
--   [ 3] [HIT  3x] where_predicate:true      — deptype = $1
--   [ 4] [HIT  3x] where_predicate:false     — deptype = $1
--   [ 5] [HIT  3x] where_predicate:true      — classid = $1
--   [ 6] [HIT  3x] where_predicate:false     — classid = $1
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (deptype = $1 AND classid = $2) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (deptype = $1 AND classid = $2) IS NOT TRUE) > 0, -- [ 2] HIT
  count(*) FILTER (WHERE (deptype = $1) IS TRUE) > 0, -- [ 3] HIT
  count(*) FILTER (WHERE (deptype = $1) IS FALSE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE CASE WHEN (deptype = $1) IS NOT FALSE THEN (classid = $2) IS TRUE ELSE false END) > 0, -- [ 5] HIT
  count(*) FILTER (WHERE CASE WHEN (deptype = $1) IS NOT FALSE THEN (classid = $2) IS FALSE ELSE false END) > 0 -- [ 6] HIT
]
FROM pg_catalog.pg_depend;

-- ══ query 12 · python/pgdorm/migrate/_catalog/_ext_filter.py:165 (fetch_schemas_rels_and_exts) ══
-- coverage: 0/0 branches (100.0%) · 3 execs
--
-- application SQL:
--   SELECT oid, extname
--   FROM pg_catalog.pg_extension
--   ORDER BY extname ASC
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 13 · python/pgdorm/migrate/_catalog/_from_pg.py:111 (_introspect_target_schemas) ══
-- coverage: 22/26 branches (84.6%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT pg_attribute.attrelid, pg_attribute.attnum, pg_attribute.attname, pg_catalog.format_type(pg_attribute.atttypid, pg_attribute.atttypmod), pg_attribute.attnotnull, pg_attribute.attidentity, pg_attribute.attgenerated, pg_attribute.atttypid, pg_attribute.attndims, pg_namespace.nspname, pg_collation.collname, coll_ns.nspname
--   FROM pg_catalog.pg_attribute
--   LEFT JOIN pg_catalog.pg_type ON pg_attribute.atttypid = pg_type.oid
--   LEFT JOIN pg_catalog.pg_namespace ON pg_type.typnamespace = pg_namespace.oid
--   LEFT JOIN pg_catalog.pg_collation ON pg_attribute.attcollation = pg_collation.oid
--   LEFT JOIN pg_catalog.pg_namespace AS coll_ns ON pg_collation.collnamespace = coll_ns.oid
--   WHERE pg_attribute.attrelid = ANY($1) AND pg_attribute.attnum > $2 AND pg_attribute.attisdropped = $3
--   ORDER BY pg_attribute.attrelid ASC, pg_attribute.attnum ASC
--
-- branches (26 total):
--   [ 1] [HIT  3x] join_match:matched        — LEFT JOIN pg_type
--   [ 2] [MISS 0x] join_match:unmatched      — LEFT JOIN pg_type                                                                                (always matched)
--   [ 3] [HIT  3x] join_match:matched        — LEFT JOIN pg_namespace
--   [ 4] [MISS 0x] join_match:unmatched      — LEFT JOIN pg_namespace                                                                           (always matched)
--   [ 5] [HIT  3x] join_match:matched        — LEFT JOIN pg_collation
--   [ 6] [HIT  3x] join_match:unmatched      — LEFT JOIN pg_collation
--   [ 7] [HIT  3x] join_match:matched        — LEFT JOIN coll_ns
--   [ 8] [HIT  3x] join_match:unmatched      — LEFT JOIN coll_ns
--   [ 9] [HIT  3x] join_predicate:true       — pg_attribute.atttypid = pg_type.oid
--   [10] [HIT  3x] join_predicate:false      — pg_attribute.atttypid = pg_type.oid
--   [11] [HIT  3x] join_predicate:true       — pg_type.typnamespace = pg_namespace.oid
--   [12] [HIT  3x] join_predicate:false      — pg_type.typnamespace = pg_namespace.oid
--   [13] [MISS 0x] join_predicate:unknown    — pg_type.typnamespace = pg_namespace.oid
--   [14] [HIT  3x] join_predicate:true       — pg_attribute.attcollation = pg_collation.oid
--   [15] [HIT  3x] join_predicate:false      — pg_attribute.attcollation = pg_collation.oid
--   [16] [HIT  3x] join_predicate:true       — pg_collation.collnamespace = coll_ns.oid
--   [17] [HIT  3x] join_predicate:false      — pg_collation.collnamespace = coll_ns.oid
--   [18] [HIT  3x] join_predicate:unknown    — pg_collation.collnamespace = coll_ns.oid
--   [19] [HIT  3x] where_clause:kept         — pg_attribute.attrelid = ANY($1) AND pg_attribute.attnum > $2 AND pg_attribute.attisdropped = $3
--   [20] [HIT  3x] where_clause:filtered_out — pg_attribute.attrelid = ANY($1) AND pg_attribute.attnum > $2 AND pg_attribute.attisdropped = $3
--   [21] [HIT  3x] where_predicate:true      — pg_attribute.attrelid = ANY($1)
--   [22] [HIT  3x] where_predicate:false     — pg_attribute.attrelid = ANY($1)
--   [23] [HIT  3x] where_predicate:true      — pg_attribute.attnum > $1
--   [24] [HIT  3x] where_predicate:false     — pg_attribute.attnum > $1
--   [25] [HIT  3x] where_predicate:true      — pg_attribute.attisdropped = $1
--   [26] [MISS 0x] where_predicate:false     — pg_attribute.attisdropped = $1                                                                   (always true)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
WITH _cov_p0 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_attribute.atttypid = pg_type.oid) IS TRUE) > 0, -- [ 1] HIT
    count(*) FILTER (WHERE (pg_attribute.atttypid = pg_type.oid) IS FALSE) > 0 -- [ 2] MISS
  ] AS b
  FROM pg_catalog.pg_attribute
  CROSS JOIN pg_catalog.pg_type
),
_cov_p1 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_type.typnamespace = pg_namespace.oid) IS TRUE) > 0, -- [ 3] HIT
    count(*) FILTER (WHERE (pg_type.typnamespace = pg_namespace.oid) IS FALSE) > 0, -- [ 4] MISS
    count(*) FILTER (WHERE (pg_type.typnamespace = pg_namespace.oid) IS NULL) > 0 -- [ 5] HIT
  ] AS b
  FROM pg_catalog.pg_attribute
  LEFT JOIN pg_catalog.pg_type ON pg_attribute.atttypid = pg_type.oid
  CROSS JOIN pg_catalog.pg_namespace
),
_cov_p2 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_attribute.attcollation = pg_collation.oid) IS TRUE) > 0, -- [ 6] HIT
    count(*) FILTER (WHERE (pg_attribute.attcollation = pg_collation.oid) IS FALSE) > 0 -- [ 7] HIT
  ] AS b
  FROM pg_catalog.pg_attribute
  LEFT JOIN pg_catalog.pg_type ON pg_attribute.atttypid = pg_type.oid
  LEFT JOIN pg_catalog.pg_namespace ON pg_type.typnamespace = pg_namespace.oid
  CROSS JOIN pg_catalog.pg_collation
),
_cov_p3 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_collation.collnamespace = coll_ns.oid) IS TRUE) > 0, -- [ 8] HIT
    count(*) FILTER (WHERE (pg_collation.collnamespace = coll_ns.oid) IS FALSE) > 0, -- [ 9] HIT
    count(*) FILTER (WHERE (pg_collation.collnamespace = coll_ns.oid) IS NULL) > 0 -- [10] HIT
  ] AS b
  FROM pg_catalog.pg_attribute
  LEFT JOIN pg_catalog.pg_type ON pg_attribute.atttypid = pg_type.oid
  LEFT JOIN pg_catalog.pg_namespace ON pg_type.typnamespace = pg_namespace.oid
  LEFT JOIN pg_catalog.pg_collation ON pg_attribute.attcollation = pg_collation.oid
  CROSS JOIN pg_catalog.pg_namespace AS coll_ns
),
_cov_p4 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE pg_type.oid IS NOT NULL) > 0, -- [11] HIT
    count(*) FILTER (WHERE pg_type.oid IS NULL) > 0, -- [12] HIT
    count(*) FILTER (WHERE pg_namespace.oid IS NOT NULL) > 0, -- [13] MISS
    count(*) FILTER (WHERE pg_namespace.oid IS NULL) > 0, -- [14] HIT
    count(*) FILTER (WHERE pg_collation.oid IS NOT NULL) > 0, -- [15] HIT
    count(*) FILTER (WHERE pg_collation.oid IS NULL) > 0, -- [16] HIT
    count(*) FILTER (WHERE coll_ns.oid IS NOT NULL) > 0, -- [17] HIT
    count(*) FILTER (WHERE coll_ns.oid IS NULL) > 0, -- [18] HIT
    count(*) FILTER (WHERE (pg_attribute.attrelid = ANY($1) AND pg_attribute.attnum > $2 AND pg_attribute.attisdropped = $3) IS TRUE) > 0, -- [19] HIT
    count(*) FILTER (WHERE (pg_attribute.attrelid = ANY($1) AND pg_attribute.attnum > $2 AND pg_attribute.attisdropped = $3) IS NOT TRUE) > 0, -- [20] HIT
    count(*) FILTER (WHERE (pg_attribute.attrelid = ANY($1)) IS TRUE) > 0, -- [21] HIT
    count(*) FILTER (WHERE (pg_attribute.attrelid = ANY($1)) IS FALSE) > 0, -- [22] HIT
    count(*) FILTER (WHERE CASE WHEN (pg_attribute.attrelid = ANY($1)) IS NOT FALSE THEN (pg_attribute.attnum > $2) IS TRUE ELSE false END) > 0, -- [23] HIT
    count(*) FILTER (WHERE CASE WHEN (pg_attribute.attrelid = ANY($1)) IS NOT FALSE THEN (pg_attribute.attnum > $2) IS FALSE ELSE false END) > 0, -- [24] HIT
    count(*) FILTER (WHERE CASE WHEN (pg_attribute.attrelid = ANY($1) AND pg_attribute.attnum > $2) IS NOT FALSE THEN (pg_attribute.attisdropped = $3) IS TRUE ELSE false END) > 0, -- [25] HIT
    count(*) FILTER (WHERE CASE WHEN (pg_attribute.attrelid = ANY($1) AND pg_attribute.attnum > $2) IS NOT FALSE THEN (pg_attribute.attisdropped = $3) IS FALSE ELSE false END) > 0 -- [26] MISS
  ] AS b
  FROM pg_catalog.pg_attribute
  LEFT JOIN pg_catalog.pg_type ON pg_attribute.atttypid = pg_type.oid
  LEFT JOIN pg_catalog.pg_namespace ON pg_type.typnamespace = pg_namespace.oid
  LEFT JOIN pg_catalog.pg_collation ON pg_attribute.attcollation = pg_collation.oid
  LEFT JOIN pg_catalog.pg_namespace AS coll_ns ON pg_collation.collnamespace = coll_ns.oid
)
SELECT _cov_p0.b || _cov_p1.b || _cov_p2.b || _cov_p3.b || _cov_p4.b
FROM _cov_p0, _cov_p1, _cov_p2, _cov_p3, _cov_p4;

-- ══ query 14 · python/pgdorm/migrate/_catalog/_from_pg.py:138 (_introspect_target_schemas) ══
-- coverage: 2/2 branches (100.0%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
--   FROM pg_catalog.pg_attrdef
--   WHERE adrelid = ANY($1)
--
-- branches (2 total):
--   [ 1] [HIT  3x] where_predicate:true  — adrelid = ANY($1)
--   [ 2] [HIT  3x] where_predicate:false — adrelid = ANY($1)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (adrelid = ANY($1)) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (adrelid = ANY($1)) IS FALSE) > 0 -- [ 2] HIT
]
FROM pg_catalog.pg_attrdef;

-- ══ query 15 · python/pgdorm/migrate/_catalog/_from_pg.py:147 (_introspect_target_schemas) ══
-- coverage: 6/8 branches (75.0%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT conrelid, conname, contype, convalidated, conkey, confrelid, confkey, confdeltype, confdelsetcols, conindid, pg_catalog.pg_get_constraintdef(oid), condeferrable, condeferred, conenforced, conperiod
--   FROM pg_catalog.pg_constraint
--   WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
--   ORDER BY conname ASC
--
-- branches (8 total):
--   [ 1] [HIT  3x] where_clause:kept         — conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
--   [ 2] [HIT  3x] where_clause:filtered_out — conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
--   [ 3] [HIT  3x] where_predicate:true      — conrelid = ANY($1)
--   [ 4] [HIT  3x] where_predicate:false     — conrelid = ANY($1)
--   [ 5] [HIT  3x] where_predicate:true      — conparentid = $1
--   [ 6] [MISS 0x] where_predicate:false     — conparentid = $1                                               (always true)
--   [ 7] [HIT  3x] where_predicate:true      — contype = ANY($1)
--   [ 8] [MISS 0x] where_predicate:false     — contype = ANY($1)                                              (always true)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)) IS NOT TRUE) > 0, -- [ 2] HIT
  count(*) FILTER (WHERE (conrelid = ANY($1)) IS TRUE) > 0, -- [ 3] HIT
  count(*) FILTER (WHERE (conrelid = ANY($1)) IS FALSE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE CASE WHEN (conrelid = ANY($1)) IS NOT FALSE THEN (conparentid = $2) IS TRUE ELSE false END) > 0, -- [ 5] HIT
  count(*) FILTER (WHERE CASE WHEN (conrelid = ANY($1)) IS NOT FALSE THEN (conparentid = $2) IS FALSE ELSE false END) > 0, -- [ 6] MISS
  count(*) FILTER (WHERE CASE WHEN (conrelid = ANY($1) AND conparentid = $2) IS NOT FALSE THEN (contype = ANY($3)) IS TRUE ELSE false END) > 0, -- [ 7] HIT
  count(*) FILTER (WHERE CASE WHEN (conrelid = ANY($1) AND conparentid = $2) IS NOT FALSE THEN (contype = ANY($3)) IS FALSE ELSE false END) > 0 -- [ 8] MISS
]
FROM pg_catalog.pg_constraint;

-- ══ query 16 · python/pgdorm/migrate/_catalog/_from_pg.py:173 (_introspect_target_schemas) ══
-- coverage: 10/10 branches (100.0%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT pg_index.indrelid, pg_index.indexrelid, idx_cls.relname, pg_index.indkey, pg_index.indnatts, pg_index.indnkeyatts, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid), pg_am.amname, pg_catalog.pg_get_indexdef(pg_index.indexrelid), pg_index.indoption, pg_index.indnullsnotdistinct, idx_cls.reloptions
--   FROM pg_catalog.pg_index
--   JOIN pg_catalog.pg_class AS idx_cls ON pg_index.indexrelid = idx_cls.oid
--   JOIN pg_catalog.pg_am ON idx_cls.relam = pg_am.oid
--   WHERE pg_index.indrelid = ANY($1) AND pg_index.indisprimary = $2
--   ORDER BY idx_cls.relname ASC
--
-- branches (10 total):
--   [ 1] [HIT  3x] join_predicate:true       — pg_index.indexrelid = idx_cls.oid
--   [ 2] [HIT  3x] join_predicate:false      — pg_index.indexrelid = idx_cls.oid
--   [ 3] [HIT  3x] join_predicate:true       — idx_cls.relam = pg_am.oid
--   [ 4] [HIT  3x] join_predicate:false      — idx_cls.relam = pg_am.oid
--   [ 5] [HIT  3x] where_clause:kept         — pg_index.indrelid = ANY($1) AND pg_index.indisprimary = $2
--   [ 6] [HIT  3x] where_clause:filtered_out — pg_index.indrelid = ANY($1) AND pg_index.indisprimary = $2
--   [ 7] [HIT  3x] where_predicate:true      — pg_index.indrelid = ANY($1)
--   [ 8] [HIT  3x] where_predicate:false     — pg_index.indrelid = ANY($1)
--   [ 9] [HIT  3x] where_predicate:true      — pg_index.indisprimary = $1
--   [10] [HIT  3x] where_predicate:false     — pg_index.indisprimary = $1
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
WITH _cov_p0 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_index.indexrelid = idx_cls.oid) IS TRUE) > 0, -- [ 1] HIT
    count(*) FILTER (WHERE (pg_index.indexrelid = idx_cls.oid) IS FALSE) > 0 -- [ 2] HIT
  ] AS b
  FROM pg_catalog.pg_index
  CROSS JOIN pg_catalog.pg_class AS idx_cls
),
_cov_p1 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (idx_cls.relam = pg_am.oid) IS TRUE) > 0, -- [ 3] HIT
    count(*) FILTER (WHERE (idx_cls.relam = pg_am.oid) IS FALSE) > 0 -- [ 4] HIT
  ] AS b
  FROM pg_catalog.pg_index
  JOIN pg_catalog.pg_class AS idx_cls ON pg_index.indexrelid = idx_cls.oid
  CROSS JOIN pg_catalog.pg_am
),
_cov_p2 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_index.indrelid = ANY($1) AND pg_index.indisprimary = $2) IS TRUE) > 0, -- [ 5] HIT
    count(*) FILTER (WHERE (pg_index.indrelid = ANY($1) AND pg_index.indisprimary = $2) IS NOT TRUE) > 0, -- [ 6] HIT
    count(*) FILTER (WHERE (pg_index.indrelid = ANY($1)) IS TRUE) > 0, -- [ 7] HIT
    count(*) FILTER (WHERE (pg_index.indrelid = ANY($1)) IS FALSE) > 0, -- [ 8] HIT
    count(*) FILTER (WHERE CASE WHEN (pg_index.indrelid = ANY($1)) IS NOT FALSE THEN (pg_index.indisprimary = $2) IS TRUE ELSE false END) > 0, -- [ 9] HIT
    count(*) FILTER (WHERE CASE WHEN (pg_index.indrelid = ANY($1)) IS NOT FALSE THEN (pg_index.indisprimary = $2) IS FALSE ELSE false END) > 0 -- [10] HIT
  ] AS b
  FROM pg_catalog.pg_index
  JOIN pg_catalog.pg_class AS idx_cls ON pg_index.indexrelid = idx_cls.oid
  JOIN pg_catalog.pg_am ON idx_cls.relam = pg_am.oid
)
SELECT _cov_p0.b || _cov_p1.b || _cov_p2.b
FROM _cov_p0, _cov_p1, _cov_p2;

-- ══ query 17 · python/pgdorm/migrate/_catalog/_from_pg.py:197 (_introspect_target_schemas) ══
-- coverage: 0/2 branches (0.0%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT partrelid, partstrat, partattrs
--   FROM pg_catalog.pg_partitioned_table
--   WHERE partrelid = ANY($1)
--
-- branches (2 total):
--   [ 1] [MISS 0x] where_predicate:true  — partrelid = ANY($1)  (never evaluated)
--   [ 2] [MISS 0x] where_predicate:false — partrelid = ANY($1)  (never evaluated)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (partrelid = ANY($1)) IS TRUE) > 0, -- [ 1] MISS
  count(*) FILTER (WHERE (partrelid = ANY($1)) IS FALSE) > 0 -- [ 2] MISS
]
FROM pg_catalog.pg_partitioned_table;

-- ══ query 18 · python/pgdorm/migrate/_catalog/_from_pg.py:206 (_introspect_target_schemas) ══
-- coverage: 0/2 branches (0.0%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT polrelid, polname, polcmd, polpermissive, pg_catalog.pg_get_expr(polqual, polrelid), pg_catalog.pg_get_expr(polwithcheck, polrelid), cast(polroles AS BIGINT[])
--   FROM pg_catalog.pg_policy
--   WHERE polrelid = ANY($1)
--   ORDER BY polname ASC
--
-- branches (2 total):
--   [ 1] [MISS 0x] where_predicate:true  — polrelid = ANY($1)  (never evaluated)
--   [ 2] [MISS 0x] where_predicate:false — polrelid = ANY($1)  (never evaluated)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (polrelid = ANY($1)) IS TRUE) > 0, -- [ 1] MISS
  count(*) FILTER (WHERE (polrelid = ANY($1)) IS FALSE) > 0 -- [ 2] MISS
]
FROM pg_catalog.pg_policy;

-- ══ query 19 · python/pgdorm/migrate/_catalog/_from_pg.py:220 (_introspect_target_schemas) ══
-- coverage: 5/6 branches (83.3%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT objoid, objsubid, description
--   FROM pg_catalog.pg_description
--   WHERE classoid = $1 AND objoid = ANY($2)
--
-- branches (6 total):
--   [ 1] [HIT  3x] where_clause:kept         — classoid = $1 AND objoid = ANY($2)
--   [ 2] [HIT  3x] where_clause:filtered_out — classoid = $1 AND objoid = ANY($2)
--   [ 3] [HIT  3x] where_predicate:true      — classoid = $1
--   [ 4] [HIT  3x] where_predicate:false     — classoid = $1
--   [ 5] [HIT  3x] where_predicate:true      — objoid = ANY($1)
--   [ 6] [MISS 0x] where_predicate:false     — objoid = ANY($1)                    (always true)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (classoid = $1 AND objoid = ANY($2)) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (classoid = $1 AND objoid = ANY($2)) IS NOT TRUE) > 0, -- [ 2] HIT
  count(*) FILTER (WHERE (classoid = $1) IS TRUE) > 0, -- [ 3] HIT
  count(*) FILTER (WHERE (classoid = $1) IS FALSE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE CASE WHEN (classoid = $1) IS NOT FALSE THEN (objoid = ANY($2)) IS TRUE ELSE false END) > 0, -- [ 5] HIT
  count(*) FILTER (WHERE CASE WHEN (classoid = $1) IS NOT FALSE THEN (objoid = ANY($2)) IS FALSE ELSE false END) > 0 -- [ 6] MISS
]
FROM pg_catalog.pg_description;

-- ══ query 20 · python/pgdorm/migrate/_catalog/_from_pg.py:237 (_introspect_target_schemas) ══
-- coverage: 0/0 branches (100.0%) · 2 execs
--
-- application SQL:
--   SELECT cast(species_type_id AS INTEGER), code
--   FROM core.species_type
--   ORDER BY species_type_id ASC
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 21 · python/pgdorm/migrate/_catalog/_from_pg.py:237 (_introspect_target_schemas) ══
-- coverage: 0/0 branches (100.0%) · 2 execs
--
-- application SQL:
--   SELECT cast(booking_channel_type_id AS INTEGER), code
--   FROM core.booking_channel_type
--   ORDER BY booking_channel_type_id ASC
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 22 · python/pgdorm/migrate/_catalog/_from_pg.py:237 (_introspect_target_schemas) ══
-- coverage: 0/0 branches (100.0%) · 2 execs
--
-- application SQL:
--   SELECT cast(loyalty_tier_type_id AS INTEGER), code
--   FROM core.loyalty_tier_type
--   ORDER BY loyalty_tier_type_id ASC
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 23 · python/pgdorm/migrate/_catalog/_from_pg.py:237 (_introspect_target_schemas) ══
-- coverage: 0/0 branches (100.0%) · 2 execs
--
-- application SQL:
--   SELECT cast(room_category_type_id AS INTEGER), code
--   FROM core.room_category_type
--   ORDER BY room_category_type_id ASC
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 24 · python/pgdorm/migrate/_catalog/_from_pg.py:237 (_introspect_target_schemas) ══
-- coverage: 0/0 branches (100.0%) · 2 execs
--
-- application SQL:
--   SELECT cast(booking_status_type_id AS INTEGER), code
--   FROM core.booking_status_type
--   ORDER BY booking_status_type_id ASC
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 25 · python/pgdorm/migrate/_exec/_ledger.py:185 (acquire_running) ══
-- coverage: 5/11 branches (45.5%) · 2 execs · timing: before_main
--
-- application SQL:
--   UPDATE _pgdorm.migration_record
--   SET
--     migration_status_type_id = $1,
--     finished_at = $2,
--     error_detail = $3
--   WHERE target_schema = $4 AND migration_status_type_id = $5 AND lease_expires_at < $6
--
-- branches (11 total):
--   [ 1] [MISS 0x] dml_match:non_zero_rows   — UPDATE migration_record                                                         (always zero_rows)
--   [ 2] [HIT  2x] dml_match:zero_rows       — UPDATE migration_record
--   [ 3] [MISS 0x] where_clause:kept         — target_schema = $1 AND migration_status_type_id = $2 AND lease_expires_at < $3  (always filtered_out)
--   [ 4] [HIT  2x] where_clause:filtered_out — target_schema = $1 AND migration_status_type_id = $2 AND lease_expires_at < $3
--   [ 5] [HIT  1x] where_predicate:true      — target_schema = $1
--   [ 6] [HIT  2x] where_predicate:false     — target_schema = $1
--   [ 7] [MISS 0x] where_predicate:true      — migration_status_type_id = $1                                                   (always false)
--   [ 8] [HIT  1x] where_predicate:false     — migration_status_type_id = $1
--   [ 9] [MISS 0x] where_predicate:true      — lease_expires_at < $1                                                           (never evaluated)
--   [10] [MISS 0x] where_predicate:false     — lease_expires_at < $1                                                           (never evaluated)
--   [11] [MISS 0x] where_predicate:unknown   — lease_expires_at < $1                                                           (never evaluated)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (target_schema = $1 AND migration_status_type_id = $2 AND lease_expires_at < $3) IS TRUE) > 0, -- [ 3] MISS
  count(*) FILTER (WHERE (target_schema = $1 AND migration_status_type_id = $2 AND lease_expires_at < $3) IS NOT TRUE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE (target_schema = $1) IS TRUE) > 0, -- [ 5] HIT
  count(*) FILTER (WHERE (target_schema = $1) IS FALSE) > 0, -- [ 6] HIT
  count(*) FILTER (WHERE CASE WHEN (target_schema = $1) IS NOT FALSE THEN (migration_status_type_id = $2) IS TRUE ELSE false END) > 0, -- [ 7] MISS
  count(*) FILTER (WHERE CASE WHEN (target_schema = $1) IS NOT FALSE THEN (migration_status_type_id = $2) IS FALSE ELSE false END) > 0, -- [ 8] HIT
  count(*) FILTER (WHERE CASE WHEN (target_schema = $1 AND migration_status_type_id = $2) IS NOT FALSE THEN (lease_expires_at < $3) IS TRUE ELSE false END) > 0, -- [ 9] MISS
  count(*) FILTER (WHERE CASE WHEN (target_schema = $1 AND migration_status_type_id = $2) IS NOT FALSE THEN (lease_expires_at < $3) IS FALSE ELSE false END) > 0, -- [10] MISS
  count(*) FILTER (WHERE CASE WHEN (target_schema = $1 AND migration_status_type_id = $2) IS NOT FALSE THEN (lease_expires_at < $3) IS NULL ELSE false END) > 0 -- [11] MISS
]
FROM _pgdorm.migration_record;

-- ══ query 26 · python/pgdorm/migrate/_exec/_ledger.py:186 (acquire_running) ══
-- coverage: 0/0 branches (100.0%) · 2 execs
--
-- application SQL:
--   INSERT INTO _pgdorm.migration_record (target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, finished_at, duration_ms, error_detail)
--   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15)
--   RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 27 · python/pgdorm/migrate/_exec/_ledger.py:187 (acquire_running) ══
-- coverage: 0/0 branches (100.0%) · 2 execs
--
-- application SQL:
--   INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
--   VALUES (currval(pg_get_serial_sequence('_pgdorm.migration_record', 'migration_record_id')), $1, $2, $3, $4)
--
-- SKIP: unprobeable (volatile_function:currval, ack: uses currval() chained to preceding pipelined migration INSERT in 1 RTT) — excluded from coverable denominator

-- ══ query 28 · python/pgdorm/migrate/_exec/_ledger.py:189 (acquire_running) ══
-- coverage: 6/6 branches (100.0%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
--   FROM _pgdorm.migration_record
--   WHERE target_schema = $1 AND migration_status_type_id = $2
--   ORDER BY migration_record_id DESC
--   LIMIT $3
--
-- branches (6 total):
--   [ 1] [HIT  2x] where_clause:kept         — target_schema = $1 AND migration_status_type_id = $2
--   [ 2] [HIT  3x] where_clause:filtered_out — target_schema = $1 AND migration_status_type_id = $2
--   [ 3] [HIT  3x] where_predicate:true      — target_schema = $1
--   [ 4] [HIT  3x] where_predicate:false     — target_schema = $1
--   [ 5] [HIT  2x] where_predicate:true      — migration_status_type_id = $1
--   [ 6] [HIT  2x] where_predicate:false     — migration_status_type_id = $1
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (target_schema = $1 AND migration_status_type_id = $2) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (target_schema = $1 AND migration_status_type_id = $2) IS NOT TRUE) > 0, -- [ 2] HIT
  count(*) FILTER (WHERE (target_schema = $1) IS TRUE) > 0, -- [ 3] HIT
  count(*) FILTER (WHERE (target_schema = $1) IS FALSE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE CASE WHEN (target_schema = $1) IS NOT FALSE THEN (migration_status_type_id = $2) IS TRUE ELSE false END) > 0, -- [ 5] HIT
  count(*) FILTER (WHERE CASE WHEN (target_schema = $1) IS NOT FALSE THEN (migration_status_type_id = $2) IS FALSE ELSE false END) > 0 -- [ 6] HIT
]
FROM _pgdorm.migration_record;

-- ══ query 29 · python/pgdorm/migrate/_exec/_ledger.py:290 (complete_migration) ══
-- coverage: 6/8 branches (75.0%) · 2 execs · timing: before_main
--
-- application SQL:
--   UPDATE _pgdorm.migration_record
--   SET
--     migration_status_type_id = $1,
--     managed_schemas = $2,
--     after_snapshot_hash = $3,
--     locked_by = $4,
--     lease_expires_at = $5,
--     finished_at = $6,
--     duration_ms = $7
--   WHERE migration_record_id = $8 AND migration_status_type_id = $9
--   RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
--
-- branches (8 total):
--   [ 1] [HIT  2x] dml_match:non_zero_rows   — UPDATE migration_record
--   [ 2] [MISS 0x] dml_match:zero_rows       — UPDATE migration_record                                     (always non_zero_rows)
--   [ 3] [HIT  2x] where_clause:kept         — migration_record_id = $1 AND migration_status_type_id = $2
--   [ 4] [HIT  2x] where_clause:filtered_out — migration_record_id = $1 AND migration_status_type_id = $2
--   [ 5] [HIT  2x] where_predicate:true      — migration_record_id = $1
--   [ 6] [HIT  2x] where_predicate:false     — migration_record_id = $1
--   [ 7] [HIT  2x] where_predicate:true      — migration_status_type_id = $1
--   [ 8] [MISS 0x] where_predicate:false     — migration_status_type_id = $1                               (always true)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (migration_record_id = $1 AND migration_status_type_id = $2) IS TRUE) > 0, -- [ 3] HIT
  count(*) FILTER (WHERE (migration_record_id = $1 AND migration_status_type_id = $2) IS NOT TRUE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE (migration_record_id = $1) IS TRUE) > 0, -- [ 5] HIT
  count(*) FILTER (WHERE (migration_record_id = $1) IS FALSE) > 0, -- [ 6] HIT
  count(*) FILTER (WHERE CASE WHEN (migration_record_id = $1) IS NOT FALSE THEN (migration_status_type_id = $2) IS TRUE ELSE false END) > 0, -- [ 7] HIT
  count(*) FILTER (WHERE CASE WHEN (migration_record_id = $1) IS NOT FALSE THEN (migration_status_type_id = $2) IS FALSE ELSE false END) > 0 -- [ 8] MISS
]
FROM _pgdorm.migration_record;

-- ══ query 30 · python/pgdorm/migrate/_exec/_ledger.py:291 (complete_migration) ══
-- coverage: 0/0 branches (100.0%) · 2 execs
--
-- application SQL:
--   INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
--   VALUES ($1, $2, $3, $4, $5)
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 31 · python/pgdorm/migrate/_exec/_runner_steps.py:107 (_fetch_records_and_fks) ══
-- coverage: 2/6 branches (33.3%) · 1 exec · timing: read_only
--
-- application SQL:
--   SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
--   FROM _pgdorm.migration_record
--   WHERE target_schema = $1 AND migration_status_type_id = $2
--   ORDER BY migration_record_id ASC
--
-- branches (6 total):
--   [ 1] [MISS 0x] where_clause:kept         — target_schema = $1 AND migration_status_type_id = $2  (always filtered_out)
--   [ 2] [HIT  1x] where_clause:filtered_out — target_schema = $1 AND migration_status_type_id = $2
--   [ 3] [MISS 0x] where_predicate:true      — target_schema = $1                                    (always false)
--   [ 4] [HIT  1x] where_predicate:false     — target_schema = $1
--   [ 5] [MISS 0x] where_predicate:true      — migration_status_type_id = $1                         (never evaluated)
--   [ 6] [MISS 0x] where_predicate:false     — migration_status_type_id = $1                         (never evaluated)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (target_schema = $1 AND migration_status_type_id = $2) IS TRUE) > 0, -- [ 1] MISS
  count(*) FILTER (WHERE (target_schema = $1 AND migration_status_type_id = $2) IS NOT TRUE) > 0, -- [ 2] HIT
  count(*) FILTER (WHERE (target_schema = $1) IS TRUE) > 0, -- [ 3] MISS
  count(*) FILTER (WHERE (target_schema = $1) IS FALSE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE CASE WHEN (target_schema = $1) IS NOT FALSE THEN (migration_status_type_id = $2) IS TRUE ELSE false END) > 0, -- [ 5] MISS
  count(*) FILTER (WHERE CASE WHEN (target_schema = $1) IS NOT FALSE THEN (migration_status_type_id = $2) IS FALSE ELSE false END) > 0 -- [ 6] MISS
]
FROM _pgdorm.migration_record;

-- ══ query 32 · python/pgdorm/migrate/_exec/_runner_steps.py:107 (_fetch_records_and_fks) ══
-- coverage: 5/6 branches (83.3%) · 1 exec · timing: read_only
--
-- application SQL:
--   SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
--   FROM _pgdorm.migration_record
--   WHERE target_schema = $1 AND migration_status_type_id = ANY($2)
--   ORDER BY migration_record_id ASC
--
-- branches (6 total):
--   [ 1] [HIT  1x] where_clause:kept         — target_schema = $1 AND migration_status_type_id = ANY($2)
--   [ 2] [HIT  1x] where_clause:filtered_out — target_schema = $1 AND migration_status_type_id = ANY($2)
--   [ 3] [HIT  1x] where_predicate:true      — target_schema = $1
--   [ 4] [HIT  1x] where_predicate:false     — target_schema = $1
--   [ 5] [HIT  1x] where_predicate:true      — migration_status_type_id = ANY($1)
--   [ 6] [MISS 0x] where_predicate:false     — migration_status_type_id = ANY($1)                         (always true)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (target_schema = $1 AND migration_status_type_id = ANY($2)) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (target_schema = $1 AND migration_status_type_id = ANY($2)) IS NOT TRUE) > 0, -- [ 2] HIT
  count(*) FILTER (WHERE (target_schema = $1) IS TRUE) > 0, -- [ 3] HIT
  count(*) FILTER (WHERE (target_schema = $1) IS FALSE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE CASE WHEN (target_schema = $1) IS NOT FALSE THEN (migration_status_type_id = ANY($2)) IS TRUE ELSE false END) > 0, -- [ 5] HIT
  count(*) FILTER (WHERE CASE WHEN (target_schema = $1) IS NOT FALSE THEN (migration_status_type_id = ANY($2)) IS FALSE ELSE false END) > 0 -- [ 6] MISS
]
FROM _pgdorm.migration_record;

-- ══ query 33 · python/pgdorm/migrate/_exec/_runner_steps.py:108 (_fetch_records_and_fks) ══
-- coverage: 16/20 branches (80.0%) · 2 execs · timing: read_only
--
-- application SQL:
--   SELECT pg_constraint.conname, src_ns.nspname, src_cls.relname, ref_ns.nspname, ref_cls.relname
--   FROM pg_catalog.pg_constraint
--   JOIN pg_catalog.pg_class AS src_cls ON pg_constraint.conrelid = src_cls.oid
--   JOIN pg_catalog.pg_namespace AS src_ns ON src_cls.relnamespace = src_ns.oid
--   JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
--   JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
--   WHERE pg_constraint.conparentid = $1 AND (src_ns.nspname = ANY($2) AND (NOT (ref_ns.nspname = ANY($3))) OR ref_ns.nspname = ANY($4) AND (NOT (src_ns.nspname = ANY($5))))
--   ORDER BY pg_constraint.conname ASC
--
-- branches (20 total):
--   [ 1] [HIT  2x] join_predicate:true       — pg_constraint.conrelid = src_cls.oid
--   [ 2] [HIT  2x] join_predicate:false      — pg_constraint.conrelid = src_cls.oid
--   [ 3] [HIT  2x] join_predicate:true       — src_cls.relnamespace = src_ns.oid
--   [ 4] [HIT  2x] join_predicate:false      — src_cls.relnamespace = src_ns.oid
--   [ 5] [HIT  2x] join_predicate:true       — pg_constraint.confrelid = ref_cls.oid
--   [ 6] [HIT  2x] join_predicate:false      — pg_constraint.confrelid = ref_cls.oid
--   [ 7] [HIT  2x] join_predicate:true       — ref_cls.relnamespace = ref_ns.oid
--   [ 8] [HIT  2x] join_predicate:false      — ref_cls.relnamespace = ref_ns.oid
--   [ 9] [MISS 0x] where_clause:kept         — pg_constraint.conparentid = $1 AND (src_ns.nspname = ANY($2) AND (NOT (ref_ns.nspname = ANY($3))) OR ref_ns.nspname = ANY($4) AND (NOT (src_ns.nspname = ANY($5))))  (always filtered_out)
--   [10] [HIT  2x] where_clause:filtered_out — pg_constraint.conparentid = $1 AND (src_ns.nspname = ANY($2) AND (NOT (ref_ns.nspname = ANY($3))) OR ref_ns.nspname = ANY($4) AND (NOT (src_ns.nspname = ANY($5))))
--   [11] [HIT  2x] where_predicate:true      — pg_constraint.conparentid = $1
--   [12] [MISS 0x] where_predicate:false     — pg_constraint.conparentid = $1                                                                                                                                       (always true)
--   [13] [HIT  2x] where_predicate:true      — src_ns.nspname = ANY($1)
--   [14] [HIT  2x] where_predicate:false     — src_ns.nspname = ANY($1)
--   [15] [MISS 0x] where_predicate:true      — NOT (ref_ns.nspname = ANY($1))                                                                                                                                       (always false)
--   [16] [HIT  2x] where_predicate:false     — NOT (ref_ns.nspname = ANY($1))
--   [17] [HIT  2x] where_predicate:true      — ref_ns.nspname = ANY($1)
--   [18] [HIT  2x] where_predicate:false     — ref_ns.nspname = ANY($1)
--   [19] [MISS 0x] where_predicate:true      — NOT (src_ns.nspname = ANY($1))                                                                                                                                       (always false)
--   [20] [HIT  2x] where_predicate:false     — NOT (src_ns.nspname = ANY($1))
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
WITH _cov_p0 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_constraint.conrelid = src_cls.oid) IS TRUE) > 0, -- [ 1] HIT
    count(*) FILTER (WHERE (pg_constraint.conrelid = src_cls.oid) IS FALSE) > 0 -- [ 2] HIT
  ] AS b
  FROM pg_catalog.pg_constraint
  CROSS JOIN pg_catalog.pg_class AS src_cls
),
_cov_p1 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (src_cls.relnamespace = src_ns.oid) IS TRUE) > 0, -- [ 3] HIT
    count(*) FILTER (WHERE (src_cls.relnamespace = src_ns.oid) IS FALSE) > 0 -- [ 4] HIT
  ] AS b
  FROM pg_catalog.pg_constraint
  JOIN pg_catalog.pg_class AS src_cls ON pg_constraint.conrelid = src_cls.oid
  CROSS JOIN pg_catalog.pg_namespace AS src_ns
),
_cov_p2 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_constraint.confrelid = ref_cls.oid) IS TRUE) > 0, -- [ 5] HIT
    count(*) FILTER (WHERE (pg_constraint.confrelid = ref_cls.oid) IS FALSE) > 0 -- [ 6] HIT
  ] AS b
  FROM pg_catalog.pg_constraint
  JOIN pg_catalog.pg_class AS src_cls ON pg_constraint.conrelid = src_cls.oid
  JOIN pg_catalog.pg_namespace AS src_ns ON src_cls.relnamespace = src_ns.oid
  CROSS JOIN pg_catalog.pg_class AS ref_cls
),
_cov_p3 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (ref_cls.relnamespace = ref_ns.oid) IS TRUE) > 0, -- [ 7] HIT
    count(*) FILTER (WHERE (ref_cls.relnamespace = ref_ns.oid) IS FALSE) > 0 -- [ 8] HIT
  ] AS b
  FROM pg_catalog.pg_constraint
  JOIN pg_catalog.pg_class AS src_cls ON pg_constraint.conrelid = src_cls.oid
  JOIN pg_catalog.pg_namespace AS src_ns ON src_cls.relnamespace = src_ns.oid
  JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
  CROSS JOIN pg_catalog.pg_namespace AS ref_ns
),
_cov_p4 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_constraint.conparentid = $1 AND (src_ns.nspname = ANY($2) AND (NOT (ref_ns.nspname = ANY($2))) OR ref_ns.nspname = ANY($2) AND (NOT (src_ns.nspname = ANY($2))))) IS TRUE) > 0, -- [ 9] MISS
    count(*) FILTER (WHERE (pg_constraint.conparentid = $1 AND (src_ns.nspname = ANY($2) AND (NOT (ref_ns.nspname = ANY($2))) OR ref_ns.nspname = ANY($2) AND (NOT (src_ns.nspname = ANY($2))))) IS NOT TRUE) > 0, -- [10] HIT
    count(*) FILTER (WHERE (pg_constraint.conparentid = $1) IS TRUE) > 0, -- [11] HIT
    count(*) FILTER (WHERE (pg_constraint.conparentid = $1) IS FALSE) > 0, -- [12] MISS
    count(*) FILTER (WHERE CASE WHEN (pg_constraint.conparentid = $1) IS NOT FALSE THEN (src_ns.nspname = ANY($2)) IS TRUE ELSE false END) > 0, -- [13] HIT
    count(*) FILTER (WHERE CASE WHEN (pg_constraint.conparentid = $1) IS NOT FALSE THEN (src_ns.nspname = ANY($2)) IS FALSE ELSE false END) > 0, -- [14] HIT
    count(*) FILTER (WHERE CASE WHEN (pg_constraint.conparentid = $1) IS NOT FALSE THEN CASE WHEN (src_ns.nspname = ANY($2)) IS NOT FALSE THEN (NOT (ref_ns.nspname = ANY($2))) IS TRUE ELSE false END ELSE false END) > 0, -- [15] MISS
    count(*) FILTER (WHERE CASE WHEN (pg_constraint.conparentid = $1) IS NOT FALSE THEN CASE WHEN (src_ns.nspname = ANY($2)) IS NOT FALSE THEN (NOT (ref_ns.nspname = ANY($2))) IS FALSE ELSE false END ELSE false END) > 0, -- [16] HIT
    count(*) FILTER (WHERE CASE WHEN (pg_constraint.conparentid = $1) IS NOT FALSE THEN CASE WHEN (src_ns.nspname = ANY($2) AND (NOT (ref_ns.nspname = ANY($2)))) IS NOT TRUE THEN (ref_ns.nspname = ANY($2)) IS TRUE ELSE false END ELSE false END) > 0, -- [17] HIT
    count(*) FILTER (WHERE CASE WHEN (pg_constraint.conparentid = $1) IS NOT FALSE THEN CASE WHEN (src_ns.nspname = ANY($2) AND (NOT (ref_ns.nspname = ANY($2)))) IS NOT TRUE THEN (ref_ns.nspname = ANY($2)) IS FALSE ELSE false END ELSE false END) > 0, -- [18] HIT
    count(*) FILTER (WHERE CASE WHEN (pg_constraint.conparentid = $1) IS NOT FALSE THEN CASE WHEN (src_ns.nspname = ANY($2) AND (NOT (ref_ns.nspname = ANY($2)))) IS NOT TRUE THEN CASE WHEN (ref_ns.nspname = ANY($2)) IS NOT FALSE THEN (NOT (src_ns.nspname = ANY($2))) IS TRUE ELSE false END ELSE false END ELSE false END) > 0, -- [19] MISS
    count(*) FILTER (WHERE CASE WHEN (pg_constraint.conparentid = $1) IS NOT FALSE THEN CASE WHEN (src_ns.nspname = ANY($2) AND (NOT (ref_ns.nspname = ANY($2)))) IS NOT TRUE THEN CASE WHEN (ref_ns.nspname = ANY($2)) IS NOT FALSE THEN (NOT (src_ns.nspname = ANY($2))) IS FALSE ELSE false END ELSE false END ELSE false END) > 0 -- [20] HIT
  ] AS b
  FROM pg_catalog.pg_constraint
  JOIN pg_catalog.pg_class AS src_cls ON pg_constraint.conrelid = src_cls.oid
  JOIN pg_catalog.pg_namespace AS src_ns ON src_cls.relnamespace = src_ns.oid
  JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
  JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
)
SELECT _cov_p0.b || _cov_p1.b || _cov_p2.b || _cov_p3.b || _cov_p4.b
FROM _cov_p0, _cov_p1, _cov_p2, _cov_p3, _cov_p4;
