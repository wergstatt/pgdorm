-- pgdorm wire transcript · example `keyset_pagination_plans`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 5

-- flush 1 · 1 RTT
-- [1] → 2 rows
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in, created_at
FROM desk.guest
ORDER BY last_name ASC, guest_id ASC
LIMIT $1

-- flush 2 · 1 RTT
-- [1] → 2 rows
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in, created_at
FROM desk.guest
WHERE (last_name, guest_id) > ($1, $2)
ORDER BY last_name ASC, guest_id ASC
LIMIT $3
/* op:examples.guest_keyset_page */

-- flush 3 · 1 RTT
-- [1] → 2 rows
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in, created_at
FROM desk.guest
WHERE (last_name, guest_id) > ($1, $2)
ORDER BY last_name ASC, guest_id ASC
LIMIT $3

-- flush 4 · 1 RTT
-- [1] → 2 rows
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in, created_at
FROM desk.guest
ORDER BY last_name ASC, guest_id ASC
LIMIT $1
OFFSET $2

-- flush 5 · 1 RTT
-- [1] → 1 row
WITH _p AS NOT MATERIALIZED (
  SELECT dormitory_id, region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on
  FROM core.dormitory
  WHERE code = $1
)
SELECT _p.dormitory_id, _p.region_id, _p.code, _p.name, _p.city, _p.country, _p.timezone, _p.check_in, _p.check_out, _p.city_tax, _p.opened_on, _lat.rooms_json
FROM _p
LEFT JOIN LATERAL (
  SELECT coalesce(jsonb_agg(jsonb_build_object('number', _c.number, 'floor', _c.floor) ORDER BY _c.number ASC), '[]'::jsonb) AS rooms_json
  FROM ops.room AS _c
  WHERE _c.dormitory_id = _p.dormitory_id
) AS _lat ON TRUE
/* op:examples.dorm_lateral_rooms */
