-- pgdorm wire transcript · example `keyset_pagination_plans`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 5

-- flush · 1 RTT
-- [1] → 2 rows
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
ORDER BY last_name ASC, guest_id ASC
LIMIT $1

-- flush · 1 RTT
-- [1] → 2 rows
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE (last_name, guest_id) > ($1, $2)
ORDER BY last_name ASC, guest_id ASC
LIMIT $3
/* op:examples.guest_keyset_page */

-- flush · 1 RTT
-- [1] → 2 rows
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE (last_name, guest_id) > ($1, $2)
ORDER BY last_name ASC, guest_id ASC
LIMIT $3

-- flush · 1 RTT
-- [1] → 2 rows
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
ORDER BY last_name ASC, guest_id ASC
LIMIT $1
OFFSET $2

-- flush · 1 RTT
-- [1] → 1 row
WITH _pgd_inc_base AS MATERIALIZED (
  SELECT code AS _c0, dormitory_id AS _k0
  FROM core.dormitory
  WHERE code = $1
)
SELECT _pgd_inc_base._c0, _inc_rooms._a0, _inc_rooms._a1
FROM _pgd_inc_base
LEFT JOIN (
  SELECT room.dormitory_id AS _k0, array_agg(room.number ORDER BY room.number ASC) AS _a0, array_agg(room.floor ORDER BY room.number ASC) AS _a1
  FROM ops.room AS room
  WHERE room.dormitory_id = ANY (ARRAY (
    SELECT _pgd_inc_base._k0
    FROM _pgd_inc_base
  ))
  GROUP BY room.dormitory_id
) AS _inc_rooms ON _inc_rooms._k0 = _pgd_inc_base._k0
/* op:examples.dorm_include_rooms */
