-- pgdorm wire transcript · example `semi_and_anti_joins`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 1

-- flush 1 · 1 RTT
-- [1] → 1 row
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE EXISTS (
  SELECT 1
  FROM desk.booking
  WHERE booking.primary_guest_id = guest.guest_id AND booking.booking_status_type_id = $1
)
ORDER BY first_name ASC
-- [2] → 1 row
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE NOT EXISTS (
  SELECT 1
  FROM desk.booking
  WHERE booking.primary_guest_id = guest.guest_id
)
ORDER BY first_name ASC
-- [3] → 2 rows
SELECT region_id, code, name, parent_region_id
FROM core.region
WHERE NOT EXISTS (
  SELECT 1
  FROM core.region AS child_region
  WHERE child_region.parent_region_id = region.region_id
)
ORDER BY code ASC
