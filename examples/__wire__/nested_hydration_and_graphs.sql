-- pgdorm wire transcript · example `nested_hydration_and_graphs`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 4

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
-- [1] → 2 rows
SELECT booking.booking_id, booking.reference_code, _inc_charges.items, _inc_payments.items
FROM desk.booking
LEFT JOIN LATERAL (
  SELECT coalesce(jsonb_agg(jsonb_build_array(charge.charge_id, cast(charge.amount AS TEXT)) ORDER BY charge.charge_id ASC), jsonb_build_array()) AS items
  FROM desk.charge AS charge
  WHERE charge.booking_id = booking.booking_id
) AS _inc_charges ON TRUE
LEFT JOIN LATERAL (
  SELECT coalesce(jsonb_agg(jsonb_build_array(payment.payment_id, cast(payment.amount AS TEXT)) ORDER BY payment.payment_id ASC), jsonb_build_array()) AS items
  FROM desk.payment AS payment
  WHERE payment.booking_id = booking.booking_id
) AS _inc_payments ON TRUE
ORDER BY booking.reference_code ASC

-- flush 4 · 1 RTT
-- [1] → 2 rows
SELECT reference_code
FROM desk.booking
ORDER BY reference_code ASC
