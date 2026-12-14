-- pgdorm wire transcript · example `keyset_pagination_plans`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 5

-- flush 1 · 1 RTT
-- [1] → 2 rows
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
ORDER BY last_name ASC, guest_id ASC
LIMIT $1

-- flush 2 · 1 RTT
-- [1] → 2 rows
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE (last_name, guest_id) > ($1, $2)
ORDER BY last_name ASC, guest_id ASC
LIMIT $3
/* op:examples.guest_keyset_page */

-- flush 3 · 1 RTT
-- [1] → 2 rows
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE (last_name, guest_id) > ($1, $2)
ORDER BY last_name ASC, guest_id ASC
LIMIT $3

-- flush 4 · 1 RTT
-- [1] → 2 rows
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
ORDER BY last_name ASC, guest_id ASC
LIMIT $1
OFFSET $2

-- flush 5 · 1 RTT
-- [1] → 1 row
SELECT dormitory.code, _inc_rooms.items
FROM core.dormitory
LEFT JOIN LATERAL (
  SELECT coalesce(jsonb_agg(jsonb_build_array(room.number, room.floor) ORDER BY room.number ASC), jsonb_build_array()) AS items
  FROM ops.room AS room
  WHERE room.dormitory_id = dormitory.dormitory_id
) AS _inc_rooms ON TRUE
WHERE dormitory.code = $1
/* op:examples.dorm_include_rooms */
