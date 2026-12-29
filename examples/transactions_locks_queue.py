# Savepoints, advisory locks, serializable retries, FOR UPDATE SKIP LOCKED, and LISTEN/NOTIFY.

import asyncio
import uuid
from dataclasses import dataclass
from datetime import timedelta

import pgdorm as pgd
from _seed import seed_lisbon_dorm
from schema import (
    ACT2_TABLES,
    DATABASE_URL,
    CleaningTask,
    Dormitory,
    FrontDeskNote,
    Guest,
    Room,
    Task,
)

SCHEMA = "ex_transactions_locks_queue"


@dataclass(frozen=True, kw_only=True, slots=True)
class TaskAlert:
    room: str
    urgent: bool


async def savepoints_and_advisory_lock(pool: pgd.Pool, guest: Guest) -> None:
    # Serialize loyalty adjustments per guest with a transaction-scoped advisory lock,
    # and recover from a nested error using a PostgreSQL SAVEPOINT.
    async with pool.transaction() as tx:
        await tx.advisory_xact_lock(f"guest:{guest.guest_id}:loyalty")
        await tx.execute(
            pgd.update(Guest)
            .set(peanut_points=Guest.peanut_points + 200)
            .where(Guest.guest_id == guest.guest_id)
        )
        try:
            async with tx.savepoint():
                await tx.execute(
                    pgd.update(Guest)
                    .set(peanut_points=Guest.peanut_points + 9_999)
                    .where(Guest.guest_id == guest.guest_id)
                )
                raise ValueError("bonus voucher expired")
        except ValueError:
            pass

    refreshed = await pool.one(pgd.select(Guest).where(Guest.guest_id == guest.guest_id))
    print(f"after savepoint rollback: {refreshed.first_name} has {refreshed.peanut_points} pts")
    # => after savepoint rollback: Jumbo has 200 pts

    # retry_transaction transparently retries serialization failures (40001) and deadlocks (40P01).
    async def award_bonus(tx: pgd.Transaction) -> int:
        updated = await tx.one(
            pgd.update(Guest)
            .set(peanut_points=Guest.peanut_points + 50)
            .where(Guest.guest_id == guest.guest_id)
            .returning(Guest.peanut_points)
        )
        return updated[0]

    total_pts = await pool.retry_transaction(
        award_bonus, options=pgd.TxOptions(isolation=pgd.enums.IsolationLevel.SERIALIZABLE)
    )
    print(f"after serializable retry_transaction: {total_pts} pts")
    # => after serializable retry_transaction: 250 pts


async def claim_next_task(tx: pgd.Transaction, keeper: str) -> Task | None:
    # FOR UPDATE SKIP LOCKED lets multiple housekeepers grab distinct tasks with zero blocking.
    nxt = await tx.one_or_none(
        pgd.select(Task)
        .where(Task.claimed_by.is_null() & Task.done.is_false())
        .order_by(Task.task_id.asc())
        .limit(1)
        .for_update(skip_locked=True)
    )
    if nxt is None:
        return None
    return await tx.one(
        pgd.update(Task).set(claimed_by=keeper).where(Task.task_id == nxt.task_id).returning(Task)
    )


async def housekeeping_queue_and_notify(pool: pgd.Pool, rooms: list[Room]) -> None:
    channel = pgd.Channel(f"dorm_tasks_{uuid.uuid4().hex[:8]}")

    async with pool.listen(channel) as listener:
        # Enqueue two cleaning tasks and notify listeners atomically on COMMIT.
        async with pool.transaction() as tx:
            t1 = await tx.one(
                pgd.insert(CleaningTask)
                .values(
                    CleaningTask(
                        room_id=rooms[0].room_id,
                        summary="Sweep peanut shells in 101",
                        peanut_refill_kg=3,
                    )
                )
                .returning(CleaningTask)
            )
            t2 = await tx.one(
                pgd.insert(CleaningTask)
                .values(
                    CleaningTask(
                        room_id=rooms[3].room_id,
                        summary="Refill mud tub in 104",
                        extra_towels=6,
                    )
                )
                .returning(CleaningTask)
            )
            await tx.notify(channel, f"queued:{t1.task_id},{t2.task_id}")

        # Rolled-back transactions never deliver their NOTIFY payload.
        try:
            async with pool.transaction() as aborted:
                await aborted.notify(channel, "ghost:never-sent")
                raise RuntimeError("cancelled")
        except RuntimeError:
            pass

        note = await listener.recv(timeout=2.0)
        assert note is not None and not isinstance(note, pgd.ListenGap)
        print(f"listener received committed alert: {note.payload}")
        # => listener received committed alert: queued:1,2

    # Typed pgd.Channel[T] encodes and decodes structured payloads end-to-end.
    alert_channel = pgd.Channel(f"dorm_typed_{uuid.uuid4().hex[:8]}", TaskAlert)
    async with pool.listen(alert_channel) as typed_listener:
        await pool.notify(alert_channel, TaskAlert(room="101", urgent=True))
        alert = await typed_listener.recv(timeout=2.0)
        assert alert is not None and not isinstance(alert, pgd.ListenGap)
        assert alert.payload == TaskAlert(room="101", urgent=True)

    # Two keepers hold open transactions simultaneously: keeper B skips keeper A's locked row.
    async with pool.transaction() as tx_a, pool.transaction() as tx_b:
        claimed_a = await claim_next_task(tx_a, "maya")
        claimed_b = await claim_next_task(tx_b, "oskar")
        claimed_c = await claim_next_task(tx_b, "sofia")
        assert claimed_a is not None and claimed_b is not None
        print(f"maya claimed: {claimed_a.summary}")
        # => maya claimed: Sweep peanut shells in 101
        print(f"oskar skipped locked row and claimed: {claimed_b.summary}")
        # => oskar skipped locked row and claimed: Refill mud tub in 104
        print(f"sofia saw remaining unclaimed task: {claimed_c}")
        # => sofia saw remaining unclaimed task: None


async def optimistic_locking_with_xmin(pool: pgd.Pool, dorm: Dormitory, room: Room) -> None:
    # optimistic_lock=True hydrates PostgreSQL's built-in `xmin` system column (zero version col).
    note = await pool.one(
        pgd.insert(FrontDeskNote)
        .values(
            FrontDeskNote(
                dormitory_id=dorm.dormitory_id,
                room_id=room.room_id,
                message="Extra peanuts",
            )
        )
        .returning(FrontDeskNote)
    )
    # Two night clerks read the same row; Oskar commits first, advancing PostgreSQL's `xmin`.
    note_q = pgd.select(FrontDeskNote).where(
        FrontDeskNote.front_desk_note_id == note.front_desk_note_id
    )
    async with pool.pipeline() as pipe:
        h_oskar = pipe.add(note_q)
        h_maya = pipe.add(note_q)
    oskar_copy = h_oskar.one()
    maya_stale = h_maya.one()
    await pool.update(oskar_copy, pgd.Patch(FrontDeskNote, message="Extra peanuts + fresh hay"))

    # Maya's stale `xmin` is rejected cleanly with OptimisticLockError instead of clobbering Oskar.
    try:
        await pool.update(maya_stale, pgd.Patch(FrontDeskNote, message="Quiet floor"))
    except pgd.errors.OptimisticLockError:
        fresh = await pool.one(
            pgd.select(FrontDeskNote).where(
                FrontDeskNote.front_desk_note_id == note.front_desk_note_id
            )
        )
        merged = await pool.update(
            fresh, pgd.Patch(FrontDeskNote, message=f"{fresh.message}; quiet floor")
        )
        print(f"optimistic retry succeeded: {merged.message}")
        # => optimistic retry succeeded: Extra peanuts + fresh hay; quiet floor


async def table_locks_with_timeout(pool: pgd.Pool, guest: Guest) -> None:
    # Acquire a deterministic, timeout-guarded table lock fused with the query + COMMIT in 1 RTT.
    assert issubclass(pgd.errors.TransactionTimeoutError, pgd.errors.WireTimeoutError)
    async with (
        pool.transaction(pgd.TxOptions(timeout=timedelta(seconds=5))) as tx,
        tx.pipeline(commit=True) as pipe,
    ):
        pipe.lock(Guest, mode=pgd.enums.TableLockMode.SHARE_ROW_EXCLUSIVE, timeout=2.0)
        h_pts = pipe.add(
            pgd.select(Guest)
            .columns(Guest.peanut_points, pgd.xmax(Guest), pgd.ctid(Guest))
            .where(Guest.guest_id == guest.guest_id)
        )
    pts, row_xmax, row_ctid = h_pts.one()
    assert isinstance(row_xmax, int) and row_xmax >= 0
    assert isinstance(row_ctid, tuple)
    print(f"pipelined table lock verified peanut_points: {pts}")
    # => pipelined table lock verified peanut_points: 250


async def setup(pool: pgd.Pool) -> tuple[Dormitory, list[Room], list[Guest]]:
    await pool.create_all(*ACT2_TABLES)
    return await seed_lisbon_dorm(pool)


async def run(pool: pgd.Pool, ctx: tuple[Dormitory, list[Room], list[Guest]]) -> None:
    dorm, rooms, guests = ctx
    await savepoints_and_advisory_lock(pool, guests[0])
    await housekeeping_queue_and_notify(pool, rooms)
    await optimistic_locking_with_xmin(pool, dorm, rooms[0])
    await table_locks_with_timeout(pool, guests[0])


async def main() -> None:
    pool = await pgd.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        ctx = await setup(pool)
        await run(pool, ctx)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
