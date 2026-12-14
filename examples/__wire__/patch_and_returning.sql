-- pgdorm wire transcript · example `patch_and_returning`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 7

-- flush 1 · 1 RTT
-- [1] → 1 row
UPDATE desk.guest
SET marketing_opt_in = $1
WHERE guest_id = $2
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at

-- flush 2 · 1 RTT
-- [1] → 1 row
UPDATE desk.guest
SET phone = $1
WHERE guest_id = $2
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at

-- flush 3 · 1 RTT
-- [1] → 1 row
UPDATE desk.guest
SET peanut_points = peanut_points + $1
WHERE guest_id = $2
RETURNING OLD.peanut_points, NEW.peanut_points, peanut_points * $3 AS doubled

-- flush 4 · 1 RTT
-- [1] → 1 affected
INSERT INTO ops.room (dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8)

-- flush 5 · 1 RTT · error 23505
-- [1]
INSERT INTO ops.room (dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8)

-- flush 6 · 1 RTT · error 23514
-- [1]
INSERT INTO ops.room (dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8)

-- flush 7 · 1 RTT · error 23503
-- [1]
INSERT INTO ops.room (dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
