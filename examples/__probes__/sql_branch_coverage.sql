-- pgdorm coverage probes · example `sql_branch_coverage`
-- Captured live from PostgreSQL by tests/docs/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/docs/test_examples.py --update-examples
-- summary: 17/25 branches (68.0%) · 6 queries · 0 branchless · 0 unprobeable · 0 probe errors

-- ══ query 1 · examples/sql_branch_coverage.py:53 (prove_where_and_case_branches) [desk.guest_branch_summary] ══
-- coverage: 6/13 branches (46.2%) · 1 exec · timing: read_only
--
-- application SQL:
--   SELECT guest_id, CASE WHEN peanut_points >= $1 THEN $2 ELSE $3 END, coalesce(phone, $4), nullif(country, $5)
--   FROM desk.guest
--   WHERE country = $6 OR peanut_points >= $7
--   ORDER BY guest_id ASC
--   /* op:desk.guest_branch_summary */
--
-- branches (13 total):
--   [ 1] [HIT  1x] where_clause:kept         — country = $1 OR peanut_points >= $2
--   [ 2] [MISS 0x] where_clause:filtered_out — country = $1 OR peanut_points >= $2  (always kept)
--   [ 3] [MISS 0x] where_predicate:true      — country = $1                         (always false)
--   [ 4] [HIT  1x] where_predicate:false     — country = $1
--   [ 5] [MISS 0x] where_predicate:unknown   — country = $1                         (always false)
--   [ 6] [HIT  1x] where_predicate:true      — peanut_points >= $1
--   [ 7] [MISS 0x] where_predicate:false     — peanut_points >= $1                  (always true)
--   [ 8] [MISS 0x] case_arm:when[0]          — peanut_points >= $1                  (always else)
--   [ 9] [HIT  1x] case_arm:else             — ELSE $1
--   [10] [MISS 0x] coalesce_arg:arg[0]       — phone                                (always arg[1])
--   [11] [HIT  1x] coalesce_arg:arg[1]       — $1
--   [12] [MISS 0x] nullif_outcome:equal      — nullif(country, $1)                  (always not_equal)
--   [13] [HIT  1x] nullif_outcome:not_equal  — nullif(country, $1)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (country = $1 OR peanut_points >= $2) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (country = $3 OR peanut_points >= $4) IS NOT TRUE) > 0, -- [ 2] MISS
  count(*) FILTER (WHERE (country = $5) IS TRUE) > 0, -- [ 3] MISS
  count(*) FILTER (WHERE (country = $6) IS FALSE) > 0, -- [ 4] HIT
  count(*) FILTER (WHERE (country = $7) IS NULL) > 0, -- [ 5] MISS
  count(*) FILTER (WHERE CASE WHEN (country = $8) IS NOT TRUE THEN (peanut_points >= $9) IS TRUE ELSE false END) > 0, -- [ 6] HIT
  count(*) FILTER (WHERE CASE WHEN (country = $10) IS NOT TRUE THEN (peanut_points >= $11) IS FALSE ELSE false END) > 0, -- [ 7] MISS
  count(*) FILTER (WHERE CASE WHEN (country = $12 OR peanut_points >= $13) IS TRUE THEN (peanut_points >= $14) IS TRUE ELSE false END) > 0, -- [ 8] MISS
  count(*) FILTER (WHERE CASE WHEN (country = $15 OR peanut_points >= $16) IS TRUE THEN CASE WHEN (peanut_points >= $17) IS NOT TRUE THEN true ELSE false END ELSE false END) > 0, -- [ 9] HIT
  count(*) FILTER (WHERE CASE WHEN (country = $18 OR peanut_points >= $19) IS TRUE THEN (phone) IS NOT NULL ELSE false END) > 0, -- [10] MISS
  count(*) FILTER (WHERE CASE WHEN (country = $20 OR peanut_points >= $21) IS TRUE THEN CASE WHEN (phone) IS NULL THEN ($22) IS NOT NULL ELSE false END ELSE false END) > 0, -- [11] HIT
  count(*) FILTER (WHERE CASE WHEN (country = $23 OR peanut_points >= $24) IS TRUE THEN ((country) = ($25)) IS TRUE ELSE false END) > 0, -- [12] MISS
  count(*) FILTER (WHERE CASE WHEN (country = $26 OR peanut_points >= $27) IS TRUE THEN ((country) = ($28)) IS NOT TRUE ELSE false END) > 0 -- [13] HIT
]
FROM desk.guest;

-- ══ query 2 · examples/sql_branch_coverage.py:56 (prove_where_and_case_branches) ══
-- coverage: 1/2 branches (50.0%) · 1 exec · timing: read_only
--
-- application SQL:
--   SELECT dormitory.code, room.number
--   FROM core.dormitory
--   LEFT JOIN ops.room USING (dormitory_id)
--   ORDER BY dormitory.dormitory_id ASC
--
-- branches (2 total):
--   [ 1] [HIT  1x] join_match:matched   — LEFT JOIN room
--   [ 2] [MISS 0x] join_match:unmatched — LEFT JOIN room  (always matched)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE room.room_id IS NOT NULL) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE room.room_id IS NULL) > 0 -- [ 2] MISS
]
FROM core.dormitory
LEFT JOIN ops.room USING (dormitory_id);

-- ══ query 3 · examples/sql_branch_coverage.py:80 (prove_dml_upsert_and_read_pool) ══
-- coverage: 4/4 branches (100.0%) · 2 execs · timing: before_main
--
-- application SQL:
--   UPDATE desk.guest
--   SET peanut_points = peanut_points + $1
--   WHERE email = $2
--   RETURNING guest_id
--
-- branches (4 total):
--   [ 1] [HIT  1x] dml_match:non_zero_rows — UPDATE guest
--   [ 2] [HIT  1x] dml_match:zero_rows     — UPDATE guest
--   [ 3] [HIT  1x] where_predicate:true    — email = $1
--   [ 4] [HIT  2x] where_predicate:false   — email = $1
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (email = $1) IS TRUE) > 0, -- [ 3] HIT
  count(*) FILTER (WHERE (email = $2) IS FALSE) > 0 -- [ 4] HIT
]
FROM desk.guest;

-- ══ query 4 · examples/sql_branch_coverage.py:114 (prove_dml_upsert_and_read_pool) ══
-- coverage: 2/2 branches (100.0%) · 1 exec · timing: before_main
--
-- application SQL:
--   INSERT INTO desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in)
--   SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5, u.c6, u.c7, u.c8, u.c9, u.c10
--   FROM unnest($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, c6, c7, c8, c9, c10, ord)
--   ORDER BY u.ord
--   ON CONFLICT (email) DO UPDATE SET
--     first_name = EXCLUDED.first_name,
--     last_name = EXCLUDED.last_name,
--     species_type_id = EXCLUDED.species_type_id,
--     phone = EXCLUDED.phone,
--     country = EXCLUDED.country,
--     birth_date = EXCLUDED.birth_date,
--     loyalty_tier_type_id = EXCLUDED.loyalty_tier_type_id,
--     peanut_points = EXCLUDED.peanut_points,
--     preferences = EXCLUDED.preferences,
--     marketing_opt_in = EXCLUDED.marketing_opt_in
--   RETURNING email
--
-- branches (2 total):
--   [ 1] [HIT  1x] on_conflict_outcome:inserted   — ON CONFLICT (email)
--   [ 2] [HIT  1x] on_conflict_outcome:conflicted — ON CONFLICT (email)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
WITH _cov_msrc_0 AS (
  SELECT u.email, u.first_name, u.last_name, u.species_type_id, u.phone, u.country, u.birth_date, u.loyalty_tier_type_id, u.peanut_points, u.preferences, u.marketing_opt_in, u._cov_ord
  FROM unnest($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11) WITH ORDINALITY AS u(email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in, _cov_ord)
),
_cov_mdup_0 AS (
  SELECT s.*, (s.email IS NOT NULL AND row_number() OVER (PARTITION BY s.email ORDER BY s._cov_ord) > 1) AS _cov_dup
  FROM _cov_msrc_0 AS s
),
_cov_p0 AS (
  SELECT ARRAY[
    count(*) FILTER (WHERE NOT ((guest.email IS NOT NULL OR (s._cov_dup) IS TRUE))) > 0, -- [ 1] HIT
    count(*) FILTER (WHERE (guest.email IS NOT NULL OR (s._cov_dup) IS TRUE)) > 0 -- [ 2] HIT
  ] AS b
  FROM _cov_mdup_0 AS s
  LEFT JOIN desk.guest AS guest ON guest.email = s.email
)
SELECT _cov_p0.b
FROM _cov_p0;

-- ══ query 5 · examples/sql_branch_coverage.py:119 (prove_dml_upsert_and_read_pool) ══
-- coverage: 2/2 branches (100.0%) · 1 exec · timing: read_only
--
-- application SQL:
--   SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in, created_at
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

-- ══ query 6 · examples/sql_branch_coverage.py:181 (probe_via_wire_proxy) ══
-- coverage: 2/2 branches (100.0%) · 1 exec · timing: read_only
--
-- application SQL:
--   SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in, created_at
--   FROM desk.guest
--   WHERE peanut_points >= $1
--
-- branches (2 total):
--   [ 1] [HIT  1x] where_predicate:true  — peanut_points >= $1
--   [ 2] [HIT  1x] where_predicate:false — peanut_points >= $1
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (peanut_points >= $1) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (peanut_points >= $2) IS FALSE) > 0 -- [ 2] HIT
]
FROM desk.guest;
