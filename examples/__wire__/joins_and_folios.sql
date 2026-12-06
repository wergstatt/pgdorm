-- pgdorm wire transcript · example `joins_and_folios`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 4

-- flush 1 · 1 RTT
-- [1] → 4 rows
SELECT booking.reference_code, guest.full_name
FROM desk.booking_guest
JOIN desk.booking USING (booking_id)
JOIN desk.guest USING (guest_id)
ORDER BY booking.reference_code ASC, guest.first_name ASC
-- [2] → 2 rows
SELECT booking.reference_code, guest.full_name
FROM desk.booking
JOIN desk.guest ON booking.primary_guest_id = guest.guest_id
ORDER BY booking.reference_code ASC

-- flush 2 · 1 RTT
-- [1]
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY
-- [2] → 2 rows
SELECT booking_id, dormitory_id, primary_guest_id, booking_status_type_id, booking_channel_type_id, stay, reference_code, created_at, updated_at
FROM desk.booking
ORDER BY reference_code ASC

-- flush 3 · 1 RTT
-- [1] → 3 rows
SELECT charge_id, booking_id, charge_kind_type_id, description, quantity, unit_price, amount
FROM desk.charge
WHERE booking_id = ANY($1)
ORDER BY charge_id ASC
-- [2] → 4 rows
SELECT booking_guest_id, booking_id, guest_id
FROM desk.booking_guest
WHERE booking_id = ANY($1)
-- [3]
COMMIT

-- flush 4 · 1 RTT
-- [1] → 3 rows
SELECT charge_kind_type.code, charge.amount
FROM desk.charge
JOIN core.charge_kind_type USING (charge_kind_type_id)
ORDER BY charge.charge_id ASC
