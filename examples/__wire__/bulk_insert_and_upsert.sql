-- pgdorm wire transcript · example `bulk_insert_and_upsert`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 7

-- flush 1 · 1 RTT
-- [1]
BEGIN
-- [2] → 1 row
INSERT INTO core.dormitory (region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
RETURNING dormitory_id, region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on

-- flush 2 · 1 RTT
-- [1] → 12 rows
INSERT INTO ops.room (dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8), ($9, $10, $11, $12, $13, $14, $15, $16), ($17, $18, $19, $20, $21, $22, $23, $24), ($25, $26, $27, $28, $29, $30, $31, $32), ($33, $34, $35, $36, $37, $38, $39, $40), ($41, $42, $43, $44, $45, $46, $47, $48), ($49, $50, $51, $52, $53, $54, $55, $56), ($57, $58, $59, $60, $61, $62, $63, $64), ($65, $66, $67, $68, $69, $70, $71, $72), ($73, $74, $75, $76, $77, $78, $79, $80), ($81, $82, $83, $84, $85, $86, $87, $88), ($89, $90, $91, $92, $93, $94, $95, $96)
RETURNING room_id, dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service

-- flush 3 · 1 RTT
-- [1]
COMMIT

-- flush 4 · 1 RTT
-- [1] → 3 affected
INSERT INTO desk.guest (email, first_name, last_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5, u.c6, u.c7, u.c8, u.c9, u.c10, u.c11, u.c12, u.c13
FROM unnest($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, c6, c7, c8, c9, c10, c11, c12, c13, ord)
ORDER BY u.ord

-- flush 5 · 1 RTT
-- [1] → 2 rows
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE email = ANY($1)
ORDER BY first_name ASC

-- flush 6 · 1 RTT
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
  reinforced_floor = EXCLUDED.reinforced_floor,
  extra_peanuts = EXCLUDED.extra_peanuts,
  mud_bath_access = EXCLUDED.mud_bath_access,
  pillow = EXCLUDED.pillow,
  marketing_opt_in = EXCLUDED.marketing_opt_in
RETURNING guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at

-- flush 7 · 1 RTT
-- [1] → 2 rows
WITH bonus_batch AS (
  SELECT b.email, b.bonus
  FROM unnest($1, $2) WITH ORDINALITY AS b(email, bonus, ord)
)
UPDATE desk.guest
SET peanut_points = guest.peanut_points + bonus_batch.bonus
FROM bonus_batch
WHERE guest.email = bonus_batch.email
RETURNING guest.first_name, guest.peanut_points
