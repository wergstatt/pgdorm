# Field Note 9 — Point-in-Time & Closest-K (`asof_join` & `knn_join`)

<!-- dorm:hero -->
**Queries, Joins & Hydration** · 🕛 Post-Launch · 19:15 · ⏱ 5 min read · 🥜🥜🥜🥜◌

`Select.asof_join()` · `Select.knn_join(k=...)` · `Composite B-tree JoinLintError` · `2-way UNION ALL lateral` · `EXPLAIN zero-Sort proof`

▶ Run it yourself: [`examples/asof_and_knn_joins.py`](../../examples/asof_and_knn_joins.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=basement -->
> *Post-Launch, 19:15. Revenue ops asks two time-series questions: "what nightly tariff was in effect when each booking was created?" and "which two tariff quotes landed closest to noon on either side?" Someone suggests `ORDER BY ABS(a - b) LIMIT 2` — and the staging query stalls on a sequential scan.*
>
> **👩‍💻 Maya (neutral):** `ORDER BY ABS(quote.effective_at - booking.created_at)` breaks plain B-tree indexes, and `ABS()` doesn't even accept PostgreSQL `interval`s!
>
> **🦀 Ferris (smug):** `Select.asof_join()` emits a 1-seek `LATERAL ... ORDER BY ... DESC LIMIT 1`, and `Select.knn_join(k=2)` emits a 2-way B-tree `UNION ALL` lateral — **two** $O(k \log N)$ B-tree seeks, zero extensions, and `JoinLintError` refuses to compile if you forget the composite `(dormitory_id, effective_at)` index.

## 1. Index-Enforced `asof_join()` and `knn_join(k=...)`

Both methods check `target`'s schema at compile time for a non-partial B-tree index, unique constraint, or primary key whose leading columns cover `(*eq_cols_in_any_order, order_col)`. A single-column FK index on `dormitory_id` alone is **not** enough — without `effective_at` right behind it, PostgreSQL would have to fetch and sort every historical quote per dormitory on every outer row.

<!-- dorm:code asof_and_knn_joins#query_asof_and_knn -->
```python title="examples/asof_and_knn_joins.py · query_asof_and_knn" hl_lines="30 33 46 57"
async def query_asof_and_knn(pool: pg.Pool) -> None:
    # 1. asof_join: latest tariff effective at or before Booking.created_at (1 B-tree seek).
    asof_q = (
        pg.select(Booking)
        .asof_join(
            TariffQuote,
            by=(Booking.dormitory_id, TariffQuote.dormitory_id),
            on_at=(Booking.created_at, TariffQuote.effective_at),
            tolerance=timedelta(days=1),
        )
        .columns(Booking.reference_code, TariffQuote.nightly_rate)
    )
    # 2. knn_join(k=2): 2 closest quotes in either direction (+1h=130.00 and -2h=110.00).
    knn_q = (
        pg.select(Booking)
        .knn_join(
            TariffQuote,
            by=(Booking.dormitory_id, TariffQuote.dormitory_id),
            on_at=(Booking.created_at, TariffQuote.effective_at),
            k=2,
            max_distance=timedelta(hours=6),
        )
        .columns(Booking.reference_code, TariffQuote.nightly_rate)
    )
    async with pool.pipeline() as pipe:
        h_asof = pipe.add(asof_q)
        h_knn = pipe.add(knn_q)
    asof_row = h_asof.one()
    print(f"asof_rate={asof_row[0]}:{asof_row[1]}")
    # => asof_rate=LIS-701:110.00
    knn_rows = h_knn.all()
    print(f"knn_rates={[str(r[1]) for r in knn_rows]}")
    # => knn_rates=['130.00', '110.00']

    # 3. Missing composite index (dormitory_id, effective_at) fails loudly at query build.
    try:
        pg.compile(
            pg.select(Booking).asof_join(
                UnindexedQuote,
                by=(Booking.dormitory_id, UnindexedQuote.dormitory_id),
                on_at=(Booking.created_at, UnindexedQuote.effective_at),
            )
        )
    except pg.JoinLintError as exc:
        print(f"missing_index_blocked={type(exc).__name__}")
        # => missing_index_blocked=JoinLintError

    # 4. Live EXPLAIN proofs: zero Sort on ASOF, 2-way Append + Limit on k-NN.
    asof_plan = await pool.explain(asof_q)
    knn_plan = await pool.explain(knn_q)
    asof_ok = (
        '"Node Type": "Limit"' in asof_plan.raw_json
        and '"Node Type": "Sort"' not in asof_plan.raw_json
    )
    knn_ok = '"Node Type": "Append"' in knn_plan.raw_json
    print(f"plans_indexed=asof:{asof_ok},knn:{knn_ok}")
    # => plans_indexed=asof:True,knn:True
```
<!-- /dorm:code -->

---

## 2. Clean 1-Seek ASOF & 2-Way B-Tree `UNION ALL` on the Wire

Here is the exact indented SQL `pgdorm` compiles for `asof_join()` (1 backward B-tree seek, zero `Sort` node):

<!-- dorm:sql asof_and_knn_joins match="ORDER BY tariff_quote.effective_at DESC" -->
```sql
-- captured live from PostgreSQL · examples/__wire__/asof_and_knn_joins.sql
SELECT booking.reference_code, tariff_quote.nightly_rate
FROM desk.booking
LEFT JOIN LATERAL (
  SELECT tariff_quote.tariff_quote_id, tariff_quote.dormitory_id, tariff_quote.effective_at, tariff_quote.nightly_rate
  FROM desk.tariff_quote AS tariff_quote
  WHERE tariff_quote.dormitory_id = booking.dormitory_id AND tariff_quote.effective_at <= booking.created_at AND tariff_quote.effective_at >= booking.created_at - $1
  ORDER BY tariff_quote.effective_at DESC
  LIMIT $2
) AS tariff_quote ON TRUE;
```
<!-- /dorm:sql -->

And here is `knn_join(k=2)` — two index-bounded `UNION ALL` arms (`<=` and `>`), each computing a non-negative `_pgdorm_dist` (`left - right` vs. `right - left`) so it works on `timestamptz`, `date`, `int`, `numeric`, and `float` with zero extensions:

<!-- dorm:sql asof_and_knn_joins match="UNION ALL" -->
```sql
-- captured live from PostgreSQL · examples/__wire__/asof_and_knn_joins.sql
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
) AS tariff_quote ON TRUE;
```
<!-- /dorm:sql -->

---

## 3. Performance & Index Checklist

| Join Primitive | Wire Shape | Required B-Tree Prefix | Planner Cost per Outer Row |
| :--- | :--- | :--- | :--- |
| `.asof_join(T, by=..., on_at=...)` | `LEFT JOIN LATERAL (SELECT ... ORDER BY at DESC LIMIT 1)` | `(*eq_cols, at)` | 1 B-tree seek ($O(\log N)$), zero sort |
| `.knn_join(T, by=..., on_at=..., k=K)` | `LEFT JOIN LATERAL ((<= LIMIT K) UNION ALL (> LIMIT K) ORDER BY _pgdorm_dist LIMIT K)` | `(*eq_cols, at)` | 2 B-tree seeks ($O(K \log N)$), tiny $2K$-row merge |
| Missing composite index | Raises `JoinLintError` at compile time | Add `pg.Index(cls.key, cls.at)` or `.allow_seq_scan(reason=...)` | Prevents accidental $O(N \times M)$ scans |

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Semi-Joins & Anti-Joins](field_notes_semi_and_anti_joins.md) | [Migrations Quickstart →](../guide/migrations-quickstart.md) |
<!-- /dorm:nav -->
