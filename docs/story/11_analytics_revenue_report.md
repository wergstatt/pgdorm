# Chapter 11 — The Morning Revenue Digest

<!-- dorm:hero -->
**Act III · Chapter 11** · 🕛 Month 2 · 06:00 · ⏱ 11 min read · 🥜🥜🥜◌◌

`FILTER (WHERE …)` · `ROLLUP` · `grouping()` · `window frames` · `window CTEs`

▶ Run it yourself: [`examples/analytics_revenue_report.py`](../../examples/analytics_revenue_report.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=office -->
> *Month 2, 06:00. Coffee is brewing. Porto's first bookings are in, and Management wants a multi-city revenue digest on their desk.*
>
> **📝 Management:** "City subtotals, peanut-bar revenue, grand total, AND the single largest charge in every city. By 06:15."
>
> **🦒 Gerald (smug):** Fetch every `Charge` row into Python, loop over them with a `defaultdict`, sort each city list in memory, slice `[:1]`, and sum everything again for the grand total!
>
> **👩‍💻 Maya (smug):** Or ask PostgreSQL. It has `ROLLUP`, `FILTER`, window functions, and CTEs — and ships back five finished summary rows instead of five million charges.

## The mission

Pulling raw financial ledgers across the wire just to group, sum, and rank them in Python wastes bandwidth, RAM, and CPU. Maya builds Management's entire morning digest inside PostgreSQL using typed ORM analytics primitives:

1. **Multi-city subtotals + grand total + conditional sum** in one query via `pgd.fn.rollup()`, `pgd.fn.grouping()`, and `.filter(...)` (`FILTER (WHERE ...)`),
2. **Top-1 charge per city + running total + ticket bucket** via `pgd.fn.row_number().over(...)`, `pgd.fn.rows_between(...)`, `pgd.case(...)`, and a `pgd.cte(...)` filter (`rn == 1`).

> [!WARNING]
> **🦒 Gerald's plan**
>
> `charges = await pool.all(pgd.select(Charge))` followed by 60 lines of nested Python `for`-loops, `itertools.groupby`, and `Decimal` accumulators. Works fine with 4 charges in dev; OOM-kills the web worker six months later when the ledger hits 4 million rows.

## 1. Seed two cities (Lisbon and Porto)

First, our example adds Porto alongside Lisbon with a mix of room nights, peanut bar tabs, and a Douro river mud bath:

<!-- dorm:code analytics_revenue_report#seed_multi_city_folios -->
```python title="examples/analytics_revenue_report.py · seed_multi_city_folios"
async def seed_multi_city_folios(pool: pgd.Pool, lisbon: Dormitory, guests: list[Guest]) -> None:
    # Seed a second dormitory in Porto plus paired bookings and itemized charges across both cities.
    porto = await pool.one(
        pgd.insert(Dormitory)
        .values(
            Dormitory(
                code="OPO",
                name="The Elephant Dormitory — Porto",
                city="Porto",
                country="PT",
                timezone="Europe/Lisbon",
                opened_on=date(2025, 3, 1),
            )
        )
        .returning(Dormitory)
    )
    b_lis, b_opo = await pool.all(
        pgd.insert_many(
            Booking,
            [
                Booking(
                    dormitory_id=lisbon.dormitory_id,
                    primary_guest_id=guests[0].guest_id,
                    stay=pgd.types.Range(lower=date(2026, 7, 1), upper=date(2026, 7, 4)),
                    reference_code="REV-LIS-1",
                ),
                Booking(
                    dormitory_id=porto.dormitory_id,
                    primary_guest_id=guests[2].guest_id,
                    stay=pgd.types.Range(lower=date(2026, 7, 2), upper=date(2026, 7, 5)),
                    reference_code="REV-OPO-1",
                ),
            ],
        ).returning(Booking)
    )
    await pool.execute(
        pgd.insert_many(
            Charge,
            [
                Charge(
                    booking_id=b_lis.booking_id,
                    charge_kind_type_id=ChargeKind.NIGHTLY_RATE,
                    description="Savanna suite",
                    quantity=3,
                    unit_price=Decimal("120.00"),
                ),
                Charge(
                    booking_id=b_lis.booking_id,
                    charge_kind_type_id=ChargeKind.PEANUT_BAR,
                    description="Roasted peanuts",
                    quantity=4,
                    unit_price=Decimal("10.00"),
                ),
                Charge(
                    booking_id=b_opo.booking_id,
                    charge_kind_type_id=ChargeKind.NIGHTLY_RATE,
                    description="Mammoth loft",
                    quantity=2,
                    unit_price=Decimal("220.00"),
                ),
                Charge(
                    booking_id=b_opo.booking_id,
                    charge_kind_type_id=ChargeKind.MUD_SPA,
                    description="Douro river mud bath",
                    quantity=1,
                    unit_price=Decimal("90.00"),
                ),
            ],
        )
    )
```
<!-- /dorm:code -->

## 2. `ROLLUP`, `FILTER`, window frames, and CTE ranking

Now both reports run directly on PostgreSQL as typed queries:

<!-- dorm:code analytics_revenue_report#run_revenue_reports -->
```python title="examples/analytics_revenue_report.py · run_revenue_reports" hl_lines="109 113 114 115 118 121 122 125 128 129 132 138 139 140 141"
async def run_revenue_reports(pool: pgd.Pool) -> None:
    # 1. ROLLUP + GROUPING + FILTER (WHERE ...) computes city subtotals and grand total in 1 query.
    is_total = pgd.fn.grouping(Dormitory.city).alias("is_total")
    peanut_rev = (
        pgd.fn.sum(Charge.amount)
        .filter(Charge.charge_kind_type_id == ChargeKind.PEANUT_BAR)
        .alias("peanut_rev")
    )
    rollup_q = (
        pgd.select(Charge)
        .join(Booking, require_using=True)
        .join(Dormitory, require_using=True)
        .columns(
            Dormitory.city,
            is_total,
            pgd.fn.sum(Charge.amount).alias("gross"),
            peanut_rev,
        )
        .group_by(pgd.fn.rollup(Dormitory.city))
        .order_by(is_total.asc(), Dormitory.city.asc(nulls_last=True))
    )
    # 2. Window functions + running frame + CASE + typed CTE filter (`rn = 1`) for top charge/city.
    rn = (
        pgd.fn.row_number()
        .over(
            partition_by=Dormitory.city,
            order_by=[Charge.amount.desc(), Charge.charge_id.asc()],
        )
        .alias("rn")
    )
    running_city = (
        pgd.fn.sum(Charge.amount)
        .over(
            partition_by=Dormitory.city,
            order_by=[Charge.amount.desc(), Charge.charge_id.asc()],
            frame=pgd.fn.rows_between(
                pgd.enums.FrameBoundKind.UNBOUNDED_PRECEDING, pgd.enums.FrameBoundKind.CURRENT_ROW
            ),
        )
        .alias("running")
    )
    bucket = pgd.case(
        (Charge.amount >= Decimal("200.00"), "mammoth_ticket"),
        else_="regular_ticket",
    ).alias("bucket")

    ranked_charges = pgd.cte(
        "ranked_charges",
        pgd.select(Charge)
        .join(Booking, require_using=True)
        .join(Dormitory, require_using=True)
        .columns(Dormitory.city, Charge.description, Charge.amount, bucket, rn, running_city),
    )
    top_q = pgd.with_(
        ranked_charges,
        query=pgd.select(ranked_charges)
        .columns(
            ranked_charges[Dormitory.city],
            ranked_charges[Charge.description],
            ranked_charges[Charge.amount],
            ranked_charges[bucket],
            ranked_charges[rn],
            ranked_charges[running_city],
        )
        .where(ranked_charges[rn] == 1)
        .order_by(ranked_charges[Dormitory.city].asc()),
    )
    # 3. Scalar subquery finds charges strictly above portfolio average in the same 1-RTT pipeline.
    avg_charge = pgd.subquery(pgd.select(Charge).columns(pgd.fn.avg(Charge.amount)))
    above_avg_q = (
        pgd.select(Charge)
        .columns(Charge.description, Charge.amount)
        .where(Charge.amount > avg_charge)
        .order_by(Charge.amount.desc())
    )
    # 4. Distribution ranks (percent_rank/cume_dist), RANGE BETWEEN INTERVAL, and // floor division.
    stay_start = pgd.func("lower", Booking.stay, returns=date)
    rolling_2d = (
        pgd.fn.sum(Charge.amount)
        .over(
            order_by=stay_start.asc(),
            frame=pgd.fn.range_between(
                (timedelta(days=1), pgd.enums.FrameOffsetDir.PRECEDING),
                pgd.enums.FrameBoundKind.CURRENT_ROW,
            ),
        )
        .alias("rolling_2d")
    )
    dist_q = (
        pgd.select(Charge)
        .join(Booking, require_using=True)
        .columns(
            Charge.description,
            Charge.amount,
            (Charge.amount // Decimal(100)).alias("vouchers"),
            pgd.fn.percent_rank().over(order_by=Charge.amount.asc()).alias("pct_rank"),
            pgd.fn.cume_dist().over(order_by=Charge.amount.asc()).alias("cume"),
            rolling_2d,
        )
        .order_by(Charge.amount.asc(), Charge.charge_id.asc())
    )
    async with pool.pipeline() as pipe:
        h_rollup = pipe.add(rollup_q)
        h_top = pipe.add(top_q)
        h_above_avg = pipe.add(above_avg_q)
        h_dist = pipe.add(dist_q)

    print("ROLLUP revenue by city:")
    # => ROLLUP revenue by city:
    for city, is_tot, gross, peanuts in h_rollup.all():
        label = "ALL CITIES" if is_tot else city
        print(f"  {label}: gross=EUR {gross}, peanuts=EUR {peanuts or Decimal('0.00')}")
        # =>   Lisbon: gross=EUR 400.00, peanuts=EUR 40.00
        # =>   Porto: gross=EUR 530.00, peanuts=EUR 0.00
        # =>   ALL CITIES: gross=EUR 930.00, peanuts=EUR 40.00

    print("Top charge per city (CTE rn = 1):")
    # => Top charge per city (CTE rn = 1):
    for top_city, desc, amount, tier, _, run_tot in h_top.all():
        print(f"  {top_city}: {desc} = EUR {amount} [{tier}] (running={run_tot})")
        # =>   Lisbon: Savanna suite = EUR 360.00 [mammoth_ticket] (running=360.00)
        # =>   Porto: Mammoth loft = EUR 440.00 [mammoth_ticket] (running=440.00)

    print("Charges above portfolio average:")
    # => Charges above portfolio average:
    for desc, amount in h_above_avg.all():
        print(f"  {desc}: EUR {amount}")
        # =>   Mammoth loft: EUR 440.00
        # =>   Savanna suite: EUR 360.00

    print("Charge distribution, floor-division vouchers, and 2-day rolling revenue:")
    # => Charge distribution, floor-division vouchers, and 2-day rolling revenue:
    for desc, amount, vouchers, pct_rank, cume, roll2d in h_dist.all():
        print(
            f"  {desc}: EUR {amount} v={int(vouchers)} "
            f"pr={pct_rank:.2f} cd={cume:.2f} roll2d={roll2d}"
        )
        # =>   Roasted peanuts: EUR 40.00 v=0 pr=0.00 cd=0.25 roll2d=400.00
        # =>   Douro river mud bath: EUR 90.00 v=0 pr=0.33 cd=0.50 roll2d=930.00
        # =>   Savanna suite: EUR 360.00 v=3 pr=0.67 cd=0.75 roll2d=400.00
        # =>   Mammoth loft: EUR 440.00 v=4 pr=1.00 cd=1.00 roll2d=930.00
```
<!-- /dorm:code -->

**What just happened**

- `pgd.fn.sum(Charge.amount).filter(Charge.charge_kind_type_id == ChargeKind.PEANUT_BAR)` compiles to PostgreSQL's crisp SQL-standard `sum(charge.amount) FILTER (WHERE charge.charge_kind_type_id = $1)` — no ugly `sum(CASE WHEN ...)` boilerplate.
- `.group_by(pgd.fn.rollup(Dormitory.city))` computes per-city rows **plus** the `ALL CITIES` grand total in a single scan. `pgd.fn.grouping(Dormitory.city)` returns `1` on the rollup subtotal row and `0` on real cities, so you never confuse a grand total with a `NULL` city!
- In the second query, `pgd.fn.row_number().over(partition_by=Dormitory.city, ...)` ranks charges within each city, while `pgd.fn.sum(Charge.amount).over(..., frame=pgd.fn.rows_between(pgd.enums.FrameBoundKind.UNBOUNDED_PRECEDING, pgd.enums.FrameBoundKind.CURRENT_ROW))` maintains a running city total.
- Wrapping the window query in `pgd.cte("ranked_charges", ...)` + `.where(ranked_charges[rn] == 1)` keeps only the top charge per city using standard PostgreSQL CTE syntax with full static typing.
- In the third query, `pgd.subquery(pgd.select(Charge).columns(pgd.fn.avg(Charge.amount)))` embeds a typed scalar subquery in the `WHERE` predicate — all four queries run together in 1 RTT.

Look at the actual `ROLLUP` SQL PostgreSQL received:

<!-- dorm:sql analytics_revenue_report match="ROLLUP" -->
```sql
-- captured live from PostgreSQL · examples/__wire__/analytics_revenue_report.sql
SELECT dormitory.city, grouping(dormitory.city) AS is_total, sum(charge.amount) AS gross, sum(charge.amount) FILTER (WHERE charge.charge_kind_type_id = $1) AS peanut_rev
FROM desk.charge
JOIN desk.booking USING (booking_id)
JOIN core.dormitory USING (dormitory_id)
GROUP BY ROLLUP (dormitory.city)
ORDER BY is_total ASC, dormitory.city ASC NULLS LAST;
```
<!-- /dorm:sql -->

> [!TIP]
> **🦛 Otis's basement: Filtering window functions cleanly on PostgreSQL**
>
> SQL evaluates `WHERE` *before* window functions (`row_number()`, `rank()`, `lag()`), so you can't write `WHERE row_number() OVER (...) = 1` directly in PostgreSQL. Wrapping the window query in `pgd.cte(...)` and filtering the outer `SELECT` with `.where(ranked_charges[rn] == 1)` matches PostgreSQL's native execution model cleanly with typed column references.

## What PostgreSQL actually received

<!-- dorm:wire analytics_revenue_report -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 4 statements in 1 round trip (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 4 statements pipelined ──
SELECT dormitory.city, grouping(dormitory.city) AS is_total, sum(charge.amount) AS gross, sum(charge.amount) FILTER (WHERE charge.charge_kind_type_id = $1) AS peanut_rev
FROM desk.charge
JOIN desk.booking USING (booking_id)
JOIN core.dormitory USING (dormitory_id)
GROUP BY ROLLUP (dormitory.city)
ORDER BY is_total ASC, dormitory.city ASC NULLS LAST;
-- → 3 rows
WITH ranked_charges AS (
  SELECT dormitory.city, charge.description, charge.amount, CASE WHEN charge.amount >= $1 THEN $2 ELSE $3 END AS bucket, row_number() OVER (PARTITION BY dormitory.city ORDER BY charge.amount DESC, charge.charge_id ASC) AS rn, sum(charge.amount) OVER (PARTITION BY dormitory.city ORDER BY charge.amount DESC, charge.charge_id ASC ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS running
  FROM desk.charge
  JOIN desk.booking USING (booking_id)
  JOIN core.dormitory USING (dormitory_id)
)
SELECT city, description, amount, bucket, rn, running
FROM ranked_charges
WHERE rn = $4
ORDER BY city ASC;
-- → 2 rows
SELECT description, amount
FROM desk.charge
WHERE amount > (
  SELECT avg(charge.amount)
  FROM desk.charge
)
ORDER BY amount DESC;
-- → 2 rows
SELECT charge.description, charge.amount, floor(charge.amount / $1) AS vouchers, percent_rank() OVER (ORDER BY charge.amount ASC) AS pct_rank, cume_dist() OVER (ORDER BY charge.amount ASC) AS cume, sum(charge.amount) OVER (ORDER BY lower(booking.stay) ASC RANGE BETWEEN $2 PRECEDING AND CURRENT ROW) AS rolling_2d
FROM desk.charge
JOIN desk.booking USING (booking_id)
ORDER BY charge.amount ASC, charge.charge_id ASC;
-- → 4 rows
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Computed conditional aggregates cleanly with `.filter(...)` (`FILTER (WHERE ...)`)
> - [x] Produced per-city subtotals and a grand total in one scan with `pgd.fn.rollup()` + `pgd.fn.grouping()`
> - [x] Ranked and accumulated per-partition running totals with `.over()` and `pgd.fn.rows_between()`
> - [x] Classified amounts with typed `pgd.case(...)`
> - [x] Filtered window results cleanly with a typed `pgd.cte(...)` (`rn == 1`)

> [!TIP]
> **🧪 Try it yourself**
>
> Change `.where(ranked_charges[rn] == 1)` in `run_revenue_reports` to `<= 2` and watch how the running total column (`running`) accumulates across both charges in each city.

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/analytics/test_rollup_and_grouping.py`](../../tests/integration/analytics/test_rollup_and_grouping.py) · [`tests/integration/analytics/test_windows_and_qualify.py`](../../tests/integration/analytics/test_windows_and_qualify.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

> [!NOTE]
> **Also in `pgdorm`:** Combine window CTEs with `pgd.fn.cube(...)`, `pgd.fn.grouping_sets(...)`, and ordered-set aggregates like `percentile_cont` (`WITHIN GROUP`) — see the [Queries & DML Reference](../reference/queries-and-dml.md).

> [!NOTE]
> **📝 Sticky note from Management**
>
> *"Madrid opens next quarter! Organize all dormitories into a European region tree (Europe → Iberia → Portugal → Lisbon Coast, etc.) and show me which regions don't have a hostel yet."*

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 10 · Harbour Wi-Fi](10_pipelining_prepared_stream.md) | [Chapter 12 · Mapping the Empire →](12_hierarchy_regions_cte.md) |
<!-- /dorm:nav -->
