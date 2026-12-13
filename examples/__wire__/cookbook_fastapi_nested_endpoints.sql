-- pgdorm wire transcript · example `cookbook_fastapi_nested_endpoints`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 10

-- flush 1 · 1 RTT
-- [1] → 1 row
INSERT INTO desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
RETURNING guest_id, email, full_name

-- flush 2 · 1 RTT
-- [1] → 1 row
INSERT INTO desk.booking (dormitory_id, primary_guest_id, booking_status_type_id, booking_channel_type_id, stay, reference_code)
VALUES ($1, $2, $3, $4, $5, $6)
RETURNING booking_id, reference_code, stay

-- flush 3 · 1 RTT
-- [1] → 1 row
INSERT INTO desk.booking (dormitory_id, primary_guest_id, booking_status_type_id, booking_channel_type_id, stay, reference_code)
VALUES ($1, $2, $3, $4, $5, $6)
RETURNING booking_id, reference_code, stay

-- flush 4 · 1 RTT
-- [1] → 1 row
UPDATE desk.booking
SET
  stay = $1,
  updated_at = now()
WHERE booking_id = $2
RETURNING booking_id, reference_code, stay

-- flush 5 · 1 RTT
-- [1] → 1 affected
INSERT INTO desk.room_assignment (room_id, stay, booking_id)
VALUES ($1, $2, $3)

-- flush 6 · 1 RTT
-- [1] → 1 affected
INSERT INTO desk.booking_guest (booking_id, guest_id)
VALUES ($1, $2)

-- flush 7 · 1 RTT
-- [1] → 1 affected
INSERT INTO desk.payment (payment_method_type_id, booking_id, amount, iban)
VALUES ($1, $2, $3, $4)

-- flush 8 · 1 RTT
-- [1] → 2 rows
SELECT booking.booking_id, booking.dormitory_id, booking.primary_guest_id, booking.booking_status_type_id, booking.booking_channel_type_id, booking.stay, booking.reference_code, booking.created_at, booking.updated_at, dormitory.dormitory_id, dormitory.region_id, dormitory.code, dormitory.name, dormitory.city, dormitory.country, dormitory.timezone, dormitory.check_in, dormitory.check_out, dormitory.city_tax, dormitory.opened_on, lead.guest_id, lead.public_id, lead.email, lead.first_name, lead.last_name, lead.full_name, lead.species_type_id, lead.phone, lead.country, lead.birth_date, lead.loyalty_tier_type_id, lead.peanut_points, lead.preferences, lead.marketing_opt_in, lead.created_at, companion.guest_id, companion.public_id, companion.email, companion.first_name, companion.last_name, companion.full_name, companion.species_type_id, companion.phone, companion.country, companion.birth_date, companion.loyalty_tier_type_id, companion.peanut_points, companion.preferences, companion.marketing_opt_in, companion.created_at, room.room_id, room.dormitory_id, room.number, room.floor, room.room_category_type_id, room.max_weight_kg, room.max_guests, room.amenities, room.out_of_service, payment.payment_id, payment.payment_method_type_id, payment.booking_id, payment.amount, payment.paid_at, payment.card_last4, payment.iban, payment.voucher_code
FROM desk.booking
JOIN core.dormitory USING (dormitory_id)
JOIN desk.guest AS lead ON booking.primary_guest_id = lead.guest_id
LEFT JOIN desk.booking_guest USING (booking_id)
LEFT JOIN desk.guest AS companion ON booking_guest.guest_id = companion.guest_id
LEFT JOIN desk.room_assignment USING (booking_id)
LEFT JOIN ops.room USING (room_id)
LEFT JOIN desk.payment USING (booking_id)
ORDER BY booking.reference_code ASC

-- flush 9 · 1 RTT
-- [1] → 2 rows
SELECT booking.booking_id, booking.dormitory_id, booking.primary_guest_id, booking.booking_status_type_id, booking.booking_channel_type_id, booking.stay, booking.reference_code, booking.created_at, booking.updated_at, dormitory.dormitory_id, dormitory.region_id, dormitory.code, dormitory.name, dormitory.city, dormitory.country, dormitory.timezone, dormitory.check_in, dormitory.check_out, dormitory.city_tax, dormitory.opened_on, lead.guest_id, lead.public_id, lead.email, lead.first_name, lead.last_name, lead.full_name, lead.species_type_id, lead.phone, lead.country, lead.birth_date, lead.loyalty_tier_type_id, lead.peanut_points, lead.preferences, lead.marketing_opt_in, lead.created_at, companion.guest_id, companion.public_id, companion.email, companion.first_name, companion.last_name, companion.full_name, companion.species_type_id, companion.phone, companion.country, companion.birth_date, companion.loyalty_tier_type_id, companion.peanut_points, companion.preferences, companion.marketing_opt_in, companion.created_at, room.room_id, room.dormitory_id, room.number, room.floor, room.room_category_type_id, room.max_weight_kg, room.max_guests, room.amenities, room.out_of_service, payment.payment_id, payment.payment_method_type_id, payment.booking_id, payment.amount, payment.paid_at, payment.card_last4, payment.iban, payment.voucher_code
FROM desk.booking
JOIN core.dormitory USING (dormitory_id)
JOIN desk.guest AS lead ON booking.primary_guest_id = lead.guest_id
LEFT JOIN desk.booking_guest USING (booking_id)
LEFT JOIN desk.guest AS companion ON booking_guest.guest_id = companion.guest_id
LEFT JOIN desk.room_assignment USING (booking_id)
LEFT JOIN ops.room USING (room_id)
LEFT JOIN desk.payment USING (booking_id)
ORDER BY booking.reference_code ASC

-- flush 10 · 1 RTT
-- [1] → 1 row
DELETE FROM desk.booking
WHERE booking_id = $1
RETURNING booking_id, reference_code
