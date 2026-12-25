-- pgdorm wire transcript · example `fts_jsonpath_and_dml`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 13

-- flush · 1 RTT
-- [1] → 2 rows
SELECT title, ts_rank(to_tsvector(cast($1 AS REGCONFIG), body), websearch_to_tsquery(cast($2 AS REGCONFIG), $3)) AS rank, ts_rank_cd(to_tsvector(cast($4 AS REGCONFIG), body), phraseto_tsquery(cast($5 AS REGCONFIG), $6)) AS cd_rank
FROM desk.guest_review
WHERE to_tsvector(cast($7 AS REGCONFIG), body) @@ websearch_to_tsquery(cast($8 AS REGCONFIG), $9) OR to_tsvector(cast($10 AS REGCONFIG), body) @@ plainto_tsquery(cast($11 AS REGCONFIG), $12) OR to_tsvector(cast($13 AS REGCONFIG), body) @@ to_tsquery(cast($14 AS REGCONFIG), $15)
ORDER BY ts_rank(to_tsvector(cast($16 AS REGCONFIG), body), websearch_to_tsquery(cast($17 AS REGCONFIG), $18)) DESC, guest_review_id ASC

-- flush · 1 RTT
-- [1] → 2 rows
SELECT concat($1, title, $2) AS label, ts_rank(tsvector_concat(setweight(to_tsvector(cast($3 AS REGCONFIG), title), cast($4 AS "char")), setweight(to_tsvector(cast($5 AS REGCONFIG), body), cast($6 AS "char"))), plainto_tsquery(cast($7 AS REGCONFIG), $8))
FROM desk.guest_review
WHERE title ILIKE $9 ESCAPE $10
ORDER BY guest_review_id ASC

-- flush · 1 RTT
-- [1] → 2 rows
WITH _pgd_inc_base AS MATERIALIZED (
  SELECT title AS _c0, score AS _c1, guest_review_id AS _k0
  FROM desk.guest_review
  WHERE score >= $1
)
SELECT _pgd_inc_base._c0, _pgd_inc_base._c1, _inc_tags._a0
FROM _pgd_inc_base
LEFT JOIN (
  SELECT guest_review_tag.guest_review_id AS _k0, array_agg(guest_review_tag.tag ORDER BY guest_review_tag.tag ASC) AS _a0
  FROM desk.guest_review_tag AS guest_review_tag
  WHERE guest_review_tag.guest_review_id = ANY (ARRAY (
    SELECT _pgd_inc_base._k0
    FROM _pgd_inc_base
  ))
  GROUP BY guest_review_tag.guest_review_id
) AS _inc_tags ON _inc_tags._k0 = _pgd_inc_base._k0
ORDER BY _pgd_inc_base._k0 ASC

-- flush · 1 RTT
-- [1]
SELECT guest.first_name, top_note.title, top_note.score
FROM desk.guest
LEFT JOIN LATERAL (
  SELECT guest_review.title, guest_review.score
  FROM desk.guest_review
  WHERE guest_review.guest_id = guest.guest_id
  ORDER BY guest_review.score DESC
  LIMIT $1
) AS top_note ON TRUE
WHERE guest.peanut_points >= $2
ORDER BY guest.guest_id ASC

-- flush · 1 RTT
-- [1] → 2 rows
WITH ranked_reviews AS (
  SELECT title, score, row_number() OVER (PARTITION BY guest_id ORDER BY score DESC) AS rn
  FROM desk.guest_review
)
SELECT title, score
FROM ranked_reviews
WHERE rn = $1
ORDER BY score DESC

-- flush · 1 RTT
-- [1] → 1 row
SELECT string_agg(title, $1 ORDER BY score DESC) AS titles, percentile_cont($2) WITHIN GROUP (ORDER BY score ASC) AS p95, array_agg(title ORDER BY score DESC) AS titles_arr, jsonb_agg(to_jsonb(title) ORDER BY score DESC) AS titles_json
FROM desk.guest_review

-- flush · 1 RTT
-- [1] → 2 rows
INSERT INTO desk.guest_review_archive (guest_id, title, score)
SELECT guest_id, title, score
FROM desk.guest_review
WHERE score >= $1
RETURNING title

-- flush · 1 RTT
-- [1]
UPDATE desk.guest_review
SET
  score = guest_review.score + $1,
  featured = $2
FROM desk.guest
WHERE guest_review.guest_id = guest.guest_id AND guest.peanut_points >= $3
RETURNING guest_review.title, guest_review.score

-- flush · 1 RTT
-- [1] → 1 row
SELECT guest_id
FROM desk.guest
ORDER BY guest_id ASC
LIMIT $1

-- flush · 1 RTT
-- [1] → 1 row
WITH purged AS (
  DELETE FROM desk.guest_review
  USING desk.guest
  WHERE guest_review.guest_id = guest.guest_id AND guest_review.score >= $1
  RETURNING guest_review.title, guest_review.score
)
INSERT INTO desk.guest_review_archive (guest_id, title, score)
SELECT $2, title, score
FROM purged
RETURNING title, score

-- flush · 1 RTT
-- [1]
BEGIN
-- [2] → 2 affected
INSERT INTO core.region (region_id, code, name, parent_region_id)
SELECT u.c0, u.c1, u.c2, u.c3
FROM unnest($1, $2, $3, $4) WITH ORDINALITY AS u(c0, c1, c2, c3, ord)
ORDER BY u.ord

-- flush · 1 RTT
-- [1]
COMMIT

-- flush · 1 RTT
-- [1] → 2 rows
SELECT code, parent_region_id
FROM core.region
WHERE region_id = $1 OR region_id = $2
ORDER BY region_id ASC
