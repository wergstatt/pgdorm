-- pgdorm wire transcript · example `hierarchy_regions_cte`
-- Captured live from PostgreSQL by tests/test_examples.py.
-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples
-- round trips: 1

-- flush 1 · 1 RTT
-- [1] → 6 rows
SELECT region.code, parent.code
FROM core.region
LEFT JOIN core.region AS parent ON region.parent_region_id = parent.region_id
ORDER BY region.region_id ASC
-- [2] → 6 rows
WITH RECURSIVE region_tree (region_id, code, name, parent_region_id) AS (
  SELECT region_id, code, name, parent_region_id
  FROM core.region
  WHERE parent_region_id IS NULL
  UNION ALL
  SELECT region.region_id, region.code, region.name, region.parent_region_id
  FROM core.region
  JOIN region_tree ON region.parent_region_id = region_tree.region_id
)
SEARCH DEPTH FIRST BY region_id SET order_col
CYCLE region_id SET is_cycle USING path
SELECT code, is_cycle, cardinality(path) AS depth
FROM region_tree
ORDER BY order_col ASC
-- [3] → 4 rows
(
  SELECT code
  FROM core.region
)
EXCEPT
(
  SELECT region.code
  FROM core.dormitory
  JOIN core.region USING (region_id)
)
ORDER BY code ASC
-- [4] → 2 rows
(
  SELECT name
  FROM core.region
  WHERE region_id = $1
)
UNION ALL
(
  SELECT name
  FROM core.region
  WHERE region_id = $2
)
ORDER BY name ASC
