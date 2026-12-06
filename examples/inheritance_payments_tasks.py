# Single-table inheritance (Payment STI) and class-table inheritance (Task CTI) with TypeTables.

import asyncio
from datetime import date
from decimal import Decimal

import pgdorm as pg
from _seed import seed_lisbon_dorm
from schema import (
    ACT2_TABLES,
    DATABASE_URL,
    BankTransfer,
    Booking,
    CardPayment,
    CleaningTask,
    Dormitory,
    Guest,
    MaintenanceTask,
    MudBath,
    Payment,
    PaymentMethodType,
    Room,
    RoomFixture,
    Task,
    TrunkShower,
    VoucherPayment,
)

SCHEMA = "ex_inheritance_payments_tasks"


async def polymorphic_payments_sti(pool: pg.Pool, dorm: Dormitory, guest: Guest) -> None:
    booking = await pool.one(
        pg.insert(Booking)
        .values(
            Booking(
                dormitory_id=dorm.dormitory_id,
                primary_guest_id=guest.guest_id,
                stay=pg.Range(lower=date(2026, 8, 1), upper=date(2026, 8, 4)),
                reference_code="PAY-301",
            )
        )
        .returning(Booking)
    )

    # All three variants share one `payment` table guarded by an INT4 TypeTable discriminator
    # and auto-generated disjoint CHECK constraints (no string discriminators allowed).
    async with pool.pipeline() as pipe:
        pipe.add(
            pg.insert(CardPayment).values(
                CardPayment(
                    booking_id=booking.booking_id,
                    amount=Decimal("180.00"),
                    card_last4="4242",
                )
            )
        )
        pipe.add(
            pg.insert(BankTransfer).values(
                BankTransfer(
                    booking_id=booking.booking_id,
                    amount=Decimal("240.00"),
                    iban="PT50000201231234567890154",
                )
            )
        )
        pipe.add(
            pg.insert(VoucherPayment).values(
                VoucherPayment(
                    booking_id=booking.booking_id,
                    amount=Decimal("50.00"),
                    voucher_code="PEANUT-VIP",
                )
            )
        )

    # Querying the root `Payment` hydrates exact Python subclasses polymorphically;
    # querying a variant auto-injects `WHERE "payment_method_type_id" = $1`.
    async with pool.pipeline() as pipe:
        h_all = pipe.add(pg.select(Payment).order_by(Payment.payment_id.asc()))
        h_cards = pipe.add(pg.select(CardPayment))
        h_summary = pipe.add(
            pg.select(Payment)
            .join(PaymentMethodType)
            .columns(PaymentMethodType.code, Payment.amount)
            .order_by(Payment.payment_id.asc())
        )
    print("polymorphic types:", [type(p).__name__ for p in h_all.all()])
    # => polymorphic types: ['CardPayment', 'BankTransfer', 'VoucherPayment']
    print("card payments:", [(c.card_last4, str(c.amount)) for c in h_cards.all()])
    # => card payments: [('4242', '180.00')]
    print("payment ledger:", [(code, str(amt)) for code, amt in h_summary.all()])
    # => payment ledger: [('card', '180.00'), ('transfer', '240.00'), ('voucher', '50.00')]


async def joined_tasks_cti(pool: pg.Pool, rooms: list[Room]) -> None:
    # Class-table inheritance (`joined=True`) inserts into both `task` and the subtype table
    # atomically in 1 RTT via a writable CTE (`WITH _pgdorm_cti_0 AS (...) INSERT INTO ...`).
    async with pool.trace() as tr:
        clean = await pool.one(
            pg.insert(CleaningTask)
            .values(
                CleaningTask(
                    room_id=rooms[0].room_id,
                    summary="Restock bamboo pillows in 101",
                    extra_towels=4,
                    peanut_refill_kg=6,
                )
            )
            .returning(CleaningTask)
        )
        maint = await pool.one(
            pg.insert(MaintenanceTask)
            .values(
                MaintenanceTask(
                    room_id=rooms[3].room_id,
                    summary="Weld mammoth bunk ladder in 104",
                    requires_welder=True,
                    parts_cost=Decimal("145.50"),
                )
            )
            .returning(MaintenanceTask)
        )
    print(f"inserted 2 CTI tasks across 3 tables in {tr.rtts} RTTs")
    # => inserted 2 CTI tasks across 3 tables in 2 RTTs
    print(f"cleaning #{clean.task_id}: {clean.peanut_refill_kg}kg peanuts")
    # => cleaning #1: 6kg peanuts
    print(f"maintenance #{maint.task_id}: welder={maint.requires_welder} cost={maint.parts_cost}")
    # => maintenance #2: welder=True cost=145.50

    # Querying `MaintenanceTask` auto-joins `task` + `maintenance_task` and returns full models;
    # querying base `Task` lists the unified work queue without touching subtype tables.
    async with pool.pipeline() as pipe:
        h_welding = pipe.add(
            pg.select(MaintenanceTask).where(MaintenanceTask.requires_welder.is_true())
        )
        h_queue = pipe.add(pg.select(Task).order_by(Task.task_id.asc()))
    print("welding jobs:", [j.summary for j in h_welding.all()])
    # => welding jobs: ['Weld mammoth bunk ladder in 104']

    for task in h_queue.all():
        print(f"queue [{task.task_kind_type_id.name}]: {task.summary}")
        # => queue [CLEANING]: Restock bamboo pillows in 101
        # => queue [MAINTENANCE]: Weld mammoth bunk ladder in 104


async def fixtures_open_cti(pool: pg.Pool, rooms: list[Room]) -> None:
    # Open CTI without a discriminator, three levels deep: room_fixture -> bath -> mud_bath.
    # One writable-CTE INSERT fills all three tables in 1 RTT.
    async with pool.trace() as tr:
        spa = await pool.one(
            pg.insert(MudBath)
            .values(
                MudBath(
                    room_id=rooms[0].room_id,
                    installed_on=date(2026, 4, 1),
                    capacity_liters=900,
                    mud_temp_c=41,
                )
            )
            .returning(MudBath)
        )
    print(f"mud bath #{spa.room_fixture_id} across 3 tables in {tr.rtts} RTT")
    # => mud bath #1 across 3 tables in 1 RTT

    # Roles overlap: the same fixture is also a trunk shower (no discriminator to forbid it).
    await pool.execute(
        pg.insert_subtype(TrunkShower, room_fixture_id=spa.room_fixture_id, nozzle_count=6)
    )

    # An aliased subtype joins each ancestor as `<alias>__<ancestor>`; filters may use any level.
    hot = MudBath.alias("hot")
    async with pool.pipeline() as pipe:
        h_warm_spas = pipe.add(
            pg.select(Room)
            .join(hot)
            .columns(Room.number, hot.capacity_liters, hot.mud_temp_c)
            .where(hot.mud_temp_c >= 40)
        )
        h_showers = pipe.add(pg.select(TrunkShower).columns(TrunkShower.room_id))
    print("warm spas:", h_warm_spas.all())
    # => warm spas: [('101', 900, 41)]
    print("trunk showers in rooms:", [room_id for (room_id,) in h_showers.all()])
    # => trunk showers in rooms: [1]

    # Deleting a subtype deletes its root row, so every role of that fixture goes with it.
    gone = await pool.execute(pg.delete(MudBath).where(MudBath.installed_on < date(2026, 5, 1)))
    left = await pool.all(pg.select(RoomFixture))
    print(f"retired {gone} fixture(s); fixtures left: {len(left)}")
    # => retired 1 fixture(s); fixtures left: 0


async def setup(pool: pg.Pool) -> tuple[Dormitory, list[Room], list[Guest]]:
    await pool.create_all(*ACT2_TABLES)
    return await seed_lisbon_dorm(pool)


async def run(pool: pg.Pool, ctx: tuple[Dormitory, list[Room], list[Guest]]) -> None:
    dorm, rooms, guests = ctx
    await polymorphic_payments_sti(pool, dorm, guests[0])
    await joined_tasks_cti(pool, rooms)
    await fixtures_open_cti(pool, rooms)


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        ctx = await setup(pool)
        await run(pool, ctx)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
