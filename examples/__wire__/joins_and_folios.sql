-- pgdorm wire transcript · example `joins_and_folios`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 3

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
-- [1] → 2 rows
SELECT booking.booking_id, booking.reference_code, _inc_charges.items, _inc_members.items
FROM desk.booking
LEFT JOIN LATERAL (
  SELECT coalesce(jsonb_agg(jsonb_build_array(charge.charge_id, cast(charge.amount AS TEXT)) ORDER BY charge.charge_id ASC), jsonb_build_array()) AS items
  FROM desk.charge AS charge
  WHERE charge.booking_id = booking.booking_id
) AS _inc_charges ON TRUE
LEFT JOIN LATERAL (
  SELECT coalesce(jsonb_agg(jsonb_build_array(booking_guest.guest_id)), jsonb_build_array()) AS items
  FROM desk.booking_guest AS booking_guest
  WHERE booking_guest.booking_id = booking.booking_id
) AS _inc_members ON TRUE
ORDER BY booking.reference_code ASC

-- flush 3 · 1 RTT
-- [1] → 3 rows
SELECT charge_kind_type.code, charge.amount
FROM desk.charge
JOIN core.charge_kind_type USING (charge_kind_type_id)
ORDER BY charge.charge_id ASC
