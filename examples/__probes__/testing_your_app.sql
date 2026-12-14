-- pgdorm coverage probes · example `testing_your_app`
-- Captured live from PostgreSQL by tests/docs/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/docs/test_examples.py --update-examples
-- summary: 4/6 branches (66.7%) · 6 queries · 3 branchless · 0 unprobeable · 0 probe errors

-- ══ query 1 · examples/testing_your_app.py:44 (verify_app_invariants) ══
-- coverage: 1/2 branches (50.0%) · 1 exec · timing: read_only
--
-- application SQL:
--   SELECT dormitory_id, region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on
--   FROM core.dormitory
--   WHERE dormitory_id = $1
--
-- branches (2 total):
--   [ 1] [HIT  1x] where_predicate:true  — dormitory_id = $1
--   [ 2] [MISS 0x] where_predicate:false — dormitory_id = $1  (always true)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (dormitory_id = $1) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (dormitory_id = $2) IS FALSE) > 0 -- [ 2] MISS
]
FROM core.dormitory;

-- ══ query 2 · examples/testing_your_app.py:45 (verify_app_invariants) ══
-- coverage: 1/2 branches (50.0%) · 1 exec · timing: read_only
--
-- application SQL:
--   SELECT room_id, dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service
--   FROM ops.room
--   WHERE dormitory_id = $1
--
-- branches (2 total):
--   [ 1] [HIT  1x] where_predicate:true  — dormitory_id = $1
--   [ 2] [MISS 0x] where_predicate:false — dormitory_id = $1  (always true)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (dormitory_id = $1) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (dormitory_id = $2) IS FALSE) > 0 -- [ 2] MISS
]
FROM ops.room;

-- ══ query 3 · examples/testing_your_app.py:46 (verify_app_invariants) [desk.lookup_herd] ══
-- coverage: 2/2 branches (100.0%) · 1 exec · timing: read_only
--
-- application SQL:
--   SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
--   FROM desk.guest
--   WHERE email = ANY($1)
--   ORDER BY last_name ASC, guest_id ASC
--   /* op:desk.lookup_herd */
--
-- branches (2 total):
--   [ 1] [HIT  1x] where_predicate:true  — email = ANY($1)
--   [ 2] [HIT  1x] where_predicate:false — email = ANY($1)
--
-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):
SELECT ARRAY[
  count(*) FILTER (WHERE (email = ANY($1)) IS TRUE) > 0, -- [ 1] HIT
  count(*) FILTER (WHERE (email = ANY($2)) IS FALSE) > 0 -- [ 2] HIT
]
FROM desk.guest;

-- ══ query 4 · examples/testing_your_app.py:123 (verify_testing_toolkit) ══
-- coverage: 0/0 branches (100.0%) · 1 exec
--
-- application SQL:
--   SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
--   FROM desk.guest
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 5 · examples/testing_your_app.py:131 (verify_testing_toolkit) ══
-- coverage: 0/0 branches (100.0%) · 1 exec
--
-- application SQL:
--   INSERT INTO core.region (code, name, parent_region_id)
--   VALUES ($1, $2, $3)
--   RETURNING region_id, code, name, parent_region_id
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)

-- ══ query 6 · examples/testing_your_app.py:132 (verify_testing_toolkit) ══
-- coverage: 0/0 branches (100.0%) · 1 exec
--
-- application SQL:
--   SELECT region_id, code, name, parent_region_id
--   FROM core.region
--
-- branches: none (branchless query)
--
-- shadow probe SQL: none (branches derived from PostgreSQL command result)
