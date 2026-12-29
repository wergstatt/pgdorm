# Occupancy Gaps, Islands & Revenue Percentiles

**Problem:** Front-desk operations need to inspect a room's stay timeline — spotting vacancy gaps between consecutive bookings, peeking at the next scheduled check-in, ranking stays by revenue without rank gaps, tracking cumulative revenue across the schedule, and computing discrete P50 / P90 charge percentiles — all without pulling raw rows into Python loops.

---

## Architecture at a glance

- **`pgd.fn.lag` & `pgd.fn.lead`** compare each `RoomAssignment` against the previous checkout and next check-in within the same room partition.
- **`pgd.fn.dense_rank`** assigns contiguous revenue ranks (`1, 2, 3`) even when two stays tie on `Charge.amount`.
- **`pgd.fn.range_between`** computes a `RANGE BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW` cumulative revenue running total.
- **`pgd.fn.coalesce` & `pgd.fn.nullif`** prevent `NULL` gap arithmetic on the first stay and guard per-night division against zero-length ranges.
- **`pgd.fn.percentile_disc`** computes exact discrete revenue percentiles (`P50` and `P90`) inside PostgreSQL in 1 RTT.

---

## 1. Seed a room's stay schedule

<!-- dorm:code cookbook_occupancy_gaps_and_windows#seed_occupancy_schedule -->
```python title="examples/cookbook_occupancy_gaps_and_windows.py · seed_occupancy_schedule"
async def seed_occupancy_schedule(
    pool: pgd.Pool, lisbon: Dormitory, rooms: list[Room], guests: list[Guest]
) -> None:
    # Seed four staggered stays on room 101 with intentional vacant gaps between islands.
    stays = [
        ("GAP-001", date(2026, 9, 1), date(2026, 9, 4), Decimal("360.00")),
        ("GAP-002", date(2026, 9, 4), date(2026, 9, 6), Decimal("240.00")),
        ("GAP-003", date(2026, 9, 9), date(2026, 9, 12), Decimal("450.00")),
        ("GAP-004", date(2026, 9, 14), date(2026, 9, 16), Decimal("240.00")),
    ]
    bookings = await pool.all(
        pgd.insert_many(
            Booking,
            [
                Booking(
                    dormitory_id=lisbon.dormitory_id,
                    primary_guest_id=guests[i % len(guests)].guest_id,
                    stay=pgd.types.Range(lower=start, upper=end),
                    reference_code=ref,
                )
                for i, (ref, start, end, _) in enumerate(stays)
            ],
        ).returning(Booking)
    )
    await pool.execute(
        pgd.insert_many(
            RoomAssignment,
            [
                RoomAssignment(room_id=rooms[0].room_id, stay=b.stay, booking_id=b.booking_id)
                for b in bookings
            ],
        )
    )
    await pool.execute(
        pgd.insert_many(
            Charge,
            [
                Charge(
                    booking_id=b.booking_id,
                    charge_kind_type_id=ChargeKind.NIGHTLY_RATE,
                    description=f"Stay {b.reference_code}",
                    quantity=1,
                    unit_price=amt,
                )
                for b, (_, _, _, amt) in zip(bookings, stays, strict=True)
            ],
        )
    )
```
<!-- /dorm:code -->

---

## 2. Run the 1-RTT window & percentile analytics

<!-- dorm:code cookbook_occupancy_gaps_and_windows#run_occupancy_analytics -->
```python title="examples/cookbook_occupancy_gaps_and_windows.py · run_occupancy_analytics" hl_lines="65 70 71 72 73 84"
async def run_occupancy_analytics(pool: pgd.Pool) -> None:
    # 1. Single 1-RTT query: lag/lead gap detection, dense_rank, RANGE BETWEEN & coalesce/nullif.
    stay_start = pgd.func("lower", RoomAssignment.stay, returns=date)
    stay_end = pgd.func("upper", RoomAssignment.stay, returns=date)
    prev_end = pgd.fn.lag(stay_end).over(
        partition_by=RoomAssignment.room_id, order_by=stay_start.asc()
    )
    next_start = pgd.fn.lead(stay_start).over(
        partition_by=RoomAssignment.room_id, order_by=stay_start.asc()
    )
    gap_days = pgd.fn.coalesce(stay_start - prev_end, pgd.lit(0)).alias("gap_days")
    rev_rank = pgd.fn.dense_rank().over(order_by=Charge.amount.desc()).alias("rev_rank")
    cum_rev = (
        pgd.fn.sum(Charge.amount)
        .over(
            partition_by=RoomAssignment.room_id,
            order_by=stay_start.asc(),
            frame=pgd.fn.range_between(
                pgd.enums.FrameBoundKind.UNBOUNDED_PRECEDING,
                pgd.enums.FrameBoundKind.CURRENT_ROW,
            ),
        )
        .alias("cum_rev")
    )
    safe_ratio = pgd.fn.round(
        pgd.fn.coalesce(
            Charge.amount / pgd.fn.nullif((stay_end - stay_start).cast(Decimal), Decimal(0)),
            Decimal("0.00"),
        ),
        2,
    ).alias("per_night")
    full_frame = pgd.fn.rows_between(
        pgd.enums.FrameBoundKind.UNBOUNDED_PRECEDING,
        pgd.enums.FrameBoundKind.UNBOUNDED_FOLLOWING,
    )
    tier_bucket = pgd.fn.ntile(2).over(order_by=Charge.amount.asc()).alias("tier")
    second_ref = (
        pgd.fn.nth_value(Booking.reference_code, 2)
        .over(order_by=stay_start.asc(), frame=full_frame)
        .alias("second_ref")
    )

    win_q = (
        pgd.select(RoomAssignment)
        .join(Booking, require_using=True)
        .join(Charge, require_using=True)
        .columns(
            pgd.fn.upper(Booking.reference_code).alias("reference_code"),
            gap_days,
            next_start.alias("next_in"),
            rev_rank,
            cum_rev,
            safe_ratio,
            pgd.fn.lower(Booking.reference_code).alias("ref_lo"),
            tier_bucket,
            second_ref,
        )
        .order_by(stay_start.asc())
    )
    async with pool.trace() as tr:
        rows = await pool.all(win_q)
    assert tr.rtts == 1
    assert rows[0][6] == "gap-001" and rows[0][7] in (1, 2) and rows[0][8] == "GAP-002"
    print(f"occupancy timeline ({tr.rtts} RTT):")
    # => occupancy timeline (1 RTT):
    for ref, gap, next_in, rnk, cum, per_night, _, _, _ in rows:
        print(
            f"  {ref}: gap={gap}d next={next_in} rank={rnk} cum=EUR {cum} nightly={per_night:.0f}"
        )
        # =>   GAP-001: gap=0d next=2026-09-04 rank=2 cum=EUR 360.00 nightly=120
        # =>   GAP-002: gap=0d next=2026-09-09 rank=3 cum=EUR 600.00 nightly=120
        # =>   GAP-003: gap=3d next=2026-09-14 rank=1 cum=EUR 1050.00 nightly=150
        # =>   GAP-004: gap=2d next=None rank=3 cum=EUR 1290.00 nightly=120

    # 2. Discrete revenue percentiles (P50 & P90) in 1 RTT via percentile_disc.
    pct_q = pgd.select(Charge).columns(
        pgd.fn.percentile_disc(0.5, order_by=Charge.amount.asc()).alias("p50"),
        pgd.fn.percentile_disc(0.9, order_by=Charge.amount.asc()).alias("p90"),
    )
    async with pool.trace() as tr_pct:
        p50, p90 = await pool.one(pct_q)
    assert tr_pct.rtts == 1
    print(f"charge percentiles ({tr_pct.rtts} RTT): p50=EUR {p50} p90=EUR {p90}")
    # => charge percentiles (1 RTT): p50=EUR 240.00 p90=EUR 450.00
```
<!-- /dorm:code -->

---

## Live wire transcript

<!-- dorm:wire cookbook_occupancy_gaps_and_windows -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 2 statements in 2 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 ──
SELECT upper(booking.reference_code) AS reference_code, coalesce(lower(room_assignment.stay) - lag(upper(room_assignment.stay)) OVER (PARTITION BY room_assignment.room_id ORDER BY lower(room_assignment.stay) ASC), $1) AS gap_days, lead(lower(room_assignment.stay)) OVER (PARTITION BY room_assignment.room_id ORDER BY lower(room_assignment.stay) ASC) AS next_in, dense_rank() OVER (ORDER BY charge.amount DESC) AS rev_rank, sum(charge.amount) OVER (PARTITION BY room_assignment.room_id ORDER BY lower(room_assignment.stay) ASC RANGE BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS cum_rev, round(coalesce(charge.amount / nullif(cast(upper(room_assignment.stay) - lower(room_assignment.stay) AS NUMERIC), $2), $3), $4) AS per_night, lower(booking.reference_code) AS ref_lo, ntile($5) OVER (ORDER BY charge.amount ASC) AS tier, nth_value(booking.reference_code, $6) OVER (ORDER BY lower(room_assignment.stay) ASC ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING) AS second_ref
FROM desk.room_assignment
JOIN desk.booking USING (booking_id)
JOIN desk.charge USING (booking_id)
ORDER BY lower(room_assignment.stay) ASC;
-- → 4 rows

-- ── round trip 2 ──
SELECT percentile_disc($1) WITHIN GROUP (ORDER BY amount ASC) AS p50, percentile_disc($2) WITHIN GROUP (ORDER BY amount ASC) AS p90
FROM desk.charge;
-- → 1 row
```

</details>
<!-- /dorm:wire -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Rolling Blue/Green Deploy](rolling_blue_green_deploy.md) | [Bulk Reconciliation & Staging →](bulk_reconciliation_staging.md) |
<!-- /dorm:nav -->
