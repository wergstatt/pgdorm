-- pgdorm wire transcript · example `nested_hydration_and_graphs`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 4

-- flush · 1 RTT
-- [1] → 2 rows
SELECT booking.booking_id, booking.reference_code, guest.guest_id, guest.full_name, dormitory.dormitory_id, dormitory.code, dormitory.city, region.region_id, region.name, room.room_id, room.number
FROM desk.booking
JOIN desk.guest ON booking.primary_guest_id = guest.guest_id
JOIN core.dormitory USING (dormitory_id)
LEFT JOIN core.region USING (region_id)
LEFT JOIN desk.room_assignment USING (booking_id)
LEFT JOIN ops.room USING (room_id)
ORDER BY booking.reference_code ASC

-- flush · 1 RTT
-- [1] → 6 rows
SELECT booking.reference_code, charge.charge_id, payment.payment_id
FROM desk.booking
JOIN desk.charge USING (booking_id)
JOIN desk.payment USING (booking_id)
WHERE booking.reference_code = $1

-- flush · 1 RTT
-- [1] → 2 rows
WITH _pgd_inc_base AS MATERIALIZED (
  SELECT booking_id AS _c0, reference_code AS _c1
  FROM desk.booking
)
SELECT _pgd_inc_base._c0, _pgd_inc_base._c1, _inc_charges._a0, _inc_charges._a1, _inc_payments._a0, _inc_payments._a1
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
  SELECT payment.booking_id AS _k0, array_agg(payment.payment_id ORDER BY payment.payment_id ASC) AS _a0, array_agg(payment.amount ORDER BY payment.payment_id ASC) AS _a1
  FROM desk.payment AS payment
  WHERE payment.booking_id = ANY (ARRAY (
    SELECT _pgd_inc_base._c0
    FROM _pgd_inc_base
  ))
  GROUP BY payment.booking_id
) AS _inc_payments ON _inc_payments._k0 = _pgd_inc_base._c0
ORDER BY _pgd_inc_base._c1 ASC

-- flush · 1 RTT
-- [1] → 1 row
WITH _p AS MATERIALIZED (
  SELECT code AS _c0, region_id AS _c1
  FROM core.region
),
_c0_r AS MATERIALIZED (
  SELECT dormitory.region_id AS _pk0, dormitory.code AS _s0, dormitory.dormitory_id AS _x1
  FROM core.dormitory AS dormitory
  WHERE dormitory.region_id = ANY (ARRAY (
    SELECT _p._c1
    FROM _p
  ))
),
_c0_0_r AS MATERIALIZED (
  SELECT booking.dormitory_id AS _pk0, booking.reference_code AS _s0
  FROM desk.booking AS booking
  WHERE booking.dormitory_id = ANY (ARRAY (
    SELECT DISTINCT _c0_r._x1
    FROM _c0_r
  ))
),
_c0_0_a AS (
  SELECT _c0_0_r._pk0 AS _k0, json_agg(json_build_object('reference_code', _c0_0_r._s0) ORDER BY _c0_0_r._s0 ASC) AS items
  FROM _c0_0_r
  GROUP BY _c0_0_r._pk0
),
_c0_a AS (
  SELECT _c0_r._pk0 AS _k0, json_agg(json_build_object('code', _c0_r._s0, 'bookings', coalesce(_c0_0_a.items, '[]'::json)) ORDER BY _c0_r._s0 ASC) AS items
  FROM _c0_r
  LEFT JOIN _c0_0_a ON _c0_0_a._k0 = _c0_r._x1
  GROUP BY _c0_r._pk0
)
SELECT coalesce(json_agg(json_build_object('code', _p._c0, 'dormitories', coalesce(_c0_a.items, '[]'::json)) ORDER BY _p._c0 ASC), '[]'::json)
FROM _p
LEFT JOIN _c0_a ON _c0_a._k0 = _p._c1
