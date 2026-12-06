-- pgdorm wire transcript · example `asof_and_knn_joins`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 1

-- flush 1 · 1 RTT
-- [1] → 1 row
SELECT booking.reference_code, tariff_quote.nightly_rate
FROM desk.booking
LEFT JOIN LATERAL (
  SELECT tariff_quote.tariff_quote_id, tariff_quote.dormitory_id, tariff_quote.effective_at, tariff_quote.nightly_rate
  FROM desk.tariff_quote AS tariff_quote
  WHERE tariff_quote.dormitory_id = booking.dormitory_id AND tariff_quote.effective_at <= booking.created_at AND tariff_quote.effective_at >= booking.created_at - $1
  ORDER BY tariff_quote.effective_at DESC
  LIMIT $2
) AS tariff_quote ON TRUE
-- [2] → 2 rows
SELECT booking.reference_code, tariff_quote.nightly_rate
FROM desk.booking
LEFT JOIN LATERAL (
  (
    SELECT tariff_quote.tariff_quote_id, tariff_quote.dormitory_id, tariff_quote.effective_at, tariff_quote.nightly_rate, booking.created_at - tariff_quote.effective_at AS _pgdorm_dist
    FROM desk.tariff_quote AS tariff_quote
    WHERE tariff_quote.dormitory_id = booking.dormitory_id AND tariff_quote.effective_at <= booking.created_at AND tariff_quote.effective_at >= booking.created_at - $1
    ORDER BY tariff_quote.effective_at DESC
    LIMIT $2
  )
  UNION ALL
  (
    SELECT tariff_quote.tariff_quote_id, tariff_quote.dormitory_id, tariff_quote.effective_at, tariff_quote.nightly_rate, tariff_quote.effective_at - booking.created_at AS _pgdorm_dist
    FROM desk.tariff_quote AS tariff_quote
    WHERE tariff_quote.dormitory_id = booking.dormitory_id AND tariff_quote.effective_at > booking.created_at AND tariff_quote.effective_at <= booking.created_at + $3
    ORDER BY tariff_quote.effective_at ASC
    LIMIT $4
  )
  ORDER BY _pgdorm_dist ASC, effective_at ASC
  LIMIT $5
) AS tariff_quote ON TRUE
