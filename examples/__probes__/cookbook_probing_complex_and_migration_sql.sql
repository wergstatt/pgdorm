-- pgdorm coverage probes · example `cookbook_probing_complex_and_migration_sql`
-- Captured live from PostgreSQL by tests/docs/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/docs/test_examples.py --update-examples
-- summary: 184/215 branches (85.6%) · 41 queries · 16 branchless · 0 unprobeable · 0 probe errors

-- ══ query 1 · examples/cookbook_probing_complex_and_migration_sql.py:91 (probe_cte_aggregates_and_having) [cookbook.dorm_occupancy_health] ══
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
--   /* op:cookbook.dorm_occupancy_health */
--
-- branches (19 total):
--   [ 1] [HIT  3x] where_predicate:true       — reference_code <> $1
--   [ 2] [HIT  2x] where_predicate:false      — reference_code <> $1
--   [ 3] [HIT  3x] agg_filter_predicate:true  — booking_status_type_id = $1
--   [ 4] [HIT  2x] agg_filter_predicate:false — booking_status_type_id = $1
--   [ 5] [HIT  3x] join_predicate:true        — dormitory.dormitory_id = dorm_stays.dormitory_id
--   [ 6] [HIT  2x] join_predicate:false       — dormitory.dormitory_id = dorm_stays.dormitory_id
--   [ 7] [HIT  3x] join_match:matched         — LEFT JOIN room
--   [ 8] [HIT  2x] join_match:unmatched       — LEFT JOIN room
--   [ 9] [HIT  3x] join_match:matched         — LEFT JOIN dorm_stays
--   [10] [HIT  2x] join_match:unmatched       — LEFT JOIN dorm_stays
--   [11] [HIT  3x] where_predicate:true       — dormitory.country = ANY($1)
--   [12] [HIT  2x] where_predicate:false      — dormitory.country = ANY($1)
--   [13] [HIT  3x] having_predicate:true      — count(room.room_id) >= $1
--   [14] [HIT  1x] having_predicate:false     — count(room.room_id) >= $1
--   [15] [HIT  3x] coalesce_arg:arg[0]        — dorm_stays.confirmed_stays
--   [16] [HIT  1x] coalesce_arg:arg[1]        — $1
--   [17] [HIT  3x] case_arm:when[0]           — count(room.room_id) >= $1
--   [18] [HIT  1x] case_arm:when[1]           — count(room.room_id) >= $1
--   [19] [HIT  1x] case_arm:else              — ELSE $1
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
WITH dorm_stays AS (
  SELECT dormitory_id, count(*) AS total_stays, count(*) FILTER (WHERE booking_status_type_id = $13) AS confirmed_stays -- [ 1] HIT
  FROM desk.booking
  WHERE reference_code <> $14
  GROUP BY dormitory_id
),
_cov_p0 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (reference_code <> $1) IS TRUE) > 0, -- [ 2] HIT
    count(*) FILTER (WHERE (reference_code <> $1) IS FALSE) > 0, -- [ 3] HIT
    count(*) FILTER (WHERE CASE WHEN (reference_code <> $2) IS TRUE THEN (booking_status_type_id = $4) IS TRUE ELSE false END) > 0, -- [ 4] HIT
    count(*) FILTER (WHERE CASE WHEN (reference_code <> $2) IS TRUE THEN (booking_status_type_id = $4) IS FALSE ELSE false END) > 0 -- [ 5] HIT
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
    count(*) FILTER (WHERE room.room_id IS NULL) > 0 -- [ 9] HIT
  ] AS b
  FROM core.dormitory
  LEFT JOIN ops.room USING (dormitory_id)
),
_cov_p3 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE dorm_stays._cov_j1 IS NOT NULL) > 0, -- [10] HIT
    count(*) FILTER (WHERE dorm_stays._cov_j1 IS NULL) > 0 -- [11] HIT
  ] AS b
  FROM core.dormitory
  LEFT JOIN ops.room USING (dormitory_id)
  LEFT JOIN (SELECT true AS _cov_j1, * FROM dorm_stays) AS dorm_stays ON dormitory.dormitory_id = dorm_stays.dormitory_id
),
_cov_p4 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (dormitory.country = ANY($5)) IS TRUE) > 0, -- [12] HIT
    count(*) FILTER (WHERE (dormitory.country = ANY($5)) IS FALSE) > 0 -- [13] HIT
  ] AS b
  FROM core.dormitory
  LEFT JOIN ops.room USING (dormitory_id)
  LEFT JOIN dorm_stays ON dormitory.dormitory_id = dorm_stays.dormitory_id
),
_cov_p5 AS (
  SELECT ARRAY[count(*) FILTER (WHERE _c0) > 0, count(*) FILTER (WHERE _c1) > 0, count(*) FILTER (WHERE _c2) > 0, count(*) FILTER (WHERE _c3) > 0, count(*) FILTER (WHERE _c4) > 0, count(*) FILTER (WHERE _c5) > 0, count(*) FILTER (WHERE _c6) > 0] AS b -- [14] HIT
  FROM (
    SELECT ((count(room.room_id) >= $7) IS TRUE) AS _c0, ((count(room.room_id) >= $7) IS FALSE) AS _c1, (CASE WHEN (count(room.room_id) >= $8) IS TRUE THEN (dorm_stays.confirmed_stays) IS NOT NULL ELSE false END) AS _c2, (CASE WHEN ((count(room.room_id) >= $8) IS TRUE) AND ((dorm_stays.confirmed_stays) IS NULL) THEN ($9) IS NOT NULL ELSE false END) AS _c3, (CASE WHEN (count(room.room_id) >= $8) IS TRUE THEN (count(room.room_id) >= $10) IS TRUE ELSE false END) AS _c4, (CASE WHEN ((count(room.room_id) >= $8) IS TRUE) AND ((count(room.room_id) >= $10) IS NOT TRUE) THEN (count(room.room_id) >= $11) IS TRUE ELSE false END) AS _c5, (CASE WHEN (((count(room.room_id) >= $8) IS TRUE) AND ((count(room.room_id) >= $10) IS NOT TRUE)) AND ((count(room.room_id) >= $11) IS NOT TRUE) THEN true ELSE false END) AS _c6
    FROM core.dormitory
  LEFT JOIN ops.room USING (dormitory_id)
  LEFT JOIN dorm_stays ON dormitory.dormitory_id = dorm_stays.dormitory_id
    WHERE dormitory.country = ANY($12)
    GROUP BY dormitory.dormitory_id, dormitory.code, dorm_stays.confirmed_stays
  ) AS _cov_g
)
SELECT _cov_p0.b || _cov_p1.b || _cov_p2.b || _cov_p3.b || _cov_p4.b || _cov_p5.b
FROM _cov_p0, _cov_p1, _cov_p2, _cov_p3, _cov_p4, _cov_p5;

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

-- ══ query 4 · examples/cookbook_probing_complex_and_migration_sql.py:140 (probe_cte_aggregates_and_having) ══
-- coverage: 0/0 branches (100.0%) · 1 exec
--
-- application SQL:
--   INSERT INTO ops.room (dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service)
--   VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 5 · examples/cookbook_probing_complex_and_migration_sql.py:152 (probe_cte_aggregates_and_having) ══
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

-- ══ query 6 · examples/cookbook_probing_complex_and_migration_sql.py:229 (probe_pipelined_merge_arms) [cookbook.merge_loyalty_feed] ══
-- coverage: 4/4 branches (100.0%) · 1 exec · timing: before_main
--
-- application SQL:
--   MERGE INTO desk.guest AS t
--   USING pg_temp.stage_guest_feed AS s
--   ON t.email = s.email
--   WHEN MATCHED THEN
--     UPDATE SET
--       peanut_points = greatest(t.peanut_points, s.peanut_points)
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
_cov_p1 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (true AND t.guest_id IS NOT NULL)) > 0, -- [ 1] HIT
    count(*) FILTER (WHERE CASE WHEN (true AND t.guest_id IS NOT NULL) THEN ((t.peanut_points) IS NOT NULL AND ((t.peanut_points) = (greatest(t.peanut_points, s.peanut_points))) IS TRUE) ELSE false END) > 0, -- [ 2] HIT
    count(*) FILTER (WHERE CASE WHEN (true AND t.guest_id IS NOT NULL) THEN ((s.peanut_points) IS NOT NULL AND ((s.peanut_points) = (greatest(t.peanut_points, s.peanut_points))) IS TRUE) ELSE false END) > 0, -- [ 3] HIT
    count(*) FILTER (WHERE (true AND NOT (t.guest_id IS NOT NULL))) > 0 -- [ 4] HIT
  ] AS b
  FROM _cov_mgsrc_0 AS s
  LEFT JOIN desk.guest AS t ON t.email = s.email
)
SELECT _cov_p1.b
FROM _cov_p1;

-- ══ query 7 · python/pgdorm/migrate/_catalog/_canon.py:481 (_try_fast_1rtt_canon) ══
-- coverage: 0/0 branches (100.0%) · 4 execs
--
-- application SQL:
--   SELECT set_config($1, current_setting($2), $3)
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 8 · python/pgdorm/migrate/_catalog/_canon.py:481 (_try_fast_1rtt_canon) ══
-- coverage: 10/10 branches (100.0%) · 1 exec · timing: read_only
--
-- application SQL:
--   SELECT tbl_rel.relname AS tbl_relname, idx_rel.relname AS idx_relname, pg_index.indisunique, pg_index.indnullsnotdistinct, idx_rel.reloptions, pg_get_indexdef(pg_index.indexrelid)
--   FROM pg_catalog.pg_index
--   JOIN pg_catalog.pg_class AS tbl_rel ON pg_index.indrelid = tbl_rel.oid
--   JOIN pg_catalog.pg_class AS idx_rel ON pg_index.indexrelid = idx_rel.oid
--   WHERE tbl_rel.relpersistence = $1 AND tbl_rel.relname = ANY($2)
--
-- branches (10 total):
--   [ 1] [HIT  1x] join_predicate:true       — pg_index.indrelid = tbl_rel.oid
--   [ 2] [HIT  1x] join_predicate:false      — pg_index.indrelid = tbl_rel.oid
--   [ 3] [HIT  1x] join_predicate:true       — pg_index.indexrelid = idx_rel.oid
--   [ 4] [HIT  1x] join_predicate:false      — pg_index.indexrelid = idx_rel.oid
--   [ 5] [HIT  1x] where_clause:kept         — tbl_rel.relpersistence = $1 AND tbl_rel.relname = ANY($2)
--   [ 6] [HIT  1x] where_clause:filtered_out — tbl_rel.relpersistence = $1 AND tbl_rel.relname = ANY($2)
--   [ 7] [HIT  1x] where_predicate:true      — tbl_rel.relpersistence = $1
--   [ 8] [HIT  1x] where_predicate:false     — tbl_rel.relpersistence = $1
--   [ 9] [HIT  1x] where_predicate:true      — tbl_rel.relname = ANY($1)
--   [10] [HIT  1x] where_predicate:false     — tbl_rel.relname = ANY($1)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
WITH _cov_p0 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_index.indrelid = tbl_rel.oid) IS TRUE) > 0, -- [ 1] HIT
    count(*) FILTER (WHERE (pg_index.indrelid = tbl_rel.oid) IS FALSE) > 0 -- [ 2] HIT
  ] AS b
  FROM pg_catalog.pg_index
  CROSS JOIN pg_catalog.pg_class AS tbl_rel
),
_cov_p1 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_index.indexrelid = idx_rel.oid) IS TRUE) > 0, -- [ 3] HIT
    count(*) FILTER (WHERE (pg_index.indexrelid = idx_rel.oid) IS FALSE) > 0 -- [ 4] HIT
  ] AS b
  FROM pg_catalog.pg_index
  JOIN pg_catalog.pg_class AS tbl_rel ON pg_index.indrelid = tbl_rel.oid
  CROSS JOIN pg_catalog.pg_class AS idx_rel
),
_cov_p2 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (tbl_rel.relpersistence = $1 AND tbl_rel.relname = ANY($2)) IS TRUE) > 0, -- [ 5] HIT
    count(*) FILTER (WHERE (tbl_rel.relpersistence = $1 AND tbl_rel.relname = ANY($2)) IS NOT TRUE) > 0, -- [ 6] HIT
    count(*) FILTER (WHERE (tbl_rel.relpersistence = $3) IS TRUE) > 0, -- [ 7] HIT
    count(*) FILTER (WHERE (tbl_rel.relpersistence = $3) IS FALSE) > 0, -- [ 8] HIT
    count(*) FILTER (WHERE CASE WHEN (tbl_rel.relpersistence = $4) IS NOT FALSE THEN (tbl_rel.relname = ANY($5)) IS TRUE ELSE false END) > 0, -- [ 9] HIT
    count(*) FILTER (WHERE CASE WHEN (tbl_rel.relpersistence = $4) IS NOT FALSE THEN (tbl_rel.relname = ANY($5)) IS FALSE ELSE false END) > 0 -- [10] HIT
  ] AS b
  FROM pg_catalog.pg_index
  JOIN pg_catalog.pg_class AS tbl_rel ON pg_index.indrelid = tbl_rel.oid
  JOIN pg_catalog.pg_class AS idx_rel ON pg_index.indexrelid = idx_rel.oid
)
SELECT _cov_p0.b || _cov_p1.b || _cov_p2.b
FROM _cov_p0, _cov_p1, _cov_p2;

-- ══ query 9 · python/pgdorm/migrate/_catalog/_canon.py:481 (_try_fast_1rtt_canon) ══
-- coverage: 7/8 branches (87.5%) · 1 exec · timing: read_only
--
-- application SQL:
--   SELECT pg_class.relname, pg_constraint.conname, pg_get_constraintdef(pg_constraint.oid, $1)
--   FROM pg_catalog.pg_constraint
--   JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
--   WHERE pg_class.relpersistence = $2 AND pg_class.relname = ANY($3)
--
-- branches (8 total):
--   [ 1] [HIT  1x] join_predicate:true       — pg_constraint.conrelid = pg_class.oid
--   [ 2] [HIT  1x] join_predicate:false      — pg_constraint.conrelid = pg_class.oid
--   [ 3] [HIT  1x] where_clause:kept         — pg_class.relpersistence = $1 AND pg_class.relname = ANY($2)
--   [ 4] [HIT  1x] where_clause:filtered_out — pg_class.relpersistence = $1 AND pg_class.relname = ANY($2)
--   [ 5] [HIT  1x] where_predicate:true      — pg_class.relpersistence = $1
--   [ 6] [HIT  1x] where_predicate:false     — pg_class.relpersistence = $1
--   [ 7] [HIT  1x] where_predicate:true      — pg_class.relname = ANY($1)
--   [ 8] [MISS 0x] where_predicate:false     — pg_class.relname = ANY($1)                                   (always true)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
WITH _cov_p0 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_constraint.conrelid = pg_class.oid) IS TRUE) > 0, -- [ 1] HIT
    count(*) FILTER (WHERE (pg_constraint.conrelid = pg_class.oid) IS FALSE) > 0 -- [ 2] HIT
  ] AS b
  FROM pg_catalog.pg_constraint
  CROSS JOIN pg_catalog.pg_class
),
_cov_p1 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_class.relpersistence = $1 AND pg_class.relname = ANY($2)) IS TRUE) > 0, -- [ 3] HIT
    count(*) FILTER (WHERE (pg_class.relpersistence = $1 AND pg_class.relname = ANY($2)) IS NOT TRUE) > 0, -- [ 4] HIT
    count(*) FILTER (WHERE (pg_class.relpersistence = $3) IS TRUE) > 0, -- [ 5] HIT
    count(*) FILTER (WHERE (pg_class.relpersistence = $3) IS FALSE) > 0, -- [ 6] HIT
    count(*) FILTER (WHERE CASE WHEN (pg_class.relpersistence = $4) IS NOT FALSE THEN (pg_class.relname = ANY($5)) IS TRUE ELSE false END) > 0, -- [ 7] HIT
    count(*) FILTER (WHERE CASE WHEN (pg_class.relpersistence = $4) IS NOT FALSE THEN (pg_class.relname = ANY($5)) IS FALSE ELSE false END) > 0 -- [ 8] MISS
  ] AS b
  FROM pg_catalog.pg_constraint
  JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
)
SELECT _cov_p0.b || _cov_p1.b
FROM _cov_p0, _cov_p1;

-- ══ query 10 · python/pgdorm/migrate/_catalog/_canon.py:481 (_try_fast_1rtt_canon) ══
-- coverage: 10/10 branches (100.0%) · 1 exec · timing: read_only
--
-- application SQL:
--   SELECT pg_class.relname, pg_attribute.attnum, pg_attribute.attname, pg_attribute.attgenerated
--   FROM pg_catalog.pg_attribute
--   JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
--   WHERE pg_class.relpersistence = $1 AND pg_class.relname = ANY($2) AND pg_attribute.attnum > $3
--
-- branches (10 total):
--   [ 1] [HIT  1x] join_predicate:true       — pg_attribute.attrelid = pg_class.oid
--   [ 2] [HIT  1x] join_predicate:false      — pg_attribute.attrelid = pg_class.oid
--   [ 3] [HIT  1x] where_clause:kept         — pg_class.relpersistence = $1 AND pg_class.relname = ANY($2) AND pg_attribute.attnum > $3
--   [ 4] [HIT  1x] where_clause:filtered_out — pg_class.relpersistence = $1 AND pg_class.relname = ANY($2) AND pg_attribute.attnum > $3
--   [ 5] [HIT  1x] where_predicate:true      — pg_class.relpersistence = $1
--   [ 6] [HIT  1x] where_predicate:false     — pg_class.relpersistence = $1
--   [ 7] [HIT  1x] where_predicate:true      — pg_class.relname = ANY($1)
--   [ 8] [HIT  1x] where_predicate:false     — pg_class.relname = ANY($1)
--   [ 9] [HIT  1x] where_predicate:true      — pg_attribute.attnum > $1
--   [10] [HIT  1x] where_predicate:false     — pg_attribute.attnum > $1
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
WITH _cov_p0 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_attribute.attrelid = pg_class.oid) IS TRUE) > 0, -- [ 1] HIT
    count(*) FILTER (WHERE (pg_attribute.attrelid = pg_class.oid) IS FALSE) > 0 -- [ 2] HIT
  ] AS b
  FROM pg_catalog.pg_attribute
  CROSS JOIN pg_catalog.pg_class
),
_cov_p1 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_class.relpersistence = $1 AND pg_class.relname = ANY($2) AND pg_attribute.attnum > $3) IS TRUE) > 0, -- [ 3] HIT
    count(*) FILTER (WHERE (pg_class.relpersistence = $1 AND pg_class.relname = ANY($2) AND pg_attribute.attnum > $3) IS NOT TRUE) > 0, -- [ 4] HIT
    count(*) FILTER (WHERE (pg_class.relpersistence = $4) IS TRUE) > 0, -- [ 5] HIT
    count(*) FILTER (WHERE (pg_class.relpersistence = $4) IS FALSE) > 0, -- [ 6] HIT
    count(*) FILTER (WHERE CASE WHEN (pg_class.relpersistence = $5) IS NOT FALSE THEN (pg_class.relname = ANY($6)) IS TRUE ELSE false END) > 0, -- [ 7] HIT
    count(*) FILTER (WHERE CASE WHEN (pg_class.relpersistence = $5) IS NOT FALSE THEN (pg_class.relname = ANY($6)) IS FALSE ELSE false END) > 0, -- [ 8] HIT
    count(*) FILTER (WHERE CASE WHEN ((pg_class.relpersistence = $5) IS NOT FALSE) AND ((pg_class.relname = ANY($7)) IS NOT FALSE) THEN (pg_attribute.attnum > $8) IS TRUE ELSE false END) > 0, -- [ 9] HIT
    count(*) FILTER (WHERE CASE WHEN ((pg_class.relpersistence = $5) IS NOT FALSE) AND ((pg_class.relname = ANY($7)) IS NOT FALSE) THEN (pg_attribute.attnum > $8) IS FALSE ELSE false END) > 0 -- [10] HIT
  ] AS b
  FROM pg_catalog.pg_attribute
  JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
)
SELECT _cov_p0.b || _cov_p1.b
FROM _cov_p0, _cov_p1;

-- ══ query 11 · python/pgdorm/migrate/_catalog/_canon.py:481 (_try_fast_1rtt_canon) ══
-- coverage: 0/0 branches (100.0%) · 4 execs
--
-- application SQL:
--   SELECT set_config($1, current_setting($2), $3), set_config($4, $5, $6)
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 12 · python/pgdorm/migrate/_catalog/_canon.py:481 (_try_fast_1rtt_canon) ══
-- coverage: 7/8 branches (87.5%) · 1 exec · timing: read_only
--
-- application SQL:
--   SELECT pg_class.relname, pg_attrdef.adnum, pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
--   FROM pg_catalog.pg_attrdef
--   JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
--   WHERE pg_class.relpersistence = $1 AND pg_class.relname = ANY($2)
--
-- branches (8 total):
--   [ 1] [HIT  1x] join_predicate:true       — pg_attrdef.adrelid = pg_class.oid
--   [ 2] [HIT  1x] join_predicate:false      — pg_attrdef.adrelid = pg_class.oid
--   [ 3] [HIT  1x] where_clause:kept         — pg_class.relpersistence = $1 AND pg_class.relname = ANY($2)
--   [ 4] [HIT  1x] where_clause:filtered_out — pg_class.relpersistence = $1 AND pg_class.relname = ANY($2)
--   [ 5] [HIT  1x] where_predicate:true      — pg_class.relpersistence = $1
--   [ 6] [HIT  1x] where_predicate:false     — pg_class.relpersistence = $1
--   [ 7] [HIT  1x] where_predicate:true      — pg_class.relname = ANY($1)
--   [ 8] [MISS 0x] where_predicate:false     — pg_class.relname = ANY($1)                                   (always true)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
WITH _cov_p0 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_attrdef.adrelid = pg_class.oid) IS TRUE) > 0, -- [ 1] HIT
    count(*) FILTER (WHERE (pg_attrdef.adrelid = pg_class.oid) IS FALSE) > 0 -- [ 2] HIT
  ] AS b
  FROM pg_catalog.pg_attrdef
  CROSS JOIN pg_catalog.pg_class
),
_cov_p1 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_class.relpersistence = $1 AND pg_class.relname = ANY($2)) IS TRUE) > 0, -- [ 3] HIT
    count(*) FILTER (WHERE (pg_class.relpersistence = $1 AND pg_class.relname = ANY($2)) IS NOT TRUE) > 0, -- [ 4] HIT
    count(*) FILTER (WHERE (pg_class.relpersistence = $3) IS TRUE) > 0, -- [ 5] HIT
    count(*) FILTER (WHERE (pg_class.relpersistence = $3) IS FALSE) > 0, -- [ 6] HIT
    count(*) FILTER (WHERE CASE WHEN (pg_class.relpersistence = $4) IS NOT FALSE THEN (pg_class.relname = ANY($5)) IS TRUE ELSE false END) > 0, -- [ 7] HIT
    count(*) FILTER (WHERE CASE WHEN (pg_class.relpersistence = $4) IS NOT FALSE THEN (pg_class.relname = ANY($5)) IS FALSE ELSE false END) > 0 -- [ 8] MISS
  ] AS b
  FROM pg_catalog.pg_attrdef
  JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
)
SELECT _cov_p0.b || _cov_p1.b
FROM _cov_p0, _cov_p1;

-- ══ query 13 · python/pgdorm/migrate/_catalog/_from_pg.py:286 (_fetch_pass1) ══
-- coverage: 0/0 branches (100.0%) · 3 execs
--
-- application SQL:
--   SELECT extname
--   FROM pg_catalog.pg_extension
--   ORDER BY extname ASC
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 14 · python/pgdorm/migrate/_catalog/_from_pg.py:286 (_fetch_pass1) ══
-- coverage: 8/8 branches (100.0%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relkind, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity, pg_class.relispartition, pg_class.reloptions
--   FROM pg_catalog.pg_class
--   JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
--   WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2)
--
-- branches (8 total):
--   [ 1] [HIT  3x] join_predicate:true       — pg_class.relnamespace = pg_namespace.oid
--   [ 2] [HIT  3x] join_predicate:false      — pg_class.relnamespace = pg_namespace.oid
--   [ 3] [HIT  3x] where_clause:kept         — pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2)
--   [ 4] [HIT  3x] where_clause:filtered_out — pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2)
--   [ 5] [HIT  3x] where_predicate:true      — pg_namespace.nspname = ANY($1)
--   [ 6] [HIT  3x] where_predicate:false     — pg_namespace.nspname = ANY($1)
--   [ 7] [HIT  3x] where_predicate:true      — pg_class.relkind = ANY($1)
--   [ 8] [HIT  3x] where_predicate:false     — pg_class.relkind = ANY($1)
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
    count(*) FILTER (WHERE (pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2)) IS TRUE) > 0, -- [ 3] HIT
    count(*) FILTER (WHERE (pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2)) IS NOT TRUE) > 0, -- [ 4] HIT
    count(*) FILTER (WHERE (pg_namespace.nspname = ANY($3)) IS TRUE) > 0, -- [ 5] HIT
    count(*) FILTER (WHERE (pg_namespace.nspname = ANY($3)) IS FALSE) > 0, -- [ 6] HIT
    count(*) FILTER (WHERE CASE WHEN (pg_namespace.nspname = ANY($4)) IS NOT FALSE THEN (pg_class.relkind = ANY($5)) IS TRUE ELSE false END) > 0, -- [ 7] HIT
    count(*) FILTER (WHERE CASE WHEN (pg_namespace.nspname = ANY($4)) IS NOT FALSE THEN (pg_class.relkind = ANY($5)) IS FALSE ELSE false END) > 0 -- [ 8] HIT
  ] AS b
  FROM pg_catalog.pg_class
  JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
)
SELECT _cov_p0.b || _cov_p1.b
FROM _cov_p0, _cov_p1;

-- ══ query 15 · python/pgdorm/migrate/_catalog/_from_pg.py:286 (_fetch_pass1) ══
-- coverage: 2/2 branches (100.0%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT oid, nspname
--   FROM pg_catalog.pg_namespace
--   WHERE nspname = ANY($1)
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

-- ══ query 16 · python/pgdorm/migrate/_catalog/_from_pg.py:484 (_fetch_pass2) ══
-- coverage: 9/10 branches (90.0%) · 2 execs · timing: read_only
--
-- application SQL:
--   SELECT src_ns.nspname, src_cls.relname, pg_constraint.conname, ref_ns.nspname, ref_cls.relname
--   FROM pg_catalog.pg_constraint
--   JOIN pg_catalog.pg_class AS src_cls ON pg_constraint.conrelid = src_cls.oid
--   JOIN pg_catalog.pg_namespace AS src_ns ON src_cls.relnamespace = src_ns.oid
--   JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
--   JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
--   WHERE pg_constraint.conparentid = $1
--
-- branches (10 total):
--   [ 1] [HIT  2x] join_predicate:true   — pg_constraint.conrelid = src_cls.oid
--   [ 2] [HIT  2x] join_predicate:false  — pg_constraint.conrelid = src_cls.oid
--   [ 3] [HIT  2x] join_predicate:true   — src_cls.relnamespace = src_ns.oid
--   [ 4] [HIT  2x] join_predicate:false  — src_cls.relnamespace = src_ns.oid
--   [ 5] [HIT  2x] join_predicate:true   — pg_constraint.confrelid = ref_cls.oid
--   [ 6] [HIT  2x] join_predicate:false  — pg_constraint.confrelid = ref_cls.oid
--   [ 7] [HIT  2x] join_predicate:true   — ref_cls.relnamespace = ref_ns.oid
--   [ 8] [HIT  2x] join_predicate:false  — ref_cls.relnamespace = ref_ns.oid
--   [ 9] [HIT  2x] where_predicate:true  — pg_constraint.conparentid = $1
--   [10] [MISS 0x] where_predicate:false — pg_constraint.conparentid = $1         (always true)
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
    count(*) FILTER (WHERE (pg_constraint.conparentid = $1) IS TRUE) > 0, -- [ 9] HIT
    count(*) FILTER (WHERE (pg_constraint.conparentid = $1) IS FALSE) > 0 -- [10] MISS
  ] AS b
  FROM pg_catalog.pg_constraint
  JOIN pg_catalog.pg_class AS src_cls ON pg_constraint.conrelid = src_cls.oid
  JOIN pg_catalog.pg_namespace AS src_ns ON src_cls.relnamespace = src_ns.oid
  JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
  JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
)
SELECT _cov_p0.b || _cov_p1.b || _cov_p2.b || _cov_p3.b || _cov_p4.b
FROM _cov_p0, _cov_p1, _cov_p2, _cov_p3, _cov_p4;

-- ══ query 17 · python/pgdorm/migrate/_catalog/_from_pg.py:484 (_fetch_pass2) ══
-- coverage: 0/0 branches (100.0%) · 2 execs
--
-- application SQL:
--   SELECT cast(booking_channel_type_id AS TEXT), code
--   FROM core.booking_channel_type
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 18 · python/pgdorm/migrate/_catalog/_from_pg.py:484 (_fetch_pass2) ══
-- coverage: 5/6 branches (83.3%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT objoid, objsubid, description
--   FROM pg_catalog.pg_description
--   WHERE classoid = cast($1 AS regclass) AND objoid = ANY($2)
--
-- branches (6 total):
--   [ 1] [HIT  3x] where_clause:kept         — classoid = cast($1 AS regclass) AND objoid = ANY($2)
--   [ 2] [HIT  3x] where_clause:filtered_out — classoid = cast($1 AS regclass) AND objoid = ANY($2)
--   [ 3] [HIT  3x] where_predicate:true      — classoid = cast($1 AS regclass)
--   [ 4] [HIT  3x] where_predicate:false     — classoid = cast($1 AS regclass)
--   [ 5] [HIT  3x] where_predicate:true      — objoid = ANY($1)
--   [ 6] [MISS 0x] where_predicate:false     — objoid = ANY($1)                                      (always true)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (classoid = cast($1 AS regclass) AND objoid = ANY($2)) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (classoid = cast($1 AS regclass) AND objoid = ANY($2)) IS NOT TRUE) > 0, -- [ 2] HIT
  count(*) FILTER (WHERE (classoid = cast($3 AS regclass)) IS TRUE) > 0, -- [ 3] HIT
  count(*) FILTER (WHERE (classoid = cast($3 AS regclass)) IS FALSE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE CASE WHEN (classoid = cast($4 AS regclass)) IS NOT FALSE THEN (objoid = ANY($5)) IS TRUE ELSE false END) > 0, -- [ 5] HIT
  count(*) FILTER (WHERE CASE WHEN (classoid = cast($4 AS regclass)) IS NOT FALSE THEN (objoid = ANY($5)) IS FALSE ELSE false END) > 0 -- [ 6] MISS
]
FROM pg_catalog.pg_description;

-- ══ query 19 · python/pgdorm/migrate/_catalog/_from_pg.py:484 (_fetch_pass2) ══
-- coverage: 12/14 branches (85.7%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT pg_trigger.tgrelid, pg_trigger.tgname, pg_trigger.tgenabled, pg_trigger.tgtype, pg_trigger.tgfoid, pg_proc.proname, proc_ns.nspname AS proc_schema, pg_proc.prosrc
--   FROM pg_catalog.pg_trigger
--   JOIN pg_catalog.pg_class AS trg_tbl ON pg_trigger.tgrelid = trg_tbl.oid
--   JOIN pg_catalog.pg_namespace AS trg_ns ON trg_tbl.relnamespace = trg_ns.oid
--   JOIN pg_catalog.pg_proc ON pg_trigger.tgfoid = pg_proc.oid
--   JOIN pg_catalog.pg_namespace AS proc_ns ON pg_proc.pronamespace = proc_ns.oid
--   WHERE trg_ns.nspname = ANY($1) AND pg_trigger.tgisinternal = $2
--
-- branches (14 total):
--   [ 1] [HIT  3x] join_predicate:true       — pg_trigger.tgrelid = trg_tbl.oid
--   [ 2] [HIT  3x] join_predicate:false      — pg_trigger.tgrelid = trg_tbl.oid
--   [ 3] [HIT  3x] join_predicate:true       — trg_tbl.relnamespace = trg_ns.oid
--   [ 4] [HIT  3x] join_predicate:false      — trg_tbl.relnamespace = trg_ns.oid
--   [ 5] [HIT  3x] join_predicate:true       — pg_trigger.tgfoid = pg_proc.oid
--   [ 6] [HIT  3x] join_predicate:false      — pg_trigger.tgfoid = pg_proc.oid
--   [ 7] [HIT  3x] join_predicate:true       — pg_proc.pronamespace = proc_ns.oid
--   [ 8] [HIT  3x] join_predicate:false      — pg_proc.pronamespace = proc_ns.oid
--   [ 9] [MISS 0x] where_clause:kept         — trg_ns.nspname = ANY($1) AND pg_trigger.tgisinternal = $2  (always filtered_out)
--   [10] [HIT  3x] where_clause:filtered_out — trg_ns.nspname = ANY($1) AND pg_trigger.tgisinternal = $2
--   [11] [HIT  3x] where_predicate:true      — trg_ns.nspname = ANY($1)
--   [12] [HIT  3x] where_predicate:false     — trg_ns.nspname = ANY($1)
--   [13] [MISS 0x] where_predicate:true      — pg_trigger.tgisinternal = $1                               (always false)
--   [14] [HIT  3x] where_predicate:false     — pg_trigger.tgisinternal = $1
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
WITH _cov_p0 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_trigger.tgrelid = trg_tbl.oid) IS TRUE) > 0, -- [ 1] HIT
    count(*) FILTER (WHERE (pg_trigger.tgrelid = trg_tbl.oid) IS FALSE) > 0 -- [ 2] HIT
  ] AS b
  FROM pg_catalog.pg_trigger
  CROSS JOIN pg_catalog.pg_class AS trg_tbl
),
_cov_p1 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (trg_tbl.relnamespace = trg_ns.oid) IS TRUE) > 0, -- [ 3] HIT
    count(*) FILTER (WHERE (trg_tbl.relnamespace = trg_ns.oid) IS FALSE) > 0 -- [ 4] HIT
  ] AS b
  FROM pg_catalog.pg_trigger
  JOIN pg_catalog.pg_class AS trg_tbl ON pg_trigger.tgrelid = trg_tbl.oid
  CROSS JOIN pg_catalog.pg_namespace AS trg_ns
),
_cov_p2 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_trigger.tgfoid = pg_proc.oid) IS TRUE) > 0, -- [ 5] HIT
    count(*) FILTER (WHERE (pg_trigger.tgfoid = pg_proc.oid) IS FALSE) > 0 -- [ 6] HIT
  ] AS b
  FROM pg_catalog.pg_trigger
  JOIN pg_catalog.pg_class AS trg_tbl ON pg_trigger.tgrelid = trg_tbl.oid
  JOIN pg_catalog.pg_namespace AS trg_ns ON trg_tbl.relnamespace = trg_ns.oid
  CROSS JOIN pg_catalog.pg_proc
),
_cov_p3 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_proc.pronamespace = proc_ns.oid) IS TRUE) > 0, -- [ 7] HIT
    count(*) FILTER (WHERE (pg_proc.pronamespace = proc_ns.oid) IS FALSE) > 0 -- [ 8] HIT
  ] AS b
  FROM pg_catalog.pg_trigger
  JOIN pg_catalog.pg_class AS trg_tbl ON pg_trigger.tgrelid = trg_tbl.oid
  JOIN pg_catalog.pg_namespace AS trg_ns ON trg_tbl.relnamespace = trg_ns.oid
  JOIN pg_catalog.pg_proc ON pg_trigger.tgfoid = pg_proc.oid
  CROSS JOIN pg_catalog.pg_namespace AS proc_ns
),
_cov_p4 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (trg_ns.nspname = ANY($1) AND pg_trigger.tgisinternal = $2) IS TRUE) > 0, -- [ 9] MISS
    count(*) FILTER (WHERE (trg_ns.nspname = ANY($1) AND pg_trigger.tgisinternal = $2) IS NOT TRUE) > 0, -- [10] HIT
    count(*) FILTER (WHERE (trg_ns.nspname = ANY($3)) IS TRUE) > 0, -- [11] HIT
    count(*) FILTER (WHERE (trg_ns.nspname = ANY($3)) IS FALSE) > 0, -- [12] HIT
    count(*) FILTER (WHERE CASE WHEN (trg_ns.nspname = ANY($4)) IS NOT FALSE THEN (pg_trigger.tgisinternal = $5) IS TRUE ELSE false END) > 0, -- [13] MISS
    count(*) FILTER (WHERE CASE WHEN (trg_ns.nspname = ANY($4)) IS NOT FALSE THEN (pg_trigger.tgisinternal = $5) IS FALSE ELSE false END) > 0 -- [14] HIT
  ] AS b
  FROM pg_catalog.pg_trigger
  JOIN pg_catalog.pg_class AS trg_tbl ON pg_trigger.tgrelid = trg_tbl.oid
  JOIN pg_catalog.pg_namespace AS trg_ns ON trg_tbl.relnamespace = trg_ns.oid
  JOIN pg_catalog.pg_proc ON pg_trigger.tgfoid = pg_proc.oid
  JOIN pg_catalog.pg_namespace AS proc_ns ON pg_proc.pronamespace = proc_ns.oid
)
SELECT _cov_p0.b || _cov_p1.b || _cov_p2.b || _cov_p3.b || _cov_p4.b
FROM _cov_p0, _cov_p1, _cov_p2, _cov_p3, _cov_p4;

-- ══ query 20 · python/pgdorm/migrate/_catalog/_from_pg.py:484 (_fetch_pass2) ══
-- coverage: 0/0 branches (100.0%) · 2 execs
--
-- application SQL:
--   SELECT cast(room_category_type_id AS TEXT), code
--   FROM core.room_category_type
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 21 · python/pgdorm/migrate/_catalog/_from_pg.py:484 (_fetch_pass2) ══
-- coverage: 0/0 branches (100.0%) · 2 execs
--
-- application SQL:
--   SELECT cast(booking_status_type_id AS TEXT), code
--   FROM core.booking_status_type
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 22 · python/pgdorm/migrate/_catalog/_from_pg.py:484 (_fetch_pass2) ══
-- coverage: 28/32 branches (87.5%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT pg_attribute.attrelid, pg_attribute.attnum, pg_attribute.attname, format_type(pg_attribute.atttypid, pg_attribute.atttypmod), pg_attribute.attnotnull, pg_attribute.attidentity, pg_attribute.attgenerated, pg_collation.collname, coll_ns.nspname AS coll_schema, type_ns.nspname AS type_schema
--   FROM pg_catalog.pg_attribute
--   JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
--   JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
--   LEFT JOIN pg_catalog.pg_type ON pg_attribute.atttypid = pg_type.oid
--   LEFT JOIN pg_catalog.pg_namespace AS type_ns ON pg_type.typnamespace = type_ns.oid
--   LEFT JOIN pg_catalog.pg_collation ON pg_attribute.attcollation = pg_collation.oid
--   LEFT JOIN pg_catalog.pg_namespace AS coll_ns ON pg_collation.collnamespace = coll_ns.oid
--   WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_attribute.attnum > $3 AND pg_attribute.attisdropped = $4
--   ORDER BY pg_attribute.attrelid ASC, pg_attribute.attnum ASC
--
-- branches (32 total):
--   [ 1] [HIT  3x] join_predicate:true       — pg_attribute.attrelid = pg_class.oid
--   [ 2] [HIT  3x] join_predicate:false      — pg_attribute.attrelid = pg_class.oid
--   [ 3] [HIT  3x] join_predicate:true       — pg_class.relnamespace = pg_namespace.oid
--   [ 4] [HIT  3x] join_predicate:false      — pg_class.relnamespace = pg_namespace.oid
--   [ 5] [HIT  3x] join_predicate:true       — pg_attribute.atttypid = pg_type.oid
--   [ 6] [HIT  3x] join_predicate:false      — pg_attribute.atttypid = pg_type.oid
--   [ 7] [HIT  3x] join_predicate:true       — pg_type.typnamespace = type_ns.oid
--   [ 8] [HIT  3x] join_predicate:false      — pg_type.typnamespace = type_ns.oid
--   [ 9] [MISS 0x] join_predicate:unknown    — pg_type.typnamespace = type_ns.oid
--   [10] [HIT  3x] join_predicate:true       — pg_attribute.attcollation = pg_collation.oid
--   [11] [HIT  3x] join_predicate:false      — pg_attribute.attcollation = pg_collation.oid
--   [12] [HIT  3x] join_predicate:true       — pg_collation.collnamespace = coll_ns.oid
--   [13] [HIT  3x] join_predicate:false      — pg_collation.collnamespace = coll_ns.oid
--   [14] [HIT  3x] join_predicate:unknown    — pg_collation.collnamespace = coll_ns.oid
--   [15] [HIT  3x] join_match:matched        — LEFT JOIN pg_type
--   [16] [MISS 0x] join_match:unmatched      — LEFT JOIN pg_type                                                                                                              (always matched)
--   [17] [HIT  3x] join_match:matched        — LEFT JOIN type_ns
--   [18] [MISS 0x] join_match:unmatched      — LEFT JOIN type_ns                                                                                                              (always matched)
--   [19] [HIT  3x] join_match:matched        — LEFT JOIN pg_collation
--   [20] [HIT  3x] join_match:unmatched      — LEFT JOIN pg_collation
--   [21] [HIT  3x] join_match:matched        — LEFT JOIN coll_ns
--   [22] [HIT  3x] join_match:unmatched      — LEFT JOIN coll_ns
--   [23] [HIT  3x] where_clause:kept         — pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_attribute.attnum > $3 AND pg_attribute.attisdropped = $4
--   [24] [HIT  3x] where_clause:filtered_out — pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_attribute.attnum > $3 AND pg_attribute.attisdropped = $4
--   [25] [HIT  3x] where_predicate:true      — pg_namespace.nspname = ANY($1)
--   [26] [HIT  3x] where_predicate:false     — pg_namespace.nspname = ANY($1)
--   [27] [HIT  3x] where_predicate:true      — pg_class.relkind = ANY($1)
--   [28] [HIT  3x] where_predicate:false     — pg_class.relkind = ANY($1)
--   [29] [HIT  3x] where_predicate:true      — pg_attribute.attnum > $1
--   [30] [HIT  3x] where_predicate:false     — pg_attribute.attnum > $1
--   [31] [HIT  3x] where_predicate:true      — pg_attribute.attisdropped = $1
--   [32] [MISS 0x] where_predicate:false     — pg_attribute.attisdropped = $1                                                                                                 (always true)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
WITH _cov_p0 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_attribute.attrelid = pg_class.oid) IS TRUE) > 0, -- [ 1] HIT
    count(*) FILTER (WHERE (pg_attribute.attrelid = pg_class.oid) IS FALSE) > 0 -- [ 2] HIT
  ] AS b
  FROM pg_catalog.pg_attribute
  CROSS JOIN pg_catalog.pg_class
),
_cov_p1 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_class.relnamespace = pg_namespace.oid) IS TRUE) > 0, -- [ 3] HIT
    count(*) FILTER (WHERE (pg_class.relnamespace = pg_namespace.oid) IS FALSE) > 0 -- [ 4] HIT
  ] AS b
  FROM pg_catalog.pg_attribute
  JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
  CROSS JOIN pg_catalog.pg_namespace
),
_cov_p2 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_attribute.atttypid = pg_type.oid) IS TRUE) > 0, -- [ 5] HIT
    count(*) FILTER (WHERE (pg_attribute.atttypid = pg_type.oid) IS FALSE) > 0 -- [ 6] HIT
  ] AS b
  FROM pg_catalog.pg_attribute
  JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
  JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
  CROSS JOIN pg_catalog.pg_type
),
_cov_p3 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_type.typnamespace = type_ns.oid) IS TRUE) > 0, -- [ 7] HIT
    count(*) FILTER (WHERE (pg_type.typnamespace = type_ns.oid) IS FALSE) > 0, -- [ 8] HIT
    count(*) FILTER (WHERE (pg_type.typnamespace = type_ns.oid) IS NULL) > 0 -- [ 9] MISS
  ] AS b
  FROM pg_catalog.pg_attribute
  JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
  JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
  LEFT JOIN pg_catalog.pg_type ON pg_attribute.atttypid = pg_type.oid
  CROSS JOIN pg_catalog.pg_namespace AS type_ns
),
_cov_p4 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_attribute.attcollation = pg_collation.oid) IS TRUE) > 0, -- [10] HIT
    count(*) FILTER (WHERE (pg_attribute.attcollation = pg_collation.oid) IS FALSE) > 0 -- [11] HIT
  ] AS b
  FROM pg_catalog.pg_attribute
  JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
  JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
  LEFT JOIN pg_catalog.pg_type ON pg_attribute.atttypid = pg_type.oid
  LEFT JOIN pg_catalog.pg_namespace AS type_ns ON pg_type.typnamespace = type_ns.oid
  CROSS JOIN pg_catalog.pg_collation
),
_cov_p5 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_collation.collnamespace = coll_ns.oid) IS TRUE) > 0, -- [12] HIT
    count(*) FILTER (WHERE (pg_collation.collnamespace = coll_ns.oid) IS FALSE) > 0, -- [13] HIT
    count(*) FILTER (WHERE (pg_collation.collnamespace = coll_ns.oid) IS NULL) > 0 -- [14] HIT
  ] AS b
  FROM pg_catalog.pg_attribute
  JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
  JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
  LEFT JOIN pg_catalog.pg_type ON pg_attribute.atttypid = pg_type.oid
  LEFT JOIN pg_catalog.pg_namespace AS type_ns ON pg_type.typnamespace = type_ns.oid
  LEFT JOIN pg_catalog.pg_collation ON pg_attribute.attcollation = pg_collation.oid
  CROSS JOIN pg_catalog.pg_namespace AS coll_ns
),
_cov_p6 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE pg_type.oid IS NOT NULL) > 0, -- [15] HIT
    count(*) FILTER (WHERE pg_type.oid IS NULL) > 0 -- [16] MISS
  ] AS b
  FROM pg_catalog.pg_attribute
  JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
  JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
  LEFT JOIN pg_catalog.pg_type ON pg_attribute.atttypid = pg_type.oid
),
_cov_p7 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE type_ns.oid IS NOT NULL) > 0, -- [17] HIT
    count(*) FILTER (WHERE type_ns.oid IS NULL) > 0 -- [18] MISS
  ] AS b
  FROM pg_catalog.pg_attribute
  JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
  JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
  LEFT JOIN pg_catalog.pg_type ON pg_attribute.atttypid = pg_type.oid
  LEFT JOIN pg_catalog.pg_namespace AS type_ns ON pg_type.typnamespace = type_ns.oid
),
_cov_p8 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE pg_collation.oid IS NOT NULL) > 0, -- [19] HIT
    count(*) FILTER (WHERE pg_collation.oid IS NULL) > 0 -- [20] HIT
  ] AS b
  FROM pg_catalog.pg_attribute
  JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
  JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
  LEFT JOIN pg_catalog.pg_type ON pg_attribute.atttypid = pg_type.oid
  LEFT JOIN pg_catalog.pg_namespace AS type_ns ON pg_type.typnamespace = type_ns.oid
  LEFT JOIN pg_catalog.pg_collation ON pg_attribute.attcollation = pg_collation.oid
),
_cov_p9 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE coll_ns.oid IS NOT NULL) > 0, -- [21] HIT
    count(*) FILTER (WHERE coll_ns.oid IS NULL) > 0 -- [22] HIT
  ] AS b
  FROM pg_catalog.pg_attribute
  JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
  JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
  LEFT JOIN pg_catalog.pg_type ON pg_attribute.atttypid = pg_type.oid
  LEFT JOIN pg_catalog.pg_namespace AS type_ns ON pg_type.typnamespace = type_ns.oid
  LEFT JOIN pg_catalog.pg_collation ON pg_attribute.attcollation = pg_collation.oid
  LEFT JOIN pg_catalog.pg_namespace AS coll_ns ON pg_collation.collnamespace = coll_ns.oid
),
_cov_p10 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_attribute.attnum > $3 AND pg_attribute.attisdropped = $4) IS TRUE) > 0, -- [23] HIT
    count(*) FILTER (WHERE (pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_attribute.attnum > $3 AND pg_attribute.attisdropped = $4) IS NOT TRUE) > 0, -- [24] HIT
    count(*) FILTER (WHERE (pg_namespace.nspname = ANY($5)) IS TRUE) > 0, -- [25] HIT
    count(*) FILTER (WHERE (pg_namespace.nspname = ANY($5)) IS FALSE) > 0, -- [26] HIT
    count(*) FILTER (WHERE CASE WHEN (pg_namespace.nspname = ANY($6)) IS NOT FALSE THEN (pg_class.relkind = ANY($7)) IS TRUE ELSE false END) > 0, -- [27] HIT
    count(*) FILTER (WHERE CASE WHEN (pg_namespace.nspname = ANY($6)) IS NOT FALSE THEN (pg_class.relkind = ANY($7)) IS FALSE ELSE false END) > 0, -- [28] HIT
    count(*) FILTER (WHERE CASE WHEN ((pg_namespace.nspname = ANY($6)) IS NOT FALSE) AND ((pg_class.relkind = ANY($8)) IS NOT FALSE) THEN (pg_attribute.attnum > $9) IS TRUE ELSE false END) > 0, -- [29] HIT
    count(*) FILTER (WHERE CASE WHEN ((pg_namespace.nspname = ANY($6)) IS NOT FALSE) AND ((pg_class.relkind = ANY($8)) IS NOT FALSE) THEN (pg_attribute.attnum > $9) IS FALSE ELSE false END) > 0, -- [30] HIT
    count(*) FILTER (WHERE CASE WHEN (((pg_namespace.nspname = ANY($6)) IS NOT FALSE) AND ((pg_class.relkind = ANY($8)) IS NOT FALSE)) AND ((pg_attribute.attnum > $10) IS NOT FALSE) THEN (pg_attribute.attisdropped = $11) IS TRUE ELSE false END) > 0, -- [31] HIT
    count(*) FILTER (WHERE CASE WHEN (((pg_namespace.nspname = ANY($6)) IS NOT FALSE) AND ((pg_class.relkind = ANY($8)) IS NOT FALSE)) AND ((pg_attribute.attnum > $10) IS NOT FALSE) THEN (pg_attribute.attisdropped = $11) IS FALSE ELSE false END) > 0 -- [32] MISS
  ] AS b
  FROM pg_catalog.pg_attribute
  JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
  JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
  LEFT JOIN pg_catalog.pg_type ON pg_attribute.atttypid = pg_type.oid
  LEFT JOIN pg_catalog.pg_namespace AS type_ns ON pg_type.typnamespace = type_ns.oid
  LEFT JOIN pg_catalog.pg_collation ON pg_attribute.attcollation = pg_collation.oid
  LEFT JOIN pg_catalog.pg_namespace AS coll_ns ON pg_collation.collnamespace = coll_ns.oid
)
SELECT _cov_p0.b || _cov_p1.b || _cov_p2.b || _cov_p3.b || _cov_p4.b || _cov_p5.b || _cov_p6.b || _cov_p7.b || _cov_p8.b || _cov_p9.b || _cov_p10.b
FROM _cov_p0, _cov_p1, _cov_p2, _cov_p3, _cov_p4, _cov_p5, _cov_p6, _cov_p7, _cov_p8, _cov_p9, _cov_p10;

-- ══ query 23 · python/pgdorm/migrate/_catalog/_from_pg.py:484 (_fetch_pass2) ══
-- coverage: 0/6 branches (0.0%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT pg_partitioned_table.partrelid, pg_partitioned_table.partstrat, pg_partitioned_table.partattrs, pg_get_partkeydef(pg_partitioned_table.partrelid)
--   FROM pg_catalog.pg_partitioned_table
--   JOIN pg_catalog.pg_class ON pg_partitioned_table.partrelid = pg_class.oid
--   JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
--   WHERE pg_namespace.nspname = ANY($1)
--
-- branches (6 total):
--   [ 1] [MISS 0x] join_predicate:true   — pg_partitioned_table.partrelid = pg_class.oid  (never evaluated)
--   [ 2] [MISS 0x] join_predicate:false  — pg_partitioned_table.partrelid = pg_class.oid  (never evaluated)
--   [ 3] [MISS 0x] join_predicate:true   — pg_class.relnamespace = pg_namespace.oid       (never evaluated)
--   [ 4] [MISS 0x] join_predicate:false  — pg_class.relnamespace = pg_namespace.oid       (never evaluated)
--   [ 5] [MISS 0x] where_predicate:true  — pg_namespace.nspname = ANY($1)                 (never evaluated)
--   [ 6] [MISS 0x] where_predicate:false — pg_namespace.nspname = ANY($1)                 (never evaluated)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
WITH _cov_p0 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_partitioned_table.partrelid = pg_class.oid) IS TRUE) > 0, -- [ 1] MISS
    count(*) FILTER (WHERE (pg_partitioned_table.partrelid = pg_class.oid) IS FALSE) > 0 -- [ 2] MISS
  ] AS b
  FROM pg_catalog.pg_partitioned_table
  CROSS JOIN pg_catalog.pg_class
),
_cov_p1 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_class.relnamespace = pg_namespace.oid) IS TRUE) > 0, -- [ 3] MISS
    count(*) FILTER (WHERE (pg_class.relnamespace = pg_namespace.oid) IS FALSE) > 0 -- [ 4] MISS
  ] AS b
  FROM pg_catalog.pg_partitioned_table
  JOIN pg_catalog.pg_class ON pg_partitioned_table.partrelid = pg_class.oid
  CROSS JOIN pg_catalog.pg_namespace
),
_cov_p2 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_namespace.nspname = ANY($1)) IS TRUE) > 0, -- [ 5] MISS
    count(*) FILTER (WHERE (pg_namespace.nspname = ANY($1)) IS FALSE) > 0 -- [ 6] MISS
  ] AS b
  FROM pg_catalog.pg_partitioned_table
  JOIN pg_catalog.pg_class ON pg_partitioned_table.partrelid = pg_class.oid
  JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
)
SELECT _cov_p0.b || _cov_p1.b || _cov_p2.b
FROM _cov_p0, _cov_p1, _cov_p2;

-- ══ query 24 · python/pgdorm/migrate/_catalog/_from_pg.py:484 (_fetch_pass2) ══
-- coverage: 0/0 branches (100.0%) · 2 execs
--
-- application SQL:
--   SELECT cast(loyalty_tier_type_id AS TEXT), code
--   FROM core.loyalty_tier_type
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 25 · python/pgdorm/migrate/_catalog/_from_pg.py:484 (_fetch_pass2) ══
-- coverage: 8/8 branches (100.0%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT pg_index.indrelid, idx_rel.relname, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_index.indnullsnotdistinct, idx_rel.reloptions, pg_get_indexdef(pg_index.indexrelid)
--   FROM pg_catalog.pg_index
--   JOIN pg_catalog.pg_class AS tbl_rel ON pg_index.indrelid = tbl_rel.oid
--   JOIN pg_catalog.pg_namespace ON tbl_rel.relnamespace = pg_namespace.oid
--   JOIN pg_catalog.pg_class AS idx_rel ON pg_index.indexrelid = idx_rel.oid
--   WHERE pg_namespace.nspname = ANY($1)
--
-- branches (8 total):
--   [ 1] [HIT  3x] join_predicate:true   — pg_index.indrelid = tbl_rel.oid
--   [ 2] [HIT  3x] join_predicate:false  — pg_index.indrelid = tbl_rel.oid
--   [ 3] [HIT  3x] join_predicate:true   — tbl_rel.relnamespace = pg_namespace.oid
--   [ 4] [HIT  3x] join_predicate:false  — tbl_rel.relnamespace = pg_namespace.oid
--   [ 5] [HIT  3x] join_predicate:true   — pg_index.indexrelid = idx_rel.oid
--   [ 6] [HIT  3x] join_predicate:false  — pg_index.indexrelid = idx_rel.oid
--   [ 7] [HIT  3x] where_predicate:true  — pg_namespace.nspname = ANY($1)
--   [ 8] [HIT  3x] where_predicate:false — pg_namespace.nspname = ANY($1)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
WITH _cov_p0 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_index.indrelid = tbl_rel.oid) IS TRUE) > 0, -- [ 1] HIT
    count(*) FILTER (WHERE (pg_index.indrelid = tbl_rel.oid) IS FALSE) > 0 -- [ 2] HIT
  ] AS b
  FROM pg_catalog.pg_index
  CROSS JOIN pg_catalog.pg_class AS tbl_rel
),
_cov_p1 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (tbl_rel.relnamespace = pg_namespace.oid) IS TRUE) > 0, -- [ 3] HIT
    count(*) FILTER (WHERE (tbl_rel.relnamespace = pg_namespace.oid) IS FALSE) > 0 -- [ 4] HIT
  ] AS b
  FROM pg_catalog.pg_index
  JOIN pg_catalog.pg_class AS tbl_rel ON pg_index.indrelid = tbl_rel.oid
  CROSS JOIN pg_catalog.pg_namespace
),
_cov_p2 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_index.indexrelid = idx_rel.oid) IS TRUE) > 0, -- [ 5] HIT
    count(*) FILTER (WHERE (pg_index.indexrelid = idx_rel.oid) IS FALSE) > 0 -- [ 6] HIT
  ] AS b
  FROM pg_catalog.pg_index
  JOIN pg_catalog.pg_class AS tbl_rel ON pg_index.indrelid = tbl_rel.oid
  JOIN pg_catalog.pg_namespace ON tbl_rel.relnamespace = pg_namespace.oid
  CROSS JOIN pg_catalog.pg_class AS idx_rel
),
_cov_p3 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_namespace.nspname = ANY($1)) IS TRUE) > 0, -- [ 7] HIT
    count(*) FILTER (WHERE (pg_namespace.nspname = ANY($1)) IS FALSE) > 0 -- [ 8] HIT
  ] AS b
  FROM pg_catalog.pg_index
  JOIN pg_catalog.pg_class AS tbl_rel ON pg_index.indrelid = tbl_rel.oid
  JOIN pg_catalog.pg_namespace ON tbl_rel.relnamespace = pg_namespace.oid
  JOIN pg_catalog.pg_class AS idx_rel ON pg_index.indexrelid = idx_rel.oid
)
SELECT _cov_p0.b || _cov_p1.b || _cov_p2.b || _cov_p3.b
FROM _cov_p0, _cov_p1, _cov_p2, _cov_p3;

-- ══ query 26 · python/pgdorm/migrate/_catalog/_from_pg.py:484 (_fetch_pass2) ══
-- coverage: 0/2 branches (0.0%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT schemaname, tablename, policyname, permissive, roles, cmd, qual, with_check
--   FROM pg_catalog.pg_policies
--   WHERE schemaname = ANY($1)
--
-- branches (2 total):
--   [ 1] [MISS 0x] where_predicate:true  — schemaname = ANY($1)  (never evaluated)
--   [ 2] [MISS 0x] where_predicate:false — schemaname = ANY($1)  (never evaluated)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (schemaname = ANY($1)) IS TRUE) > 0, -- [ 1] MISS
  count(*) FILTER (WHERE (schemaname = ANY($1)) IS FALSE) > 0 -- [ 2] MISS
]
FROM pg_catalog.pg_policies;

-- ══ query 27 · python/pgdorm/migrate/_catalog/_from_pg.py:484 (_fetch_pass2) ══
-- coverage: 18/19 branches (94.7%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT pg_constraint.conrelid, pg_constraint.conname, pg_constraint.contype, pg_constraint.conkey, pg_constraint.confrelid, pg_constraint.confkey, pg_constraint.convalidated, pg_constraint.conenforced, pg_constraint.condeferrable, pg_constraint.condeferred, pg_constraint.conperiod, pg_get_constraintdef(pg_constraint.oid, $1), ref_ns.nspname AS ref_schema, ref_cls.relname AS ref_table
--   FROM pg_catalog.pg_constraint
--   JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
--   JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
--   LEFT JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
--   LEFT JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
--   WHERE pg_namespace.nspname = ANY($2) AND pg_constraint.conparentid = $3
--
-- branches (19 total):
--   [ 1] [HIT  3x] join_predicate:true       — pg_constraint.conrelid = pg_class.oid
--   [ 2] [HIT  3x] join_predicate:false      — pg_constraint.conrelid = pg_class.oid
--   [ 3] [HIT  3x] join_predicate:true       — pg_class.relnamespace = pg_namespace.oid
--   [ 4] [HIT  3x] join_predicate:false      — pg_class.relnamespace = pg_namespace.oid
--   [ 5] [HIT  3x] join_predicate:true       — pg_constraint.confrelid = ref_cls.oid
--   [ 6] [HIT  3x] join_predicate:false      — pg_constraint.confrelid = ref_cls.oid
--   [ 7] [HIT  3x] join_predicate:true       — ref_cls.relnamespace = ref_ns.oid
--   [ 8] [HIT  3x] join_predicate:false      — ref_cls.relnamespace = ref_ns.oid
--   [ 9] [HIT  3x] join_predicate:unknown    — ref_cls.relnamespace = ref_ns.oid
--   [10] [HIT  3x] join_match:matched        — LEFT JOIN ref_cls
--   [11] [HIT  3x] join_match:unmatched      — LEFT JOIN ref_cls
--   [12] [HIT  3x] join_match:matched        — LEFT JOIN ref_ns
--   [13] [HIT  3x] join_match:unmatched      — LEFT JOIN ref_ns
--   [14] [HIT  3x] where_clause:kept         — pg_namespace.nspname = ANY($1) AND pg_constraint.conparentid = $2
--   [15] [HIT  3x] where_clause:filtered_out — pg_namespace.nspname = ANY($1) AND pg_constraint.conparentid = $2
--   [16] [HIT  3x] where_predicate:true      — pg_namespace.nspname = ANY($1)
--   [17] [HIT  3x] where_predicate:false     — pg_namespace.nspname = ANY($1)
--   [18] [HIT  3x] where_predicate:true      — pg_constraint.conparentid = $1
--   [19] [MISS 0x] where_predicate:false     — pg_constraint.conparentid = $1                                     (always true)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
WITH _cov_p0 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_constraint.conrelid = pg_class.oid) IS TRUE) > 0, -- [ 1] HIT
    count(*) FILTER (WHERE (pg_constraint.conrelid = pg_class.oid) IS FALSE) > 0 -- [ 2] HIT
  ] AS b
  FROM pg_catalog.pg_constraint
  CROSS JOIN pg_catalog.pg_class
),
_cov_p1 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_class.relnamespace = pg_namespace.oid) IS TRUE) > 0, -- [ 3] HIT
    count(*) FILTER (WHERE (pg_class.relnamespace = pg_namespace.oid) IS FALSE) > 0 -- [ 4] HIT
  ] AS b
  FROM pg_catalog.pg_constraint
  JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
  CROSS JOIN pg_catalog.pg_namespace
),
_cov_p2 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_constraint.confrelid = ref_cls.oid) IS TRUE) > 0, -- [ 5] HIT
    count(*) FILTER (WHERE (pg_constraint.confrelid = ref_cls.oid) IS FALSE) > 0 -- [ 6] HIT
  ] AS b
  FROM pg_catalog.pg_constraint
  JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
  JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
  CROSS JOIN pg_catalog.pg_class AS ref_cls
),
_cov_p3 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (ref_cls.relnamespace = ref_ns.oid) IS TRUE) > 0, -- [ 7] HIT
    count(*) FILTER (WHERE (ref_cls.relnamespace = ref_ns.oid) IS FALSE) > 0, -- [ 8] HIT
    count(*) FILTER (WHERE (ref_cls.relnamespace = ref_ns.oid) IS NULL) > 0 -- [ 9] HIT
  ] AS b
  FROM pg_catalog.pg_constraint
  JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
  JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
  LEFT JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
  CROSS JOIN pg_catalog.pg_namespace AS ref_ns
),
_cov_p4 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE ref_cls.oid IS NOT NULL) > 0, -- [10] HIT
    count(*) FILTER (WHERE ref_cls.oid IS NULL) > 0 -- [11] HIT
  ] AS b
  FROM pg_catalog.pg_constraint
  JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
  JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
  LEFT JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
),
_cov_p5 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE ref_ns.oid IS NOT NULL) > 0, -- [12] HIT
    count(*) FILTER (WHERE ref_ns.oid IS NULL) > 0 -- [13] HIT
  ] AS b
  FROM pg_catalog.pg_constraint
  JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
  JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
  LEFT JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
  LEFT JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
),
_cov_p6 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_namespace.nspname = ANY($1) AND pg_constraint.conparentid = $2) IS TRUE) > 0, -- [14] HIT
    count(*) FILTER (WHERE (pg_namespace.nspname = ANY($1) AND pg_constraint.conparentid = $2) IS NOT TRUE) > 0, -- [15] HIT
    count(*) FILTER (WHERE (pg_namespace.nspname = ANY($3)) IS TRUE) > 0, -- [16] HIT
    count(*) FILTER (WHERE (pg_namespace.nspname = ANY($3)) IS FALSE) > 0, -- [17] HIT
    count(*) FILTER (WHERE CASE WHEN (pg_namespace.nspname = ANY($4)) IS NOT FALSE THEN (pg_constraint.conparentid = $5) IS TRUE ELSE false END) > 0, -- [18] HIT
    count(*) FILTER (WHERE CASE WHEN (pg_namespace.nspname = ANY($4)) IS NOT FALSE THEN (pg_constraint.conparentid = $5) IS FALSE ELSE false END) > 0 -- [19] MISS
  ] AS b
  FROM pg_catalog.pg_constraint
  JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
  JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
  LEFT JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
  LEFT JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
)
SELECT _cov_p0.b || _cov_p1.b || _cov_p2.b || _cov_p3.b || _cov_p4.b || _cov_p5.b || _cov_p6.b
FROM _cov_p0, _cov_p1, _cov_p2, _cov_p3, _cov_p4, _cov_p5, _cov_p6;

-- ══ query 28 · python/pgdorm/migrate/_catalog/_from_pg.py:484 (_fetch_pass2) ══
-- coverage: 0/0 branches (100.0%) · 2 execs
--
-- application SQL:
--   SELECT cast(species_type_id AS TEXT), code
--   FROM core.species_type
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 29 · python/pgdorm/migrate/_catalog/_from_pg.py:484 (_fetch_pass2) ══
-- coverage: 6/6 branches (100.0%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT pg_attrdef.adrelid, pg_attrdef.adnum, pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
--   FROM pg_catalog.pg_attrdef
--   JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
--   JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
--   WHERE pg_namespace.nspname = ANY($1)
--
-- branches (6 total):
--   [ 1] [HIT  3x] join_predicate:true   — pg_attrdef.adrelid = pg_class.oid
--   [ 2] [HIT  3x] join_predicate:false  — pg_attrdef.adrelid = pg_class.oid
--   [ 3] [HIT  3x] join_predicate:true   — pg_class.relnamespace = pg_namespace.oid
--   [ 4] [HIT  3x] join_predicate:false  — pg_class.relnamespace = pg_namespace.oid
--   [ 5] [HIT  3x] where_predicate:true  — pg_namespace.nspname = ANY($1)
--   [ 6] [HIT  3x] where_predicate:false — pg_namespace.nspname = ANY($1)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
WITH _cov_p0 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_attrdef.adrelid = pg_class.oid) IS TRUE) > 0, -- [ 1] HIT
    count(*) FILTER (WHERE (pg_attrdef.adrelid = pg_class.oid) IS FALSE) > 0 -- [ 2] HIT
  ] AS b
  FROM pg_catalog.pg_attrdef
  CROSS JOIN pg_catalog.pg_class
),
_cov_p1 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_class.relnamespace = pg_namespace.oid) IS TRUE) > 0, -- [ 3] HIT
    count(*) FILTER (WHERE (pg_class.relnamespace = pg_namespace.oid) IS FALSE) > 0 -- [ 4] HIT
  ] AS b
  FROM pg_catalog.pg_attrdef
  JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
  CROSS JOIN pg_catalog.pg_namespace
),
_cov_p2 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE (pg_namespace.nspname = ANY($1)) IS TRUE) > 0, -- [ 5] HIT
    count(*) FILTER (WHERE (pg_namespace.nspname = ANY($1)) IS FALSE) > 0 -- [ 6] HIT
  ] AS b
  FROM pg_catalog.pg_attrdef
  JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
  JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
)
SELECT _cov_p0.b || _cov_p1.b || _cov_p2.b
FROM _cov_p0, _cov_p1, _cov_p2;

-- ══ query 30 · python/pgdorm/migrate/_exec/_ledger.py:318 (_run) ══
-- coverage: 5/11 branches (45.5%) · 4 execs · timing: before_main
--
-- application SQL:
--   UPDATE _pgdm.migration_record
--   SET
--     migration_status_type_id = $1,
--     finished_at = now(),
--     locked_by = $2,
--     lease_expires_at = $3,
--     error_detail = $4
--   WHERE target_schema = $5 AND migration_status_type_id = $6 AND lease_expires_at < now()
--   RETURNING migration_record_id, backend_pid, backend_start
--
-- branches (11 total):
--   [ 1] [MISS 0x] dml_match:non_zero_rows   — UPDATE migration_record                                                            (always zero_rows)
--   [ 2] [HIT  4x] dml_match:zero_rows       — UPDATE migration_record
--   [ 3] [MISS 0x] where_clause:kept         — target_schema = $1 AND migration_status_type_id = $2 AND lease_expires_at < now()  (always filtered_out)
--   [ 4] [HIT  4x] where_clause:filtered_out — target_schema = $1 AND migration_status_type_id = $2 AND lease_expires_at < now()
--   [ 5] [HIT  2x] where_predicate:true      — target_schema = $1
--   [ 6] [HIT  4x] where_predicate:false     — target_schema = $1
--   [ 7] [MISS 0x] where_predicate:true      — migration_status_type_id = $1                                                      (always false)
--   [ 8] [HIT  2x] where_predicate:false     — migration_status_type_id = $1
--   [ 9] [MISS 0x] where_predicate:true      — lease_expires_at < now()                                                           (never evaluated)
--   [10] [MISS 0x] where_predicate:false     — lease_expires_at < now()                                                           (never evaluated)
--   [11] [MISS 0x] where_predicate:unknown   — lease_expires_at < now()                                                           (never evaluated)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (target_schema = $1 AND migration_status_type_id = $2 AND lease_expires_at < now()) IS TRUE) > 0, -- [ 3] MISS
  count(*) FILTER (WHERE (target_schema = $1 AND migration_status_type_id = $2 AND lease_expires_at < now()) IS NOT TRUE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE (target_schema = $3) IS TRUE) > 0, -- [ 5] HIT
  count(*) FILTER (WHERE (target_schema = $3) IS FALSE) > 0, -- [ 6] HIT
  count(*) FILTER (WHERE CASE WHEN (target_schema = $4) IS NOT FALSE THEN (migration_status_type_id = $5) IS TRUE ELSE false END) > 0, -- [ 7] MISS
  count(*) FILTER (WHERE CASE WHEN (target_schema = $4) IS NOT FALSE THEN (migration_status_type_id = $5) IS FALSE ELSE false END) > 0, -- [ 8] HIT
  count(*) FILTER (WHERE CASE WHEN ((target_schema = $4) IS NOT FALSE) AND ((migration_status_type_id = $6) IS NOT FALSE) THEN (lease_expires_at < now()) IS TRUE ELSE false END) > 0, -- [ 9] MISS
  count(*) FILTER (WHERE CASE WHEN ((target_schema = $4) IS NOT FALSE) AND ((migration_status_type_id = $6) IS NOT FALSE) THEN (lease_expires_at < now()) IS FALSE ELSE false END) > 0, -- [10] MISS
  count(*) FILTER (WHERE CASE WHEN ((target_schema = $4) IS NOT FALSE) AND ((migration_status_type_id = $6) IS NOT FALSE) THEN (lease_expires_at < now()) IS NULL ELSE false END) > 0 -- [11] MISS
]
FROM _pgdm.migration_record;

-- ══ query 31 · python/pgdorm/migrate/_exec/_ledger.py:318 (_run) ══
-- coverage: 1/2 branches (50.0%) · 1 exec · timing: read_only
--
-- application SQL:
--   SELECT DISTINCT ON (migration_status_type_id) migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, managed_roles, before_snapshot_hash, after_snapshot_hash, snapshot_verified, locked_by, lease_expires_at, backend_pid, backend_start, started_at, finished_at, duration_ms, error_detail
--   FROM _pgdm.migration_record
--   WHERE target_schema = $1
--   ORDER BY migration_status_type_id ASC, migration_record_id DESC
--
-- branches (2 total):
--   [ 1] [MISS 0x] where_predicate:true  — target_schema = $1  (always false)
--   [ 2] [HIT  1x] where_predicate:false — target_schema = $1
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (target_schema = $1) IS TRUE) > 0, -- [ 1] MISS
  count(*) FILTER (WHERE (target_schema = $1) IS FALSE) > 0 -- [ 2] HIT
]
FROM _pgdm.migration_record;

-- ══ query 32 · python/pgdorm/migrate/_exec/_ledger.py:339 (_acquire_fast_1rtt) ══
-- coverage: 0/0 branches (100.0%) · 2 execs
--
-- application SQL:
--   INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
--   VALUES (currval(pg_get_serial_sequence($1, $2)), $3, $4, $5, $6)
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 33 · python/pgdorm/migrate/_exec/_ledger.py:339 (_acquire_fast_1rtt) ══
-- coverage: 0/0 branches (100.0%) · 2 execs
--
-- application SQL:
--   INSERT INTO _pgdm.migration_record (target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, managed_roles, before_snapshot_hash, after_snapshot_hash, snapshot_verified, locked_by, lease_expires_at, backend_pid, backend_start, finished_at, duration_ms, error_detail)
--   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, now() + $14, pg_backend_pid(), (
--     SELECT pg_stat_activity.backend_start
--     FROM pg_catalog.pg_stat_activity
--     WHERE pg_stat_activity.pid = pg_backend_pid()
--   ), $15, $16, $17)
--   RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, managed_roles, before_snapshot_hash, after_snapshot_hash, snapshot_verified, locked_by, lease_expires_at, backend_pid, backend_start, started_at, finished_at, duration_ms, error_detail
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 34 · python/pgdorm/migrate/_exec/_ledger.py:476 (complete_migration) ══
-- coverage: 5/6 branches (83.3%) · 1 exec · timing: before_main
--
-- application SQL:
--   INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, duration_ms, detail)
--   SELECT migration_record_id, cast($1 AS INTEGER), cast($2 AS INTEGER), cast(NULL AS TEXT)
--   FROM _pgdm.migration_record
--   WHERE migration_record_id = $3 AND finished_at IS NOT DISTINCT FROM now()
--
-- branches (6 total):
--   [ 1] [HIT  1x] where_clause:kept         — migration_record_id = $1 AND finished_at IS NOT DISTINCT FROM now()
--   [ 2] [HIT  1x] where_clause:filtered_out — migration_record_id = $1 AND finished_at IS NOT DISTINCT FROM now()
--   [ 3] [HIT  1x] where_predicate:true      — migration_record_id = $1
--   [ 4] [HIT  1x] where_predicate:false     — migration_record_id = $1
--   [ 5] [HIT  1x] where_predicate:true      — finished_at IS NOT DISTINCT FROM now()
--   [ 6] [MISS 0x] where_predicate:false     — finished_at IS NOT DISTINCT FROM now()                               (always true)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (migration_record_id = $1 AND finished_at IS NOT DISTINCT FROM now()) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (migration_record_id = $1 AND finished_at IS NOT DISTINCT FROM now()) IS NOT TRUE) > 0, -- [ 2] HIT
  count(*) FILTER (WHERE (migration_record_id = $2) IS TRUE) > 0, -- [ 3] HIT
  count(*) FILTER (WHERE (migration_record_id = $2) IS FALSE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE CASE WHEN (migration_record_id = $3) IS NOT FALSE THEN (finished_at IS NOT DISTINCT FROM now()) IS TRUE ELSE false END) > 0, -- [ 5] HIT
  count(*) FILTER (WHERE CASE WHEN (migration_record_id = $3) IS NOT FALSE THEN (finished_at IS NOT DISTINCT FROM now()) IS FALSE ELSE false END) > 0 -- [ 6] MISS
]
FROM _pgdm.migration_record;

-- ══ query 35 · python/pgdorm/migrate/_exec/_ledger.py:476 (complete_migration) ══
-- coverage: 6/8 branches (75.0%) · 2 execs · timing: before_main
--
-- application SQL:
--   UPDATE _pgdm.migration_record
--   SET
--     migration_status_type_id = $1,
--     finished_at = now(),
--     locked_by = $2,
--     lease_expires_at = $3,
--     duration_ms = $4,
--     snapshot_verified = $5,
--     error_detail = $6,
--     after_snapshot_hash = $7
--   WHERE migration_record_id = $8 AND migration_status_type_id = $9
--   RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, managed_roles, before_snapshot_hash, after_snapshot_hash, snapshot_verified, locked_by, lease_expires_at, backend_pid, backend_start, started_at, finished_at, duration_ms, error_detail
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
  count(*) FILTER (WHERE (migration_record_id = $3) IS TRUE) > 0, -- [ 5] HIT
  count(*) FILTER (WHERE (migration_record_id = $3) IS FALSE) > 0, -- [ 6] HIT
  count(*) FILTER (WHERE CASE WHEN (migration_record_id = $4) IS NOT FALSE THEN (migration_status_type_id = $5) IS TRUE ELSE false END) > 0, -- [ 7] HIT
  count(*) FILTER (WHERE CASE WHEN (migration_record_id = $4) IS NOT FALSE THEN (migration_status_type_id = $5) IS FALSE ELSE false END) > 0 -- [ 8] MISS
]
FROM _pgdm.migration_record;

-- ══ query 36 · python/pgdorm/migrate/_exec/_ledger.py:476 (complete_migration) ══
-- coverage: 5/6 branches (83.3%) · 1 exec · timing: before_main
--
-- application SQL:
--   INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, duration_ms, detail)
--   SELECT migration_record_id, cast($1 AS INTEGER), cast(NULL AS INTEGER), cast(NULL AS TEXT)
--   FROM _pgdm.migration_record
--   WHERE migration_record_id = $2 AND finished_at IS NOT DISTINCT FROM now()
--
-- branches (6 total):
--   [ 1] [HIT  1x] where_clause:kept         — migration_record_id = $1 AND finished_at IS NOT DISTINCT FROM now()
--   [ 2] [HIT  1x] where_clause:filtered_out — migration_record_id = $1 AND finished_at IS NOT DISTINCT FROM now()
--   [ 3] [HIT  1x] where_predicate:true      — migration_record_id = $1
--   [ 4] [HIT  1x] where_predicate:false     — migration_record_id = $1
--   [ 5] [HIT  1x] where_predicate:true      — finished_at IS NOT DISTINCT FROM now()
--   [ 6] [MISS 0x] where_predicate:false     — finished_at IS NOT DISTINCT FROM now()                               (always true)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (migration_record_id = $1 AND finished_at IS NOT DISTINCT FROM now()) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (migration_record_id = $1 AND finished_at IS NOT DISTINCT FROM now()) IS NOT TRUE) > 0, -- [ 2] HIT
  count(*) FILTER (WHERE (migration_record_id = $2) IS TRUE) > 0, -- [ 3] HIT
  count(*) FILTER (WHERE (migration_record_id = $2) IS FALSE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE CASE WHEN (migration_record_id = $3) IS NOT FALSE THEN (finished_at IS NOT DISTINCT FROM now()) IS TRUE ELSE false END) > 0, -- [ 5] HIT
  count(*) FILTER (WHERE CASE WHEN (migration_record_id = $3) IS NOT FALSE THEN (finished_at IS NOT DISTINCT FROM now()) IS FALSE ELSE false END) > 0 -- [ 6] MISS
]
FROM _pgdm.migration_record;

-- ══ query 37 · python/pgdorm/migrate/_exec/_ledger_queries.py:115 (latest_applied) ══
-- coverage: 5/6 branches (83.3%) · 1 exec · timing: read_only
--
-- application SQL:
--   SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, managed_roles, before_snapshot_hash, after_snapshot_hash, snapshot_verified, locked_by, lease_expires_at, backend_pid, backend_start, started_at, finished_at, duration_ms, error_detail
--   FROM _pgdm.migration_record
--   WHERE target_schema = $1 AND migration_status_type_id = $2
--   ORDER BY migration_record_id DESC
--   LIMIT $3
--
-- branches (6 total):
--   [ 1] [HIT  1x] where_clause:kept         — target_schema = $1 AND migration_status_type_id = $2
--   [ 2] [HIT  1x] where_clause:filtered_out — target_schema = $1 AND migration_status_type_id = $2
--   [ 3] [HIT  1x] where_predicate:true      — target_schema = $1
--   [ 4] [HIT  1x] where_predicate:false     — target_schema = $1
--   [ 5] [HIT  1x] where_predicate:true      — migration_status_type_id = $1
--   [ 6] [MISS 0x] where_predicate:false     — migration_status_type_id = $1                         (always true)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (target_schema = $1 AND migration_status_type_id = $2) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (target_schema = $1 AND migration_status_type_id = $2) IS NOT TRUE) > 0, -- [ 2] HIT
  count(*) FILTER (WHERE (target_schema = $3) IS TRUE) > 0, -- [ 3] HIT
  count(*) FILTER (WHERE (target_schema = $3) IS FALSE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE CASE WHEN (target_schema = $4) IS NOT FALSE THEN (migration_status_type_id = $5) IS TRUE ELSE false END) > 0, -- [ 5] HIT
  count(*) FILTER (WHERE CASE WHEN (target_schema = $4) IS NOT FALSE THEN (migration_status_type_id = $5) IS FALSE ELSE false END) > 0 -- [ 6] MISS
]
FROM _pgdm.migration_record;

-- ══ query 38 · python/pgdorm/migrate/_exec/_tx_batch.py:186 (_exec_pipelined_attempt) ══
-- coverage: 0/0 branches (100.0%) · 1 exec
--
-- application SQL:
--   SELECT set_config($1, $2, $3), set_config($4, $5, $6), set_config($7, $8, $9), pg_advisory_xact_lock(hashtext($10)), pg_advisory_xact_lock(hashtext($11)), pg_advisory_xact_lock(hashtext($12))
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 39 · python/pgdorm/migrate/_exec/_tx_batch.py:186 (_exec_pipelined_attempt) ══
-- coverage: 0/0 branches (100.0%) · 1 exec
--
-- application SQL:
--   INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
--   VALUES ($1, $2, $3, $4, $5)
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 40 · python/pgdorm/migrate/_exec/_tx_batch.py:186 (_exec_pipelined_attempt) ══
-- coverage: 0/0 branches (100.0%) · 1 exec
--
-- application SQL:
--   INSERT INTO _pgdm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms, error_detail)
--   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 41 · python/pgdorm/migrate/_exec/_upgrade.py:253 (_fetch_history_and_live_fks) ══
-- coverage: 2/2 branches (100.0%) · 1 exec · timing: read_only
--
-- application SQL:
--   SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, managed_roles, before_snapshot_hash, after_snapshot_hash, snapshot_verified, locked_by, lease_expires_at, backend_pid, backend_start, started_at, finished_at, duration_ms, error_detail
--   FROM _pgdm.migration_record
--   WHERE target_schema = $1
--   ORDER BY migration_record_id ASC
--
-- branches (2 total):
--   [ 1] [HIT  1x] where_predicate:true  — target_schema = $1
--   [ 2] [HIT  1x] where_predicate:false — target_schema = $1
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (target_schema = $1) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (target_schema = $1) IS FALSE) > 0 -- [ 2] HIT
]
FROM _pgdm.migration_record;
