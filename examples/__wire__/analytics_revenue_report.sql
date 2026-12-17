-- pgdorm wire transcript · example `analytics_revenue_report`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 1

-- flush 1 · 1 RTT
-- [1] → 3 rows
SELECT dormitory.city, grouping(dormitory.city) AS is_total, sum(charge.amount) AS gross, sum(charge.amount) FILTER (WHERE charge.charge_kind_type_id = $1) AS peanut_rev
FROM desk.charge
JOIN desk.booking USING (booking_id)
JOIN core.dormitory USING (dormitory_id)
GROUP BY ROLLUP (dormitory.city)
ORDER BY is_total ASC, dormitory.city ASC NULLS LAST
-- [2] → 2 rows
WITH ranked_charges AS (
  SELECT dormitory.city, charge.description, charge.amount, CASE WHEN charge.amount >= $1 THEN $2 ELSE $3 END AS bucket, row_number() OVER (PARTITION BY dormitory.city ORDER BY charge.amount DESC, charge.charge_id ASC) AS rn, sum(charge.amount) OVER (PARTITION BY dormitory.city ORDER BY charge.amount DESC, charge.charge_id ASC ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS running
  FROM desk.charge
  JOIN desk.booking USING (booking_id)
  JOIN core.dormitory USING (dormitory_id)
)
SELECT city, description, amount, bucket, rn, running
FROM ranked_charges
WHERE rn = $4
ORDER BY city ASC
-- [3] → 2 rows
SELECT description, amount
FROM desk.charge
WHERE amount > (
  SELECT avg(charge.amount)
  FROM desk.charge
)
ORDER BY amount DESC
-- [4] → 4 rows
SELECT charge.description, charge.amount, floor(charge.amount / $1) AS vouchers, percent_rank() OVER (ORDER BY charge.amount ASC) AS pct_rank, cume_dist() OVER (ORDER BY charge.amount ASC) AS cume, sum(charge.amount) OVER (ORDER BY lower(booking.stay) ASC RANGE BETWEEN $2 PRECEDING AND CURRENT ROW) AS rolling_2d
FROM desk.charge
JOIN desk.booking USING (booking_id)
ORDER BY charge.amount ASC, charge.charge_id ASC
