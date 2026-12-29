# Cookbook: Concurrent front-desk room allocation with xmin locking and relational set algebra.

import asyncio
from datetime import date

import pgdorm as pgd
from _seed import seed_lisbon_dorm
from schema import (
    ACT2_TABLES,
    DATABASE_URL,
    Booking,
    BookingStatus,
    FrontDeskNote,
    Room,
    RoomAssignment,
)

SCHEMA = "ex_cookbook_optimistic_concurrency_and_algebra"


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


async def setup(pool: pgd.Pool) -> int:
    await pool.create_all(*ACT2_TABLES)
    lisbon, rooms, guests = await seed_lisbon_dorm(pool)
    booking = await pool.one(
        pgd.insert(Booking)
        .values(
            Booking(
                dormitory_id=lisbon.dormitory_id,
                primary_guest_id=guests[0].guest_id,
                booking_status_type_id=BookingStatus.CONFIRMED,
                stay=pgd.types.Range(lower=date(2026, 10, 1), upper=date(2026, 10, 5)),
                reference_code="LIS-ALLOC-01",
            )
        )
        .returning(Booking)
    )
    await pool.execute(
        pgd.insert(RoomAssignment).values(
            RoomAssignment(
                room_id=rooms[0].room_id, stay=booking.stay, booking_id=booking.booking_id
            )
        )
    )
    note = await pool.one(
        pgd.insert(FrontDeskNote)
        .values(
            FrontDeskNote(
                dormitory_id=lisbon.dormitory_id,
                room_id=rooms[0].room_id,
                message="Initial shift handover: room 101 pending assignment",
            )
        )
        .returning(FrontDeskNote)
    )
    return note.front_desk_note_id


async def run(pool: pgd.Pool, note_id: int) -> None:
    await allocate_note_with_xmin_lock(pool, note_id)
    await screen_rooms_with_set_algebra(pool)
    await summarize_and_rank_fleet(pool)


async def main() -> None:
    pool = await pgd.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        note_id = await setup(pool)
        await run(pool, note_id)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
