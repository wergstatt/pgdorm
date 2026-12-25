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
WITH _pgd_inc_base AS MATERIALIZED (
  SELECT booking.booking_id AS _c0, booking.dormitory_id AS _c1, booking.primary_guest_id AS _c2, booking.booking_status_type_id AS _c3, booking.booking_channel_type_id AS _c4, booking.stay AS _c5, booking.reference_code AS _c6, booking.created_at AS _c7, booking.updated_at AS _c8, dormitory.dormitory_id AS _c9, dormitory.region_id AS _c10, dormitory.code AS _c11, dormitory.name AS _c12, dormitory.city AS _c13, dormitory.country AS _c14, dormitory.timezone AS _c15, dormitory.check_in AS _c16, dormitory.check_out AS _c17, dormitory.city_tax AS _c18, dormitory.opened_on AS _c19, lead.guest_id AS _c20, lead.public_id AS _c21, lead.email AS _c22, lead.first_name AS _c23, lead.last_name AS _c24, lead.full_name AS _c25, lead.species_type_id AS _c26, lead.phone AS _c27, lead.country AS _c28, lead.birth_date AS _c29, lead.loyalty_tier_type_id AS _c30, lead.peanut_points AS _c31, lead.reinforced_floor AS _c32, lead.extra_peanuts AS _c33, lead.mud_bath_access AS _c34, lead.pillow AS _c35, lead.marketing_opt_in AS _c36, lead.created_at AS _c37, room.room_id AS _c38, room.dormitory_id AS _c39, room.number AS _c40, room.floor AS _c41, room.room_category_type_id AS _c42, room.max_weight_kg AS _c43, room.max_guests AS _c44, room.amenities AS _c45, room.out_of_service AS _c46
  FROM desk.booking
  JOIN core.dormitory USING (dormitory_id)
  JOIN desk.guest AS lead ON booking.primary_guest_id = lead.guest_id
  LEFT JOIN desk.room_assignment USING (booking_id)
  LEFT JOIN ops.room USING (room_id)
  WHERE booking.dormitory_id = $1 AND booking.booking_status_type_id <> $2
)
SELECT _pgd_inc_base._c0, _pgd_inc_base._c1, _pgd_inc_base._c2, _pgd_inc_base._c3, _pgd_inc_base._c4, _pgd_inc_base._c5, _pgd_inc_base._c6, _pgd_inc_base._c7, _pgd_inc_base._c8, _pgd_inc_base._c9, _pgd_inc_base._c10, _pgd_inc_base._c11, _pgd_inc_base._c12, _pgd_inc_base._c13, _pgd_inc_base._c14, _pgd_inc_base._c15, _pgd_inc_base._c16, _pgd_inc_base._c17, _pgd_inc_base._c18, _pgd_inc_base._c19, _pgd_inc_base._c20, _pgd_inc_base._c21, _pgd_inc_base._c22, _pgd_inc_base._c23, _pgd_inc_base._c24, _pgd_inc_base._c25, _pgd_inc_base._c26, _pgd_inc_base._c27, _pgd_inc_base._c28, _pgd_inc_base._c29, _pgd_inc_base._c30, _pgd_inc_base._c31, _pgd_inc_base._c32, _pgd_inc_base._c33, _pgd_inc_base._c34, _pgd_inc_base._c35, _pgd_inc_base._c36, _pgd_inc_base._c37, _pgd_inc_base._c38, _pgd_inc_base._c39, _pgd_inc_base._c40, _pgd_inc_base._c41, _pgd_inc_base._c42, _pgd_inc_base._c43, _pgd_inc_base._c44, _pgd_inc_base._c45, _pgd_inc_base._c46, _inc_companions._a0, _inc_companions._a1, _inc_companions._a2, _inc_companions._a3, _inc_companions._a4, _inc_companions._a5, _inc_companions._a6, _inc_companions._a7, _inc_companions._a8, _inc_companions._a9, _inc_companions._a10, _inc_companions._a11, _inc_companions._a12, _inc_companions._a13, _inc_companions._a14, _inc_companions._a15, _inc_companions._a16, _inc_companions._a17, _inc_payments._a0, _inc_payments._a1, _inc_payments._a2, _inc_payments._a3, _inc_payments._a4, _inc_payments._a5, _inc_payments._a6, _inc_payments._a7
FROM _pgd_inc_base
LEFT JOIN (
  SELECT booking_guest.booking_id AS _k0, array_agg(guest.guest_id ORDER BY guest.first_name ASC) AS _a0, array_agg(guest.public_id ORDER BY guest.first_name ASC) AS _a1, array_agg(guest.email ORDER BY guest.first_name ASC) AS _a2, array_agg(guest.first_name ORDER BY guest.first_name ASC) AS _a3, array_agg(guest.last_name ORDER BY guest.first_name ASC) AS _a4, array_agg(guest.full_name ORDER BY guest.first_name ASC) AS _a5, array_agg(guest.species_type_id ORDER BY guest.first_name ASC) AS _a6, array_agg(guest.phone ORDER BY guest.first_name ASC) AS _a7, array_agg(guest.country ORDER BY guest.first_name ASC) AS _a8, array_agg(guest.birth_date ORDER BY guest.first_name ASC) AS _a9, array_agg(guest.loyalty_tier_type_id ORDER BY guest.first_name ASC) AS _a10, array_agg(guest.peanut_points ORDER BY guest.first_name ASC) AS _a11, array_agg(guest.reinforced_floor ORDER BY guest.first_name ASC) AS _a12, array_agg(guest.extra_peanuts ORDER BY guest.first_name ASC) AS _a13, array_agg(guest.mud_bath_access ORDER BY guest.first_name ASC) AS _a14, array_agg(guest.pillow ORDER BY guest.first_name ASC) AS _a15, array_agg(guest.marketing_opt_in ORDER BY guest.first_name ASC) AS _a16, array_agg(guest.created_at ORDER BY guest.first_name ASC) AS _a17
  FROM desk.booking_guest AS booking_guest
  JOIN desk.guest USING (guest_id)
  WHERE booking_guest.booking_id = ANY (ARRAY (
    SELECT _pgd_inc_base._c0
    FROM _pgd_inc_base
  ))
  GROUP BY booking_guest.booking_id
) AS _inc_companions ON _inc_companions._k0 = _pgd_inc_base._c0
LEFT JOIN (
  SELECT payment.booking_id AS _k0, array_agg(payment.payment_id ORDER BY payment.payment_id ASC) AS _a0, array_agg(payment.payment_method_type_id ORDER BY payment.payment_id ASC) AS _a1, array_agg(payment.booking_id ORDER BY payment.payment_id ASC) AS _a2, array_agg(payment.amount ORDER BY payment.payment_id ASC) AS _a3, array_agg(payment.paid_at ORDER BY payment.payment_id ASC) AS _a4, array_agg(payment.card_last4 ORDER BY payment.payment_id ASC) AS _a5, array_agg(payment.iban ORDER BY payment.payment_id ASC) AS _a6, array_agg(payment.voucher_code ORDER BY payment.payment_id ASC) AS _a7
  FROM desk.payment AS payment
  WHERE payment.booking_id = ANY (ARRAY (
    SELECT _pgd_inc_base._c0
    FROM _pgd_inc_base
  ))
  GROUP BY payment.booking_id
) AS _inc_payments ON _inc_payments._k0 = _pgd_inc_base._c0
ORDER BY _pgd_inc_base._c6 ASC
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
