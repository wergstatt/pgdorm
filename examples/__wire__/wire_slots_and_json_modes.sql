-- pgdorm wire transcript · example `wire_slots_and_json_modes`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 5

-- flush · 1 RTT
-- [1] → 5 rows
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
ORDER BY guest_id ASC
-- [2] → 5 rows
SELECT guest_id, first_name, peanut_points
FROM desk.guest
ORDER BY guest_id ASC

-- flush · 1 RTT
-- [1] → 2 rows
SELECT title, score
FROM desk.guest_review
ORDER BY guest_review_id ASC

-- flush · 1 RTT
-- [1] → 1 row
SELECT coalesce(json_agg(json_build_object('title', _pgdorm_j.title, 'score', (_pgdorm_j.score)::text)), '[]'::json)
FROM (
  SELECT title, score
  FROM desk.guest_review
  ORDER BY guest_review_id ASC
) AS _pgdorm_j

-- flush · 1 RTT
-- [1] → 1 row
SELECT title, ts_rank(to_tsvector(cast($1 AS REGCONFIG), body), websearch_to_tsquery(cast($2 AS REGCONFIG), $3)) AS rank
FROM desk.guest_review
WHERE to_tsvector(cast($4 AS REGCONFIG), body) @@ websearch_to_tsquery(cast($5 AS REGCONFIG), $6) AND featured IS TRUE
ORDER BY ts_rank(to_tsvector(cast($7 AS REGCONFIG), body), websearch_to_tsquery(cast($8 AS REGCONFIG), $9)) DESC

-- flush · 1 RTT
-- [1] → 1 row
INSERT INTO desk.guest_review_archive (guest_id, title, score)
SELECT guest_id, title, score
FROM desk.guest_review
WHERE score >= $1
RETURNING title
