-- pgdorm wire transcript · example `pipelining_prepared_stream`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 7

-- flush 1 · 1 RTT
-- [1] → 1 row
SELECT dormitory_id, region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on
FROM core.dormitory
WHERE dormitory_id = $1
-- [2] → 12 rows
SELECT room_id, dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service
FROM ops.room
WHERE dormitory_id = $1
ORDER BY number ASC
-- [3] → 3 rows
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
ORDER BY guest_id ASC

-- flush 2 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
INSERT INTO desk.booking (dormitory_id, primary_guest_id, booking_status_type_id, booking_channel_type_id, stay, reference_code)
VALUES ($1, $2, $3, $4, $5, $6)
RETURNING booking_id, dormitory_id, primary_guest_id, booking_status_type_id, booking_channel_type_id, stay, reference_code, created_at, updated_at
-- [3] → 1 row
INSERT INTO desk.charge (booking_id, charge_kind_type_id, description, quantity, unit_price)
VALUES (currval(pg_get_serial_sequence('desk.booking', 'booking_id')), $1, $2, $3, $4)
RETURNING charge_id, booking_id, charge_kind_type_id, description, quantity, unit_price, amount
-- [4]
COMMIT

-- flush 3 · 1 RTT
-- [1]
BEGIN READ ONLY
-- [2] → 1 row
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE email = $1
-- [3] → 1 row
SELECT EXISTS (
  SELECT 1
  FROM desk.guest
  WHERE guest.email = $1
)
-- [4] → 1 row
SELECT count(*)
FROM ops.room
-- [5]
COMMIT

-- flush 4 · 1 RTT
-- [1]
BEGIN READ ONLY

-- flush 5 · 1 RTT
-- [1] → 12 rows
SELECT room_id, dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service
FROM ops.room
ORDER BY number ASC

-- flush 6 · 1 RTT
-- [1]
ROLLBACK

-- flush 7 · 1 RTT
-- [1]
BEGIN READ ONLY
