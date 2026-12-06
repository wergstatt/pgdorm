-- pgdorm wire transcript · example `testing_your_app`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 4

-- flush 1 · 1 RTT
-- [1] → 1 row
SELECT dormitory_id, region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on
FROM core.dormitory
WHERE dormitory_id = $1
-- [2] → 12 rows
SELECT room_id, dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service
FROM ops.room
WHERE dormitory_id = $1
-- [3] → 2 rows
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in, created_at
FROM desk.guest
WHERE email = ANY($1)
ORDER BY last_name ASC, guest_id ASC
/* op:desk.lookup_herd */

-- flush 2 · 1 RTT
-- [1]
DROP DATABASE IF EXISTS ex_testing_lab_clone WITH (FORCE)

-- flush 3 · 1 RTT
-- [1]
CREATE DATABASE ex_testing_lab_clone TEMPLATE template0

-- flush 4 · 1 RTT
-- [1]
DROP DATABASE IF EXISTS ex_testing_lab_clone WITH (FORCE)
