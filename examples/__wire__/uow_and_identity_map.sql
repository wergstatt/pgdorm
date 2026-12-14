-- pgdorm wire transcript · example `uow_and_identity_map`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 7

-- flush 1 · 1 RTT
-- [1] → 1 row
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE guest_id = $1

-- flush 2 · 1 RTT
-- [1] → 1 row
UPDATE desk.guest
SET phone = $1
WHERE guest_id = $2
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at

-- flush 3 · 1 RTT
-- [1] → 1 row
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE guest_id = $1

-- flush 4 · 1 RTT
-- [1] → 1 row
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE guest_id = $1

-- flush 5 · 1 RTT
-- [1] → 1 row
UPDATE desk.guest
SET
  last_name = $1,
  loyalty_tier_type_id = $2,
  peanut_points = peanut_points + $3
WHERE guest_id = $4
RETURNING OLD.peanut_points, NEW.peanut_points, full_name

-- flush 6 · 1 RTT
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
-- [4] → 1 row
INSERT INTO desk.charge (booking_id, charge_kind_type_id, description, quantity, unit_price)
VALUES (currval(pg_get_serial_sequence('desk.booking', 'booking_id')), $1, $2, $3, $4)
RETURNING charge_id, booking_id, charge_kind_type_id, description, quantity, unit_price, amount
-- [5] → 1 row
INSERT INTO desk.charge (booking_id, charge_kind_type_id, description, quantity, unit_price)
VALUES (currval(pg_get_serial_sequence('desk.booking', 'booking_id')), $1, $2, $3, $4)
RETURNING charge_id, booking_id, charge_kind_type_id, description, quantity, unit_price, amount
-- [6]
COMMIT

-- flush 7 · 1 RTT
-- [1] → 2 rows
INSERT INTO desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5, u.c6, u.c7, u.c8, u.c9, u.c10, u.c11, u.c12, u.c13
FROM unnest($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, c6, c7, c8, c9, c10, c11, c12, c13, ord)
ORDER BY u.ord
ON CONFLICT (email) DO UPDATE SET
  first_name = EXCLUDED.first_name,
  last_name = EXCLUDED.last_name,
  species_type_id = EXCLUDED.species_type_id,
  phone = EXCLUDED.phone,
  country = EXCLUDED.country,
  birth_date = EXCLUDED.birth_date,
  reinforced_floor = EXCLUDED.reinforced_floor,
  extra_peanuts = EXCLUDED.extra_peanuts,
  mud_bath_access = EXCLUDED.mud_bath_access,
  pillow = EXCLUDED.pillow,
  marketing_opt_in = EXCLUDED.marketing_opt_in
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
