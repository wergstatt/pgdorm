-- pgdorm wire transcript · example `cookbook_occupancy_gaps_and_windows`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 2

-- flush 1 · 1 RTT
-- [1] → 4 rows
SELECT booking.reference_code, coalesce(lower(room_assignment.stay) - lag(upper(room_assignment.stay)) OVER (PARTITION BY room_assignment.room_id ORDER BY lower(room_assignment.stay) ASC), $1) AS gap_days, lead(lower(room_assignment.stay)) OVER (PARTITION BY room_assignment.room_id ORDER BY lower(room_assignment.stay) ASC) AS next_in, dense_rank() OVER (ORDER BY charge.amount DESC) AS rev_rank, sum(charge.amount) OVER (PARTITION BY room_assignment.room_id ORDER BY lower(room_assignment.stay) ASC RANGE BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS cum_rev, coalesce(charge.amount / nullif(cast(upper(room_assignment.stay) - lower(room_assignment.stay) AS NUMERIC), $2), $3) AS per_night
FROM desk.room_assignment
JOIN desk.booking USING (booking_id)
JOIN desk.charge USING (booking_id)
ORDER BY lower(room_assignment.stay) ASC

-- flush 2 · 1 RTT
-- [1] → 1 row
SELECT percentile_disc($1) WITHIN GROUP (ORDER BY amount ASC) AS p50, percentile_disc($2) WITHIN GROUP (ORDER BY amount ASC) AS p90
FROM desk.charge
