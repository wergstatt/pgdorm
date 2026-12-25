-- pgdorm wire transcript · example `joins_and_folios`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 3

-- flush · 1 RTT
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

-- flush · 1 RTT
-- [1] → 2 rows
WITH _pgd_inc_base AS MATERIALIZED (
  SELECT booking_id AS _c0, reference_code AS _c1
  FROM desk.booking
)
SELECT _pgd_inc_base._c0, _pgd_inc_base._c1, _inc_charges._a0, _inc_charges._a1, _inc_members._a0
FROM _pgd_inc_base
LEFT JOIN (
  SELECT charge.booking_id AS _k0, array_agg(charge.charge_id ORDER BY charge.charge_id ASC) AS _a0, array_agg(charge.amount ORDER BY charge.charge_id ASC) AS _a1
  FROM desk.charge AS charge
  WHERE charge.booking_id = ANY (ARRAY (
    SELECT _pgd_inc_base._c0
    FROM _pgd_inc_base
  ))
  GROUP BY charge.booking_id
) AS _inc_charges ON _inc_charges._k0 = _pgd_inc_base._c0
LEFT JOIN (
  SELECT booking_guest.booking_id AS _k0, array_agg(booking_guest.guest_id) AS _a0
  FROM desk.booking_guest AS booking_guest
  WHERE booking_guest.booking_id = ANY (ARRAY (
    SELECT _pgd_inc_base._c0
    FROM _pgd_inc_base
  ))
  GROUP BY booking_guest.booking_id
) AS _inc_members ON _inc_members._k0 = _pgd_inc_base._c0
ORDER BY _pgd_inc_base._c1 ASC

-- flush · 1 RTT
-- [1] → 3 rows
SELECT charge_kind_type.code, charge.amount
FROM desk.charge
JOIN core.charge_kind_type USING (charge_kind_type_id)
ORDER BY charge.charge_id ASC
