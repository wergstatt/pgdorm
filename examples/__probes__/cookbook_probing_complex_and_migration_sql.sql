-- pgdorm coverage probes · example `cookbook_probing_complex_and_migration_sql`
-- Captured live from PostgreSQL by tests/docs/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/docs/test_examples.py --update-examples
-- summary: 87/106 branches (82.1%) · 31 queries · 11 branchless · 1 unprobeable · 0 probe errors

-- ══ query 1 · examples/cookbook_probing_complex_and_migration_sql.py:91 (probe_cte_aggregates_and_having) ══
-- coverage: 17/17 branches (100.0%) · 3 execs · timing: read_only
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
-- branches (17 total):
--   [ 1] [HIT  3x] where_predicate:true       — reference_code <> $1
--   [ 2] [HIT  2x] where_predicate:false      — reference_code <> $1
--   [ 3] [HIT  3x] agg_filter_predicate:true  — booking_status_type_id = $1
--   [ 4] [HIT  2x] agg_filter_predicate:false — booking_status_type_id = $1
--   [ 5] [HIT  3x] join_match:matched         — LEFT JOIN room
--   [ 6] [HIT  2x] join_match:unmatched       — LEFT JOIN room
--   [ 7] [HIT  3x] join_match:matched         — LEFT JOIN dorm_stays
--   [ 8] [HIT  2x] join_match:unmatched       — LEFT JOIN dorm_stays
--   [ 9] [HIT  3x] where_predicate:true       — dormitory.country = ANY($1)
--   [10] [HIT  2x] where_predicate:false      — dormitory.country = ANY($1)
--   [11] [HIT  3x] coalesce_arg:arg[0]        — dorm_stays.confirmed_stays
--   [12] [HIT  1x] coalesce_arg:arg[1]        — $1
--   [13] [HIT  3x] case_arm:when[0]           — count(room.room_id) >= $1
--   [14] [HIT  1x] case_arm:when[1]           — count(room.room_id) >= $1
--   [15] [HIT  1x] case_arm:else              — ELSE $1
--   [16] [HIT  3x] having_predicate:true      — count(room.room_id) >= $1
--   [17] [HIT  1x] having_predicate:false     — count(room.room_id) >= $1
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
    count(*) FILTER (WHERE (reference_code <> $3) IS TRUE) > 0, -- [ 2] HIT
    count(*) FILTER (WHERE (reference_code <> $4) IS FALSE) > 0, -- [ 3] HIT
    count(*) FILTER (WHERE CASE WHEN (reference_code <> $5) IS TRUE THEN (booking_status_type_id = $6) IS TRUE ELSE false END) > 0, -- [ 4] HIT
    count(*) FILTER (WHERE CASE WHEN (reference_code <> $7) IS TRUE THEN (booking_status_type_id = $8) IS FALSE ELSE false END) > 0 -- [ 5] HIT
  ] AS b
  FROM desk.booking
),
_cov_p1 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE room.room_id IS NOT NULL) > 0, -- [ 6] HIT
    count(*) FILTER (WHERE room.room_id IS NULL) > 0, -- [ 7] HIT
    count(*) FILTER (WHERE dorm_stays._cov_j1 IS NOT NULL) > 0, -- [ 8] HIT
    count(*) FILTER (WHERE dorm_stays._cov_j1 IS NULL) > 0, -- [ 9] HIT
    count(*) FILTER (WHERE (dormitory.country = ANY($9)) IS TRUE) > 0, -- [10] HIT
    count(*) FILTER (WHERE (dormitory.country = ANY($10)) IS FALSE) > 0 -- [11] HIT
  ] AS b
  FROM core.dormitory
  LEFT JOIN ops.room USING (dormitory_id)
  LEFT JOIN (SELECT true AS _cov_j1, * FROM dorm_stays) AS dorm_stays ON dormitory.dormitory_id = dorm_stays.dormitory_id
),
_cov_p2 AS (
  SELECT ARRAY[count(*) FILTER (WHERE _c0) > 0, count(*) FILTER (WHERE _c1) > 0] AS b -- [12] HIT
  FROM (
    SELECT ((count(room.room_id) >= $11) IS TRUE) AS _c0, ((count(room.room_id) >= $12) IS FALSE) AS _c1
    FROM core.dormitory
    LEFT JOIN ops.room USING (dormitory_id)
    LEFT JOIN dorm_stays ON dormitory.dormitory_id = dorm_stays.dormitory_id
    WHERE dormitory.country = ANY($13)
    GROUP BY dormitory.dormitory_id, dormitory.code, dorm_stays.confirmed_stays
  ) AS _cov_g
),
_cov_p3 AS (
  SELECT ARRAY[count(*) FILTER (WHERE _c0) > 0, count(*) FILTER (WHERE _c1) > 0, count(*) FILTER (WHERE _c2) > 0, count(*) FILTER (WHERE _c3) > 0, count(*) FILTER (WHERE _c4) > 0] AS b -- [13] HIT
  FROM (
    SELECT ((dorm_stays.confirmed_stays) IS NOT NULL) AS _c0, (CASE WHEN (dorm_stays.confirmed_stays) IS NULL THEN ($14) IS NOT NULL ELSE false END) AS _c1, ((count(room.room_id) >= $15) IS TRUE) AS _c2, (CASE WHEN (count(room.room_id) >= $16) IS NOT TRUE THEN (count(room.room_id) >= $17) IS TRUE ELSE false END) AS _c3, (CASE WHEN (count(room.room_id) >= $18) IS NOT TRUE THEN CASE WHEN (count(room.room_id) >= $19) IS NOT TRUE THEN true ELSE false END ELSE false END) AS _c4
    FROM core.dormitory
    LEFT JOIN ops.room USING (dormitory_id)
    LEFT JOIN dorm_stays ON dormitory.dormitory_id = dorm_stays.dormitory_id
    WHERE dormitory.country = ANY($20)
    GROUP BY dormitory.dormitory_id, dormitory.code, dorm_stays.confirmed_stays
    HAVING count(room.room_id) >= $21
  ) AS _cov_b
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
  count(*) FILTER (WHERE (email = $2) IS FALSE) > 0 -- [ 2] HIT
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
-- coverage: 2/2 branches (100.0%) · 1 exec · timing: before_main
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
-- branches (2 total):
--   [ 1] [HIT  1x] merge_arm:clause[0]:matched   — WHEN MATCHED
--   [ 2] [HIT  1x] merge_arm:clause[1]:unmatched — WHEN NOT MATCHED
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
WITH _cov_mgsrc_0 AS (
  SELECT * FROM pg_temp.stage_guest_feed AS _ms
),
_cov_p0 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE t.email IS NOT NULL) > 0, -- [ 1] HIT
    count(*) FILTER (WHERE NOT (t.email IS NOT NULL)) > 0 -- [ 2] HIT
  ] AS b
  FROM _cov_mgsrc_0 AS s
  LEFT JOIN desk.guest AS t ON t.email = s.email
)
SELECT _cov_p0.b
FROM _cov_p0;

-- ══ query 7 · python/pgdorm/migrate/_catalog/_boundary_pg.py:76 (find_live_cross_boundary_fks) ══
-- coverage: 6/6 branches (100.0%) · 1 exec · timing: read_only
--
-- application SQL:
--   SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname
--   FROM pg_catalog.pg_class
--   JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
--   WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2)
--
-- branches (6 total):
--   [ 1] [HIT  1x] where_clause:kept         — pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2)
--   [ 2] [HIT  1x] where_clause:filtered_out — pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2)
--   [ 3] [HIT  1x] where_predicate:true      — pg_namespace.nspname = ANY($1)
--   [ 4] [HIT  1x] where_predicate:false     — pg_namespace.nspname = ANY($1)
--   [ 5] [HIT  1x] where_predicate:true      — pg_class.relkind = ANY($1)
--   [ 6] [HIT  1x] where_predicate:false     — pg_class.relkind = ANY($1)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2)) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (pg_namespace.nspname = ANY($3) AND pg_class.relkind = ANY($4)) IS NOT TRUE) > 0, -- [ 2] HIT
  count(*) FILTER (WHERE (pg_namespace.nspname = ANY($5)) IS TRUE) > 0, -- [ 3] HIT
  count(*) FILTER (WHERE (pg_namespace.nspname = ANY($6)) IS FALSE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE CASE WHEN (pg_namespace.nspname = ANY($7)) IS NOT FALSE THEN (pg_class.relkind = ANY($8)) IS TRUE ELSE false END) > 0, -- [ 5] HIT
  count(*) FILTER (WHERE CASE WHEN (pg_namespace.nspname = ANY($9)) IS NOT FALSE THEN (pg_class.relkind = ANY($10)) IS FALSE ELSE false END) > 0 -- [ 6] HIT
]
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid;

-- ══ query 8 · python/pgdorm/migrate/_catalog/_boundary_pg.py:87 (find_live_cross_boundary_fks) ══
-- coverage: 8/10 branches (80.0%) · 1 exec · timing: read_only
--
-- application SQL:
--   SELECT conname, conrelid, confrelid
--   FROM pg_catalog.pg_constraint
--   WHERE contype = $1 AND conparentid = $2 AND (conrelid = ANY($3) OR confrelid = ANY($4))
--   ORDER BY conname ASC
--
-- branches (10 total):
--   [ 1] [HIT  1x] where_clause:kept         — contype = $1 AND conparentid = $2 AND (conrelid = ANY($3) OR confrelid = ANY($4))
--   [ 2] [HIT  1x] where_clause:filtered_out — contype = $1 AND conparentid = $2 AND (conrelid = ANY($3) OR confrelid = ANY($4))
--   [ 3] [HIT  1x] where_predicate:true      — contype = $1
--   [ 4] [HIT  1x] where_predicate:false     — contype = $1
--   [ 5] [HIT  1x] where_predicate:true      — conparentid = $1
--   [ 6] [MISS 0x] where_predicate:false     — conparentid = $1                                                                   (always true)
--   [ 7] [HIT  1x] where_predicate:true      — conrelid = ANY($1)
--   [ 8] [HIT  1x] where_predicate:false     — conrelid = ANY($1)
--   [ 9] [MISS 0x] where_predicate:true      — confrelid = ANY($1)                                                                (always false)
--   [10] [HIT  1x] where_predicate:false     — confrelid = ANY($1)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (contype = $1 AND conparentid = $2 AND (conrelid = ANY($3) OR confrelid = ANY($4))) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (contype = $5 AND conparentid = $6 AND (conrelid = ANY($7) OR confrelid = ANY($8))) IS NOT TRUE) > 0, -- [ 2] HIT
  count(*) FILTER (WHERE (contype = $9) IS TRUE) > 0, -- [ 3] HIT
  count(*) FILTER (WHERE (contype = $10) IS FALSE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE CASE WHEN (contype = $11) IS NOT FALSE THEN (conparentid = $12) IS TRUE ELSE false END) > 0, -- [ 5] HIT
  count(*) FILTER (WHERE CASE WHEN (contype = $13) IS NOT FALSE THEN (conparentid = $14) IS FALSE ELSE false END) > 0, -- [ 6] MISS
  count(*) FILTER (WHERE CASE WHEN (contype = $15 AND conparentid = $16) IS NOT FALSE THEN (conrelid = ANY($17)) IS TRUE ELSE false END) > 0, -- [ 7] HIT
  count(*) FILTER (WHERE CASE WHEN (contype = $18 AND conparentid = $19) IS NOT FALSE THEN (conrelid = ANY($20)) IS FALSE ELSE false END) > 0, -- [ 8] HIT
  count(*) FILTER (WHERE CASE WHEN (contype = $21 AND conparentid = $22) IS NOT FALSE THEN CASE WHEN (conrelid = ANY($23)) IS NOT TRUE THEN (confrelid = ANY($24)) IS TRUE ELSE false END ELSE false END) > 0, -- [ 9] MISS
  count(*) FILTER (WHERE CASE WHEN (contype = $25 AND conparentid = $26) IS NOT FALSE THEN CASE WHEN (conrelid = ANY($27)) IS NOT TRUE THEN (confrelid = ANY($28)) IS FALSE ELSE false END ELSE false END) > 0 -- [10] HIT
]
FROM pg_catalog.pg_constraint;

-- ══ query 9 · python/pgdorm/migrate/_catalog/_ext_filter.py:158 (fetch_schemas_rels_and_exts) ══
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
  count(*) FILTER (WHERE (nspname = ANY($2)) IS FALSE) > 0 -- [ 2] HIT
]
FROM pg_catalog.pg_namespace;

-- ══ query 10 · python/pgdorm/migrate/_catalog/_ext_filter.py:164 (fetch_schemas_rels_and_exts) ══
-- coverage: 7/8 branches (87.5%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity
--   FROM pg_catalog.pg_class
--   JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
--   WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
--   ORDER BY pg_namespace.nspname ASC, pg_class.relname ASC
--
-- branches (8 total):
--   [ 1] [HIT  3x] where_clause:kept         — pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
--   [ 2] [HIT  3x] where_clause:filtered_out — pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
--   [ 3] [HIT  3x] where_predicate:true      — pg_namespace.nspname = ANY($1)
--   [ 4] [HIT  3x] where_predicate:false     — pg_namespace.nspname = ANY($1)
--   [ 5] [HIT  3x] where_predicate:true      — pg_class.relkind = ANY($1)
--   [ 6] [HIT  3x] where_predicate:false     — pg_class.relkind = ANY($1)
--   [ 7] [HIT  3x] where_predicate:true      — pg_class.relispartition = $1
--   [ 8] [MISS 0x] where_predicate:false     — pg_class.relispartition = $1                                                                    (always true)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (pg_namespace.nspname = ANY($4) AND pg_class.relkind = ANY($5) AND pg_class.relispartition = $6) IS NOT TRUE) > 0, -- [ 2] HIT
  count(*) FILTER (WHERE (pg_namespace.nspname = ANY($7)) IS TRUE) > 0, -- [ 3] HIT
  count(*) FILTER (WHERE (pg_namespace.nspname = ANY($8)) IS FALSE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE CASE WHEN (pg_namespace.nspname = ANY($9)) IS NOT FALSE THEN (pg_class.relkind = ANY($10)) IS TRUE ELSE false END) > 0, -- [ 5] HIT
  count(*) FILTER (WHERE CASE WHEN (pg_namespace.nspname = ANY($11)) IS NOT FALSE THEN (pg_class.relkind = ANY($12)) IS FALSE ELSE false END) > 0, -- [ 6] HIT
  count(*) FILTER (WHERE CASE WHEN (pg_namespace.nspname = ANY($13) AND pg_class.relkind = ANY($14)) IS NOT FALSE THEN (pg_class.relispartition = $15) IS TRUE ELSE false END) > 0, -- [ 7] HIT
  count(*) FILTER (WHERE CASE WHEN (pg_namespace.nspname = ANY($16) AND pg_class.relkind = ANY($17)) IS NOT FALSE THEN (pg_class.relispartition = $18) IS FALSE ELSE false END) > 0 -- [ 8] MISS
]
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid;

-- ══ query 11 · python/pgdorm/migrate/_catalog/_ext_filter.py:182 (fetch_schemas_rels_and_exts) ══
-- coverage: 2/2 branches (100.0%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT objid, refobjid
--   FROM pg_catalog.pg_depend
--   WHERE deptype = $1
--
-- branches (2 total):
--   [ 1] [HIT  3x] where_predicate:true  — deptype = $1
--   [ 2] [HIT  3x] where_predicate:false — deptype = $1
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (deptype = $1) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (deptype = $2) IS FALSE) > 0 -- [ 2] HIT
]
FROM pg_catalog.pg_depend;

-- ══ query 12 · python/pgdorm/migrate/_catalog/_ext_filter.py:187 (fetch_schemas_rels_and_exts) ══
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

-- ══ query 13 · python/pgdorm/migrate/_catalog/_from_pg.py:683 (_introspect_target_schemas) ══
-- coverage: 7/8 branches (87.5%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT attrelid, attnum, attname, pg_catalog.format_type(atttypid, atttypmod), attnotnull, attidentity, attgenerated, atttypid, attndims
--   FROM pg_catalog.pg_attribute
--   WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
--   ORDER BY attrelid ASC, attnum ASC
--
-- branches (8 total):
--   [ 1] [HIT  3x] where_clause:kept         — attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
--   [ 2] [HIT  3x] where_clause:filtered_out — attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
--   [ 3] [HIT  3x] where_predicate:true      — attrelid = ANY($1)
--   [ 4] [HIT  3x] where_predicate:false     — attrelid = ANY($1)
--   [ 5] [HIT  3x] where_predicate:true      — attnum > $1
--   [ 6] [HIT  3x] where_predicate:false     — attnum > $1
--   [ 7] [HIT  3x] where_predicate:true      — attisdropped = $1
--   [ 8] [MISS 0x] where_predicate:false     — attisdropped = $1                                         (always true)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (attrelid = ANY($4) AND attnum > $5 AND attisdropped = $6) IS NOT TRUE) > 0, -- [ 2] HIT
  count(*) FILTER (WHERE (attrelid = ANY($7)) IS TRUE) > 0, -- [ 3] HIT
  count(*) FILTER (WHERE (attrelid = ANY($8)) IS FALSE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE CASE WHEN (attrelid = ANY($9)) IS NOT FALSE THEN (attnum > $10) IS TRUE ELSE false END) > 0, -- [ 5] HIT
  count(*) FILTER (WHERE CASE WHEN (attrelid = ANY($11)) IS NOT FALSE THEN (attnum > $12) IS FALSE ELSE false END) > 0, -- [ 6] HIT
  count(*) FILTER (WHERE CASE WHEN (attrelid = ANY($13) AND attnum > $14) IS NOT FALSE THEN (attisdropped = $15) IS TRUE ELSE false END) > 0, -- [ 7] HIT
  count(*) FILTER (WHERE CASE WHEN (attrelid = ANY($16) AND attnum > $17) IS NOT FALSE THEN (attisdropped = $18) IS FALSE ELSE false END) > 0 -- [ 8] MISS
]
FROM pg_catalog.pg_attribute;

-- ══ query 14 · python/pgdorm/migrate/_catalog/_from_pg.py:703 (_introspect_target_schemas) ══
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
  count(*) FILTER (WHERE (adrelid = ANY($2)) IS FALSE) > 0 -- [ 2] HIT
]
FROM pg_catalog.pg_attrdef;

-- ══ query 15 · python/pgdorm/migrate/_catalog/_from_pg.py:712 (_introspect_target_schemas) ══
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
  count(*) FILTER (WHERE (conrelid = ANY($4) AND conparentid = $5 AND contype = ANY($6)) IS NOT TRUE) > 0, -- [ 2] HIT
  count(*) FILTER (WHERE (conrelid = ANY($7)) IS TRUE) > 0, -- [ 3] HIT
  count(*) FILTER (WHERE (conrelid = ANY($8)) IS FALSE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE CASE WHEN (conrelid = ANY($9)) IS NOT FALSE THEN (conparentid = $10) IS TRUE ELSE false END) > 0, -- [ 5] HIT
  count(*) FILTER (WHERE CASE WHEN (conrelid = ANY($11)) IS NOT FALSE THEN (conparentid = $12) IS FALSE ELSE false END) > 0, -- [ 6] MISS
  count(*) FILTER (WHERE CASE WHEN (conrelid = ANY($13) AND conparentid = $14) IS NOT FALSE THEN (contype = ANY($15)) IS TRUE ELSE false END) > 0, -- [ 7] HIT
  count(*) FILTER (WHERE CASE WHEN (conrelid = ANY($16) AND conparentid = $17) IS NOT FALSE THEN (contype = ANY($18)) IS FALSE ELSE false END) > 0 -- [ 8] MISS
]
FROM pg_catalog.pg_constraint;

-- ══ query 16 · python/pgdorm/migrate/_catalog/_from_pg.py:738 (_introspect_target_schemas) ══
-- coverage: 6/6 branches (100.0%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT pg_index.indrelid, pg_index.indexrelid, idx_cls.relname, pg_index.indkey, pg_index.indnatts, pg_index.indnkeyatts, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid), pg_am.amname, pg_catalog.pg_get_indexdef(pg_index.indexrelid), pg_index.indoption, pg_index.indnullsnotdistinct, idx_cls.reloptions
--   FROM pg_catalog.pg_index
--   JOIN pg_catalog.pg_class AS idx_cls ON pg_index.indexrelid = idx_cls.oid
--   JOIN pg_catalog.pg_am ON idx_cls.relam = pg_am.oid
--   WHERE pg_index.indrelid = ANY($1) AND pg_index.indisprimary = $2
--   ORDER BY idx_cls.relname ASC
--
-- branches (6 total):
--   [ 1] [HIT  3x] where_clause:kept         — pg_index.indrelid = ANY($1) AND pg_index.indisprimary = $2
--   [ 2] [HIT  3x] where_clause:filtered_out — pg_index.indrelid = ANY($1) AND pg_index.indisprimary = $2
--   [ 3] [HIT  3x] where_predicate:true      — pg_index.indrelid = ANY($1)
--   [ 4] [HIT  3x] where_predicate:false     — pg_index.indrelid = ANY($1)
--   [ 5] [HIT  3x] where_predicate:true      — pg_index.indisprimary = $1
--   [ 6] [HIT  3x] where_predicate:false     — pg_index.indisprimary = $1
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (pg_index.indrelid = ANY($1) AND pg_index.indisprimary = $2) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (pg_index.indrelid = ANY($3) AND pg_index.indisprimary = $4) IS NOT TRUE) > 0, -- [ 2] HIT
  count(*) FILTER (WHERE (pg_index.indrelid = ANY($5)) IS TRUE) > 0, -- [ 3] HIT
  count(*) FILTER (WHERE (pg_index.indrelid = ANY($6)) IS FALSE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE CASE WHEN (pg_index.indrelid = ANY($7)) IS NOT FALSE THEN (pg_index.indisprimary = $8) IS TRUE ELSE false END) > 0, -- [ 5] HIT
  count(*) FILTER (WHERE CASE WHEN (pg_index.indrelid = ANY($9)) IS NOT FALSE THEN (pg_index.indisprimary = $10) IS FALSE ELSE false END) > 0 -- [ 6] HIT
]
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS idx_cls ON pg_index.indexrelid = idx_cls.oid
JOIN pg_catalog.pg_am ON idx_cls.relam = pg_am.oid;

-- ══ query 17 · python/pgdorm/migrate/_catalog/_from_pg.py:762 (_introspect_target_schemas) ══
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
  count(*) FILTER (WHERE (partrelid = ANY($2)) IS FALSE) > 0 -- [ 2] MISS
]
FROM pg_catalog.pg_partitioned_table;

-- ══ query 18 · python/pgdorm/migrate/_catalog/_from_pg.py:771 (_introspect_target_schemas) ══
-- coverage: 2/2 branches (100.0%) · 3 execs · timing: read_only
--
-- application SQL:
--   SELECT pg_type.oid, pg_namespace.nspname
--   FROM pg_catalog.pg_type
--   JOIN pg_catalog.pg_namespace ON pg_type.typnamespace = pg_namespace.oid
--   WHERE pg_namespace.nspname <> $1
--
-- branches (2 total):
--   [ 1] [HIT  3x] where_predicate:true  — pg_namespace.nspname <> $1
--   [ 2] [HIT  3x] where_predicate:false — pg_namespace.nspname <> $1
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (pg_namespace.nspname <> $1) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (pg_namespace.nspname <> $2) IS FALSE) > 0 -- [ 2] HIT
]
FROM pg_catalog.pg_type
JOIN pg_catalog.pg_namespace ON pg_type.typnamespace = pg_namespace.oid;

-- ══ query 19 · python/pgdorm/migrate/_catalog/_from_pg.py:777 (_introspect_target_schemas) ══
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
  count(*) FILTER (WHERE (polrelid = ANY($2)) IS FALSE) > 0 -- [ 2] MISS
]
FROM pg_catalog.pg_policy;

-- ══ query 20 · python/pgdorm/migrate/_catalog/_from_pg.py:797 (_introspect_target_schemas) ══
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

-- ══ query 21 · python/pgdorm/migrate/_catalog/_from_pg.py:797 (_introspect_target_schemas) ══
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

-- ══ query 22 · python/pgdorm/migrate/_catalog/_from_pg.py:797 (_introspect_target_schemas) ══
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

-- ══ query 23 · python/pgdorm/migrate/_catalog/_from_pg.py:797 (_introspect_target_schemas) ══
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

-- ══ query 24 · python/pgdorm/migrate/_catalog/_from_pg.py:797 (_introspect_target_schemas) ══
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

-- ══ query 25 · python/pgdorm/migrate/_exec/_ledger.py:129 (read_ledger) ══
-- coverage: 5/6 branches (83.3%) · 2 execs · timing: read_only
--
-- application SQL:
--   SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
--   FROM _pgdorm.migration_record
--   WHERE target_schema = $1 AND migration_status_type_id = $2
--   ORDER BY migration_record_id ASC
--
-- branches (6 total):
--   [ 1] [HIT  1x] where_clause:kept         — target_schema = $1 AND migration_status_type_id = $2
--   [ 2] [HIT  2x] where_clause:filtered_out — target_schema = $1 AND migration_status_type_id = $2
--   [ 3] [HIT  1x] where_predicate:true      — target_schema = $1
--   [ 4] [HIT  2x] where_predicate:false     — target_schema = $1
--   [ 5] [HIT  1x] where_predicate:true      — migration_status_type_id = $1
--   [ 6] [MISS 0x] where_predicate:false     — migration_status_type_id = $1                         (always true)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (target_schema = $1 AND migration_status_type_id = $2) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (target_schema = $3 AND migration_status_type_id = $4) IS NOT TRUE) > 0, -- [ 2] HIT
  count(*) FILTER (WHERE (target_schema = $5) IS TRUE) > 0, -- [ 3] HIT
  count(*) FILTER (WHERE (target_schema = $6) IS FALSE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE CASE WHEN (target_schema = $7) IS NOT FALSE THEN (migration_status_type_id = $8) IS TRUE ELSE false END) > 0, -- [ 5] HIT
  count(*) FILTER (WHERE CASE WHEN (target_schema = $9) IS NOT FALSE THEN (migration_status_type_id = $10) IS FALSE ELSE false END) > 0 -- [ 6] MISS
]
FROM _pgdorm.migration_record;

-- ══ query 26 · python/pgdorm/migrate/_exec/_ledger.py:129 (read_ledger) ══
-- coverage: 5/6 branches (83.3%) · 1 exec · timing: read_only
--
-- application SQL:
--   SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
--   FROM _pgdorm.migration_record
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
  count(*) FILTER (WHERE (target_schema = $3 AND migration_status_type_id = $4) IS NOT TRUE) > 0, -- [ 2] HIT
  count(*) FILTER (WHERE (target_schema = $5) IS TRUE) > 0, -- [ 3] HIT
  count(*) FILTER (WHERE (target_schema = $6) IS FALSE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE CASE WHEN (target_schema = $7) IS NOT FALSE THEN (migration_status_type_id = $8) IS TRUE ELSE false END) > 0, -- [ 5] HIT
  count(*) FILTER (WHERE CASE WHEN (target_schema = $9) IS NOT FALSE THEN (migration_status_type_id = $10) IS FALSE ELSE false END) > 0 -- [ 6] MISS
]
FROM _pgdorm.migration_record;

-- ══ query 27 · python/pgdorm/migrate/_exec/_ledger.py:237 (acquire_running) ══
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
  count(*) FILTER (WHERE (target_schema = $4 AND migration_status_type_id = $5 AND lease_expires_at < $6) IS NOT TRUE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE (target_schema = $7) IS TRUE) > 0, -- [ 5] HIT
  count(*) FILTER (WHERE (target_schema = $8) IS FALSE) > 0, -- [ 6] HIT
  count(*) FILTER (WHERE CASE WHEN (target_schema = $9) IS NOT FALSE THEN (migration_status_type_id = $10) IS TRUE ELSE false END) > 0, -- [ 7] MISS
  count(*) FILTER (WHERE CASE WHEN (target_schema = $11) IS NOT FALSE THEN (migration_status_type_id = $12) IS FALSE ELSE false END) > 0, -- [ 8] HIT
  count(*) FILTER (WHERE CASE WHEN (target_schema = $13 AND migration_status_type_id = $14) IS NOT FALSE THEN (lease_expires_at < $15) IS TRUE ELSE false END) > 0, -- [ 9] MISS
  count(*) FILTER (WHERE CASE WHEN (target_schema = $16 AND migration_status_type_id = $17) IS NOT FALSE THEN (lease_expires_at < $18) IS FALSE ELSE false END) > 0, -- [10] MISS
  count(*) FILTER (WHERE CASE WHEN (target_schema = $19 AND migration_status_type_id = $20) IS NOT FALSE THEN (lease_expires_at < $21) IS NULL ELSE false END) > 0 -- [11] MISS
]
FROM _pgdorm.migration_record;

-- ══ query 28 · python/pgdorm/migrate/_exec/_ledger.py:238 (acquire_running) ══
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

-- ══ query 29 · python/pgdorm/migrate/_exec/_ledger.py:239 (acquire_running) ══
-- coverage: 0/0 branches (100.0%) · 2 execs
--
-- application SQL:
--   INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
--   VALUES (currval(pg_get_serial_sequence('_pgdorm.migration_record', 'migration_record_id')), $1, $2, $3, $4)
--
-- SKIP: unprobeable (volatile_function:currval, ack: uses currval() chained to preceding pipelined migration INSERT in 1 RTT) — excluded from coverable denominator

-- ══ query 30 · python/pgdorm/migrate/_exec/_ledger.py:356 (complete_migration) ══
-- coverage: 3/4 branches (75.0%) · 2 execs · timing: before_main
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
--   WHERE migration_record_id = $8
--   RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
--
-- branches (4 total):
--   [ 1] [HIT  2x] dml_match:non_zero_rows — UPDATE migration_record
--   [ 2] [MISS 0x] dml_match:zero_rows     — UPDATE migration_record   (always non_zero_rows)
--   [ 3] [HIT  2x] where_predicate:true    — migration_record_id = $1
--   [ 4] [HIT  2x] where_predicate:false   — migration_record_id = $1
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (migration_record_id = $1) IS TRUE) > 0, -- [ 3] HIT
  count(*) FILTER (WHERE (migration_record_id = $2) IS FALSE) > 0 -- [ 4] HIT
]
FROM _pgdorm.migration_record;

-- ══ query 31 · python/pgdorm/migrate/_exec/_ledger.py:357 (complete_migration) ══
-- coverage: 0/0 branches (100.0%) · 2 execs
--
-- application SQL:
--   INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
--   VALUES ($1, $2, $3, $4, $5)
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)
