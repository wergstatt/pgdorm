# Optimistic Concurrency & Relational Set Algebra

**Problem:** Two front-desk clerks edit the same room-allocation shift note at the same time while the booking desk screens candidate rooms using relational set algebra (`EXISTS` / `NOT EXISTS`, `IN` / `NOT IN`, `UNION` / `INTERSECT`), checks fleet-wide boolean and numeric aggregates, and ranks rooms by capacity in a single round trip.

---

## Architecture at a glance

- **`optimistic_lock=True` & `pgd.xmin(...)`** guard concurrent updates against lost writes using PostgreSQL's built-in `xmin` system column, raising `OptimisticLockError` on stale snapshots.
- **`pgd.exists`, `pgd.not_exists`, `pgd.in_subquery`, `pgd.not_in_subquery`, `pgd.union`, `pgd.intersect`** compose typed set-algebra queries in a single **1-RTT** pipeline.
- **`pgd.fn.bool_and`, `pgd.fn.bool_or`, `pgd.fn.min`, `pgd.fn.max`, `pgd.fn.avg`** summarize fleet readiness alongside **`pgd.fn.rank`, `pgd.fn.first_value`, and `pgd.fn.last_value`** window expressions.

---

## 1. Guard shift handover edits with `xmin` optimistic locking & HTTP `If-Match`

<!-- dorm:code cookbook_optimistic_concurrency_and_algebra#patch_note_if_match -->
```python title="examples/cookbook_optimistic_concurrency_and_algebra.py · patch_note_if_match"
async def patch_note_if_match(
    pool: pgd.Pool, note_id: int, message: str, *, if_match: str
) -> tuple[int, FrontDeskNote | None]:
    # HTTP PATCH handler: forward client If-Match as version=; 409 on conflict, 404 when absent.
    seen = int(if_match.strip('"'))
    try:
        saved = await pool.update(note_id, pgd.Patch(FrontDeskNote, message=message), version=seen)
    except pgd.errors.OptimisticLockError:
        return 409, None
    except pgd.errors.NoResultError:
        return 404, None
    return 200, saved
```
<!-- /dorm:code -->

<!-- dorm:code cookbook_optimistic_concurrency_and_algebra#allocate_note_with_xmin_lock -->
```python title="examples/cookbook_optimistic_concurrency_and_algebra.py · allocate_note_with_xmin_lock" hl_lines="19 25"
async def allocate_note_with_xmin_lock(pool: pgd.Pool, note_id: int) -> None:
    # Read the shift handover note's PostgreSQL system xmin token to emit an HTTP ETag.
    _, initial_xmin = await pool.one(
        pgd.select(FrontDeskNote)
        .columns(FrontDeskNote.front_desk_note_id, pgd.xmin(FrontDeskNote))
        .where(FrontDeskNote.front_desk_note_id == note_id)
    )
    etag = f'"{initial_xmin}"'

    # Clerk A saves via PATCH + If-Match; pgdorm checks WHERE pk = $1 AND xmin = $2 in 1 RTT.
    status_a, updated = await patch_note_if_match(
        pool,
        note_id,
        "Allocated 101 to Jumbo; 102 ready for check-in",
        if_match=etag,
    )
    assert status_a == 200 and updated is not None
    print(f"clerk A saved: {updated.message!r} (xmin advanced={updated.xmin != initial_xmin})")
    # => clerk A saved: 'Allocated 101 to Jumbo; 102 ready for check-in' (xmin advanced=True)

    # Clerk B submits the stale If-Match ETag and receives HTTP 409 (OptimisticLockError).
    status_b, _ = await patch_note_if_match(pool, note_id, "Stale overwrite", if_match=etag)
    assert status_b == 409
    print("clerk B blocked: OptimisticLockError (stale xmin)")
    # => clerk B blocked: OptimisticLockError (stale xmin)
```
<!-- /dorm:code -->

> [!NOTE]
> **`xmin` scope & `copy.replace(...)`:** PostgreSQL's `xmin` records the transaction ID that wrote the row, so multiple updates to the same row *inside a single open transaction* share the same `xmin`. Across separate transactions (such as HTTP form edits), `xmin` advances on every committed write, and `copy.replace(note, ...)` preserves the hydrated `xmin` token. If you need intra-transaction version detection within one multi-statement transaction, add an explicit integer version column updated by your statement or trigger.

---

## 2. Screen candidate rooms with relational set algebra in 1 RTT

<!-- dorm:code cookbook_optimistic_concurrency_and_algebra#screen_rooms_with_set_algebra -->
```python title="examples/cookbook_optimistic_concurrency_and_algebra.py · screen_rooms_with_set_algebra" hl_lines="46 50 55 57"
async def screen_rooms_with_set_algebra(pool: pgd.Pool) -> None:
    # Build correlated EXISTS / NOT EXISTS predicates and IN / NOT IN subqueries in one pipeline.
    assigned_corr = (
        pgd.select(RoomAssignment).columns(pgd.lit(1)).where(RoomAssignment.room_id == Room.room_id)
    )
    confirmed_room_ids = (
        pgd.select(RoomAssignment)
        .join(Booking, require_using=True)
        .columns(RoomAssignment.room_id)
        .where(Booking.booking_status_type_id == BookingStatus.CONFIRMED)
    )
    heavy_rooms = pgd.select(Room).columns(Room.number).where(Room.max_weight_kg >= 8000)
    ground_rooms = pgd.select(Room).columns(Room.number).where(Room.floor == 1)

    # Execute all six set-algebra queries in a single 1-RTT pipeline.
    async with pool.trace() as tr, pool.pipeline() as pipe:
        h_busy = pipe.add(
            pgd.select(Room)
            .columns(Room.number)
            .where(pgd.exists(assigned_corr))
            .order_by(Room.number.asc())
        )
        h_free = pipe.add(
            pgd.select(Room)
            .columns(Room.number)
            .where(pgd.not_exists(assigned_corr))
            .order_by(Room.number.asc())
        )
        h_confirmed = pipe.add(
            pgd.select(Room)
            .columns(Room.number)
            .where(pgd.in_subquery(Room.room_id, confirmed_room_ids))
            .order_by(Room.number.asc())
        )
        h_unconfirmed = pipe.add(
            pgd.select(Room)
            .columns(Room.number)
            .where(pgd.not_in_subquery(Room.room_id, confirmed_room_ids))
            .order_by(Room.number.asc())
        )
        h_union = pipe.add(pgd.union(heavy_rooms, ground_rooms).order_by(Room.number.asc()))
        h_intersect = pipe.add(pgd.intersect(heavy_rooms, ground_rooms).order_by(Room.number.asc()))

    assert tr.rtts == 1
    print(f"set algebra ({tr.rtts} RTT):")
    # => set algebra (1 RTT):
    free_nums = [r[0] for r in h_free.all()]
    unconf_nums = [r[0] for r in h_unconfirmed.all()]
    print(f"  exists={[r[0] for r in h_busy.all()]} not_exists={len(free_nums)} ({free_nums[:3]})")
    # =>   exists=['101'] not_exists=11 (['102', '103', '104'])
    print(
        f"  in_confirmed={[r[0] for r in h_confirmed.all()]} "
        f"not_in_confirmed={len(unconf_nums)} ({unconf_nums[:3]})"
    )
    # =>   in_confirmed=['101'] not_in_confirmed=11 (['102', '103', '104'])
    print(f"  union={[r[0] for r in h_union.all()]} intersect={[r[0] for r in h_intersect.all()]}")
    # =>   union=['101', '102', '103', '104', '204', '304'] intersect=['104']

    # Bag-preserving multiset combinators (INTERSECT ALL / EXCEPT ALL).
    inter_all = await pool.all(
        pgd.intersect_all(heavy_rooms, ground_rooms).order_by(Room.number.asc())
    )
    exc_all = await pool.all(pgd.except_all(heavy_rooms, ground_rooms).order_by(Room.number.asc()))
    assert [r[0] for r in inter_all] == ["104"]
    assert [r[0] for r in exc_all] == ["204", "304"]
```
<!-- /dorm:code -->

---

## 3. Summarize fleet readiness and rank capacity bounds in 1 RTT

<!-- dorm:code cookbook_optimistic_concurrency_and_algebra#summarize_and_rank_fleet -->
```python title="examples/cookbook_optimistic_concurrency_and_algebra.py · summarize_and_rank_fleet" hl_lines="40 43 44 45"
async def summarize_and_rank_fleet(pool: pgd.Pool) -> None:
    # Pipeline fleet boolean/numeric aggregates with ranked window bounds in 1 RTT.
    agg_q = pgd.select(Room).columns(
        pgd.fn.bool_and(Room.out_of_service.is_false()).alias("all_in_service"),
        pgd.fn.bool_or(Room.max_weight_kg >= 8000).alias("has_heavy_duty"),
        pgd.fn.min(Room.max_weight_kg).alias("min_kg"),
        pgd.fn.max(Room.max_weight_kg).alias("max_kg"),
        pgd.fn.avg(Room.max_weight_kg).alias("avg_kg"),
    )
    full_frame = pgd.fn.rows_between(
        pgd.enums.FrameBoundKind.UNBOUNDED_PRECEDING,
        pgd.enums.FrameBoundKind.UNBOUNDED_FOLLOWING,
    )
    rank_q = (
        pgd.select(Room)
        .columns(
            Room.number,
            Room.max_weight_kg,
            pgd.fn.rank().over(order_by=[Room.max_weight_kg.desc()]).alias("wt_rank"),
            pgd.fn.first_value(Room.number)
            .over(order_by=[Room.max_weight_kg.desc(), Room.number.asc()], frame=full_frame)
            .alias("heaviest_room"),
            pgd.fn.last_value(Room.number)
            .over(order_by=[Room.max_weight_kg.desc(), Room.number.asc()], frame=full_frame)
            .alias("lightest_room"),
        )
        .order_by(Room.max_weight_kg.desc(), Room.number.asc())
    )

    async with pool.trace() as tr, pool.pipeline() as pipe:
        h_agg = pipe.add(agg_q)
        h_rank = pipe.add(rank_q)

    all_ok, has_heavy, min_kg, max_kg, avg_kg = h_agg.one()
    assert tr.rtts == 1
    print(
        f"fleet summary ({tr.rtts} RTT): all_in_service={all_ok} has_heavy={has_heavy} "
        f"kg=[{min_kg}, {max_kg}] avg={avg_kg:.0f}"
    )
    # => fleet summary (1 RTT): all_in_service=True has_heavy=True kg=[2000, 9000] avg=5125
    for number, weight, rnk, heaviest, lightest in h_rank.all()[:3]:
        print(f"  rank={rnk} room={number} ({weight}kg) range={heaviest}..{lightest}")
        # =>   rank=1 room=104 (9000kg) range=104..301
        # =>   rank=1 room=204 (9000kg) range=104..301
        # =>   rank=1 room=304 (9000kg) range=104..301
```
<!-- /dorm:code -->

**Key takeaways**

- Because `FrontDeskNote` sets `optimistic_lock=True`, `pool.update(note_id, patch, version=seen)` and `pool.update(note, patch)` predicate on `xmin`, distinguishing concurrent conflicts (`OptimisticLockError`, HTTP `409`) from missing rows (`NoResultError`, HTTP `404`), and requiring explicit `version=None` to skip the check by key.
- Pipelining set-algebra queries and fleet aggregates collapses multi-query front-desk dashboards into 1 RTT per stage.

---

## Live wire transcript

<!-- dorm:wire cookbook_optimistic_concurrency_and_algebra -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 14 statements in 8 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 ──
SELECT front_desk_note_id, xmin
FROM ops.front_desk_note
WHERE front_desk_note_id = $1;
-- → 1 row

-- ── round trip 2 ──
UPDATE ops.front_desk_note
SET message = $1
WHERE front_desk_note_id = $2 AND xmin = $3
RETURNING front_desk_note_id, dormitory_id, room_id, message, xmin;
-- → 1 row

-- ── round trip 3 ──
UPDATE ops.front_desk_note
SET message = $1
WHERE front_desk_note_id = $2 AND xmin = $3
RETURNING front_desk_note_id, dormitory_id, room_id, message, xmin;

-- ── round trip 4 ──
SELECT EXISTS (
  SELECT 1
  FROM ops.front_desk_note
  WHERE front_desk_note.front_desk_note_id = $1
);
-- → 1 row

-- ── round trip 5 · 6 statements pipelined ──
SELECT number
FROM ops.room
WHERE EXISTS (
  SELECT 1
  FROM desk.room_assignment
  WHERE room_assignment.room_id = room.room_id
)
ORDER BY number ASC;
-- → 1 row
SELECT number
FROM ops.room
WHERE NOT EXISTS (
  SELECT 1
  FROM desk.room_assignment
  WHERE room_assignment.room_id = room.room_id
)
ORDER BY number ASC;
-- → 11 rows
SELECT number
FROM ops.room
WHERE room_id IN (
  SELECT room_assignment.room_id
  FROM desk.room_assignment
  JOIN desk.booking USING (booking_id)
  WHERE booking.booking_status_type_id = $1
)
ORDER BY number ASC;
-- → 1 row
SELECT number
FROM ops.room
WHERE room_id NOT IN (
  SELECT room_assignment.room_id
  FROM desk.room_assignment
  JOIN desk.booking USING (booking_id)
  WHERE booking.booking_status_type_id = $1
)
ORDER BY number ASC;
-- → 11 rows
SELECT number
FROM ops.room
WHERE max_weight_kg >= $1
UNION
SELECT number
FROM ops.room
WHERE floor = $2
ORDER BY number ASC;
-- → 6 rows
SELECT number
FROM ops.room
WHERE max_weight_kg >= $1
INTERSECT
SELECT number
FROM ops.room
WHERE floor = $2
ORDER BY number ASC;
-- → 1 row

-- ── round trip 6 ──
SELECT number
FROM ops.room
WHERE max_weight_kg >= $1
INTERSECT ALL
SELECT number
FROM ops.room
WHERE floor = $2
ORDER BY number ASC;
-- → 1 row

-- ── round trip 7 ──
SELECT number
FROM ops.room
WHERE max_weight_kg >= $1
EXCEPT ALL
SELECT number
FROM ops.room
WHERE floor = $2
ORDER BY number ASC;
-- → 2 rows

-- ── round trip 8 · 2 statements pipelined ──
SELECT bool_and(out_of_service IS FALSE) AS all_in_service, bool_or(max_weight_kg >= $1) AS has_heavy_duty, min(max_weight_kg) AS min_kg, max(max_weight_kg) AS max_kg, avg(max_weight_kg) AS avg_kg
FROM ops.room;
-- → 1 row
SELECT number, max_weight_kg, rank() OVER (ORDER BY max_weight_kg DESC) AS wt_rank, first_value(number) OVER (ORDER BY max_weight_kg DESC, number ASC ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING) AS heaviest_room, last_value(number) OVER (ORDER BY max_weight_kg DESC, number ASC ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING) AS lightest_room
FROM ops.room
ORDER BY max_weight_kg DESC, number ASC;
-- → 12 rows
```

</details>
<!-- /dorm:wire -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Bulk Reconciliation & Staging](bulk_reconciliation_staging.md) | [Operational Doctor & Types →](operational_doctor_and_types.md) |
<!-- /dorm:nav -->
