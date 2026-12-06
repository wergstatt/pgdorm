-- pgdorm wire transcript · example `nested_hydration_and_graphs`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 5

-- flush 1 · 1 RTT
-- [1] → 2 rows
SELECT booking.booking_id, booking.reference_code, guest.guest_id, guest.full_name, dormitory.dormitory_id, dormitory.code, dormitory.city, region.region_id, region.name, room.room_id, room.number
FROM desk.booking
JOIN desk.guest ON booking.primary_guest_id = guest.guest_id
JOIN core.dormitory USING (dormitory_id)
LEFT JOIN core.region USING (region_id)
LEFT JOIN desk.room_assignment USING (booking_id)
LEFT JOIN ops.room USING (room_id)
ORDER BY booking.reference_code ASC

-- flush 2 · 1 RTT
-- [1] → 6 rows
SELECT booking.reference_code, charge.charge_id, payment.payment_id
FROM desk.booking
JOIN desk.charge USING (booking_id)
JOIN desk.payment USING (booking_id)
WHERE booking.reference_code = $1

-- flush 3 · 1 RTT
-- [1]
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY
-- [2] → 2 rows
SELECT booking_id, dormitory_id, primary_guest_id, booking_status_type_id, booking_channel_type_id, stay, reference_code, created_at, updated_at
FROM desk.booking
ORDER BY reference_code ASC

-- flush 4 · 1 RTT
-- [1] → 4 rows
SELECT charge_id, booking_id, charge_kind_type_id, description, quantity, unit_price, amount
FROM desk.charge
WHERE booking_id = ANY($1)
ORDER BY charge_id ASC
-- [2] → 2 rows
SELECT payment_id, payment_method_type_id, booking_id, amount, paid_at, card_last4, iban, voucher_code
FROM desk.payment
WHERE booking_id = ANY($1)
ORDER BY payment_id ASC
-- [3]
COMMIT

-- flush 5 · 1 RTT
-- [1] → 2 rows
SELECT reference_code
FROM desk.booking
ORDER BY reference_code ASC
