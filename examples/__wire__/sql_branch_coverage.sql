-- pgdorm wire transcript · example `sql_branch_coverage`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 5

-- flush 1 · 1 RTT
-- [1] → 3 rows
SELECT guest_id, CASE WHEN peanut_points >= $1 THEN $2 ELSE $3 END, coalesce(phone, $4), nullif(country, $5)
FROM desk.guest
WHERE country = $6 OR peanut_points >= $7
ORDER BY guest_id ASC
/* op:desk.guest_branch_summary */

-- flush 2 · 1 RTT
-- [1] → 12 rows
SELECT dormitory.code, room.number
FROM core.dormitory
LEFT JOIN ops.room USING (dormitory_id)
ORDER BY dormitory.dormitory_id ASC

-- flush 3 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
UPDATE desk.guest
SET peanut_points = peanut_points + $1
WHERE email = $2
RETURNING guest_id
-- [3]
UPDATE desk.guest
SET peanut_points = peanut_points + $1
WHERE email = $2
RETURNING guest_id
-- [4]
COMMIT

-- flush 4 · 1 RTT
-- [1] → 2 rows
INSERT INTO desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5, u.c6, u.c7, u.c8, u.c9, u.c10, u.c11, u.c12, u.c13
FROM unnest($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, c6, c7, c8, c9, c10, c11, c12, c13, ord)
ORDER BY u.ord
ON CONFLICT (email) DO UPDATE SET
  first_name = EXCLUDED.first_name,
  last_name = EXCLUDED.last_name,
  species_type_id = EXCLUDED.species_type_id,
  phone = EXCLUDED.phone,
  country = EXCLUDED.country,
  birth_date = EXCLUDED.birth_date,
  loyalty_tier_type_id = EXCLUDED.loyalty_tier_type_id,
  peanut_points = EXCLUDED.peanut_points,
  reinforced_floor = EXCLUDED.reinforced_floor,
  extra_peanuts = EXCLUDED.extra_peanuts,
  mud_bath_access = EXCLUDED.mud_bath_access,
  pillow = EXCLUDED.pillow,
  marketing_opt_in = EXCLUDED.marketing_opt_in
RETURNING email

-- flush 5 · 1 RTT
-- [1]
BEGIN READ ONLY
-- [2] → 1 row
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE email = $1
-- [3]
COMMIT
