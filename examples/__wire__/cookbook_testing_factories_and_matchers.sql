-- pgdorm wire transcript · example `cookbook_testing_factories_and_matchers`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 32

-- flush · 1 RTT
-- [1] → 1 row
INSERT INTO desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
INSERT INTO core.region (code, name, parent_region_id)
VALUES ($1, $2, $3)
RETURNING region_id, code, name, parent_region_id

-- flush · 1 RTT
-- [1] → 1 row
INSERT INTO core.region (code, name, parent_region_id)
VALUES ($1, $2, $3)
RETURNING region_id, code, name, parent_region_id

-- flush · 1 RTT
-- [1] → 1 row
INSERT INTO core.dormitory (region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
RETURNING dormitory_id, region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on

-- flush · 1 RTT
-- [1]
COMMIT

-- flush · 1 RTT
-- [1] → 2 rows
INSERT INTO desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5, u.c6, u.c7, u.c8, u.c9, u.c10, u.c11, u.c12, u.c13
FROM unnest($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, c6, c7, c8, c9, c10, c11, c12, c13, ord)
ORDER BY u.ord
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 3 rows
INSERT INTO desk.booking (dormitory_id, primary_guest_id, booking_status_type_id, booking_channel_type_id, stay, reference_code)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5
FROM unnest($1, $2, $3, $4, $5, $6) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, ord)
ORDER BY u.ord
RETURNING booking_id, dormitory_id, primary_guest_id, booking_status_type_id, booking_channel_type_id, stay, reference_code, created_at, updated_at

-- flush · 1 RTT
-- [1]
COMMIT

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
INSERT INTO ops.room (dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
RETURNING room_id, dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service

-- flush · 1 RTT
-- [1] → 1 row
INSERT INTO desk.room_assignment (room_id, stay, booking_id)
VALUES ($1, $2, $3)
RETURNING room_assignment_id, room_id, stay, booking_id

-- flush · 1 RTT
-- [1]
COMMIT

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 2 rows
INSERT INTO desk.booking_guest (booking_id, guest_id)
SELECT u.c0, u.c1
FROM unnest($1, $2) WITH ORDINALITY AS u(c0, c1, ord)
ORDER BY u.ord
RETURNING booking_guest_id, booking_id, guest_id

-- flush · 1 RTT
-- [1]
COMMIT

-- flush · 1 RTT
-- [1] → 1 row
INSERT INTO desk.payment (payment_method_type_id, booking_id, amount, iban)
VALUES ($1, $2, $3, $4)
RETURNING payment_id, payment_method_type_id, booking_id, amount, paid_at, iban

-- flush · 1 RTT
-- [1] → 1 row
INSERT INTO desk.payment (payment_method_type_id, booking_id, amount, card_last4)
VALUES ($1, $2, $3, $4)
RETURNING payment_id, payment_method_type_id, booking_id, amount, paid_at, card_last4

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
INSERT INTO desk.rate_plan (dormitory_id, name)
VALUES ($1, $2)
RETURNING rate_plan_id, dormitory_id, name

-- flush · 1 RTT
-- [1] → 1 row
INSERT INTO desk.stay_quote (dormitory_id, guest_id, rate_plan_id, nightly_price)
VALUES ($1, $2, $3, $4)
RETURNING stay_quote_id, dormitory_id, guest_id, rate_plan_id, nightly_price

-- flush · 1 RTT
-- [1]
COMMIT

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
INSERT INTO core.dormitory (region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
RETURNING dormitory_id, region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on

-- flush · 1 RTT
-- [1] → 1 row
INSERT INTO desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at

-- flush · 1 RTT
-- [1] → 1 row
INSERT INTO desk.booking (dormitory_id, primary_guest_id, booking_status_type_id, booking_channel_type_id, stay, reference_code)
VALUES ($1, $2, $3, $4, $5, $6)
RETURNING booking_id, dormitory_id, primary_guest_id, booking_status_type_id, booking_channel_type_id, stay, reference_code, created_at, updated_at

-- flush · 1 RTT
-- [1] → 1 row
INSERT INTO ops.room (dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
RETURNING room_id, dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service

-- flush · 1 RTT
-- [1] → 1 row
INSERT INTO desk.room_assignment (room_id, stay, booking_id)
VALUES ($1, $2, $3)
RETURNING room_assignment_id, room_id, stay, booking_id

-- flush · 1 RTT
-- [1]
COMMIT

-- flush · 1 RTT
-- [1] → 2 rows
SELECT dormitory_id, region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on
FROM core.dormitory
ORDER BY dormitory_id ASC

-- flush · 1 RTT
-- [1] → 2 rows
SELECT region_id, code, name, parent_region_id
FROM core.region
ORDER BY region_id ASC

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
INSERT INTO desk.rate_plan (dormitory_id, name)
VALUES ($1, $2)
RETURNING rate_plan_id, dormitory_id, name

-- flush · 1 RTT
-- [1] → 1 row
INSERT INTO desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at

-- flush · 1 RTT
-- [1] → 1 row
INSERT INTO desk.stay_quote (dormitory_id, guest_id, rate_plan_id, nightly_price)
VALUES ($1, $2, $3, $4)
RETURNING stay_quote_id, dormitory_id, guest_id, rate_plan_id, nightly_price

-- flush · 1 RTT
-- [1]
COMMIT

-- flush · 1 RTT
-- [1] → 2 rows
SELECT booking.booking_id, booking.dormitory_id, booking.primary_guest_id, booking.booking_status_type_id, booking.booking_channel_type_id, booking.stay, booking.reference_code, booking.created_at, booking.updated_at, dormitory.dormitory_id, dormitory.region_id, dormitory.code, dormitory.name, dormitory.city, dormitory.country, dormitory.timezone, dormitory.check_in, dormitory.check_out, dormitory.city_tax, dormitory.opened_on, lead.guest_id, lead.public_id, lead.email, lead.first_name, lead.last_name, lead.full_name, lead.species_type_id, lead.phone, lead.country, lead.birth_date, lead.loyalty_tier_type_id, lead.peanut_points, lead.reinforced_floor, lead.extra_peanuts, lead.mud_bath_access, lead.pillow, lead.marketing_opt_in, lead.created_at, room.room_id, room.dormitory_id, room.number, room.floor, room.room_category_type_id, room.max_weight_kg, room.max_guests, room.amenities, room.out_of_service, _inc_companions.items, _inc_payments.items
FROM desk.booking
JOIN core.dormitory USING (dormitory_id)
JOIN desk.guest AS lead ON booking.primary_guest_id = lead.guest_id
LEFT JOIN desk.room_assignment USING (booking_id)
LEFT JOIN ops.room USING (room_id)
CROSS JOIN LATERAL (
  SELECT coalesce(jsonb_agg(jsonb_build_array(guest.guest_id, guest.public_id, guest.email, guest.first_name, guest.last_name, guest.full_name, guest.species_type_id, guest.phone, guest.country, guest.birth_date, guest.loyalty_tier_type_id, guest.peanut_points, guest.reinforced_floor, guest.extra_peanuts, guest.mud_bath_access, guest.pillow, guest.marketing_opt_in, guest.created_at) ORDER BY guest.first_name ASC), jsonb_build_array()) AS items
  FROM desk.booking_guest AS booking_guest
  JOIN desk.guest USING (guest_id)
  WHERE booking_guest.booking_id = booking.booking_id
) AS _inc_companions
CROSS JOIN LATERAL (
  SELECT coalesce(jsonb_agg(jsonb_build_array(payment.payment_id, payment.payment_method_type_id, payment.booking_id, cast(payment.amount AS TEXT), payment.paid_at, payment.card_last4, payment.iban, payment.voucher_code) ORDER BY payment.payment_id ASC), jsonb_build_array()) AS items
  FROM desk.payment AS payment
  WHERE payment.booking_id = booking.booking_id
) AS _inc_payments
WHERE booking.dormitory_id = $1 AND booking.booking_status_type_id <> $2
ORDER BY booking.reference_code ASC
/* op:desk.active_folios */

-- flush · 1 RTT
-- [1] → 1 row
SELECT stay_quote.stay_quote_id, stay_quote.dormitory_id, stay_quote.guest_id, stay_quote.rate_plan_id, stay_quote.nightly_price, rate_plan.rate_plan_id, rate_plan.dormitory_id, rate_plan.name, guest.guest_id, guest.public_id, guest.email, guest.first_name, guest.last_name, guest.full_name, guest.species_type_id, guest.phone, guest.country, guest.birth_date, guest.loyalty_tier_type_id, guest.peanut_points, guest.reinforced_floor, guest.extra_peanuts, guest.mud_bath_access, guest.pillow, guest.marketing_opt_in, guest.created_at
FROM desk.stay_quote
JOIN desk.rate_plan USING (dormitory_id, rate_plan_id)
JOIN desk.guest USING (guest_id)
WHERE stay_quote.dormitory_id = $1
ORDER BY stay_quote.stay_quote_id ASC
/* op:desk.dorm_quotes */
