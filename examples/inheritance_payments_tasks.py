# Single-table inheritance (Payment & Task STI) and 1:1 unique-FK composition (RoomFixture).

import asyncio
from datetime import date
from decimal import Decimal

import pgdorm as pgd
from _seed import seed_lisbon_dorm
from schema import (
    ACT2_TABLES,
    DATABASE_URL,
    BankTransfer,
    Bath,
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


async def polymorphic_payments_sti(pool: pgd.Pool, dorm: Dormitory, guest: Guest) -> None:
    booking = await pool.one(
        pgd.insert(Booking)
        .values(
            Booking(
                dormitory_id=dorm.dormitory_id,
                primary_guest_id=guest.guest_id,
                stay=pgd.types.Range(lower=date(2026, 8, 1), upper=date(2026, 8, 4)),
                reference_code="PAY-301",
            )
        )
        .returning(Booking)
    )

    # All three variants share one `payment` table guarded by an INT4 TypeTable discriminator
    # and auto-generated disjoint CHECK constraints (no string discriminators allowed).
    async with pool.pipeline() as pipe:
        pipe.add(
            pgd.insert(CardPayment).values(
                CardPayment(
                    booking_id=booking.booking_id,
                    amount=Decimal("180.00"),
                    card_last4="4242",
                )
            )
        )
        pipe.add(
            pgd.insert(BankTransfer).values(
                BankTransfer(
                    booking_id=booking.booking_id,
                    amount=Decimal("240.00"),
                    iban="PT50000201231234567890154",
                )
            )
        )
        pipe.add(
            pgd.insert(VoucherPayment).values(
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
        h_all = pipe.add(pgd.select(Payment).order_by(Payment.payment_id.asc()))
        h_cards = pipe.add(pgd.select(CardPayment))
        h_summary = pipe.add(
            pgd.select(Payment)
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


async def polymorphic_tasks_sti(pool: pgd.Pool, rooms: list[Room]) -> None:
    # Single-table inheritance (`variant=...`) stores CleaningTask & MaintenanceTask in one `task`
    # table with a TypeTable discriminator, so both insert in 1 pipelined RTT and hydrate typed.
    async with pool.trace() as tr, pool.pipeline() as pipe:
        h_clean = pipe.add(
            pgd.insert(CleaningTask)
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
        h_maint = pipe.add(
            pgd.insert(MaintenanceTask)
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
    clean, maint = h_clean.one(), h_maint.one()
    print(f"inserted 2 STI tasks in {tr.rtts} RTT")
    # => inserted 2 STI tasks in 1 RTT
    print(f"cleaning #{clean.task_id}: {clean.peanut_refill_kg}kg peanuts")
    # => cleaning #1: 6kg peanuts
    print(f"maintenance #{maint.task_id}: welder={maint.requires_welder} cost={maint.parts_cost}")
    # => maintenance #2: welder=True cost=145.50

    # Querying `MaintenanceTask` auto-filters by discriminator; querying `Task` hydrates subclasses.
    async with pool.pipeline() as pipe:
        h_welding = pipe.add(
            pgd.select(MaintenanceTask).where(MaintenanceTask.requires_welder.is_true())
        )
        h_queue = pipe.add(pgd.select(Task).order_by(Task.task_id.asc()))
    print("welding jobs:", [j.summary for j in h_welding.all()])
    # => welding jobs: ['Weld mammoth bunk ladder in 104']

    for task in h_queue.all():
        print(f"queue [{task.task_kind_type_id.name}]: {task.summary}")
        # => queue [CLEANING]: Restock bamboo pillows in 101
        # => queue [MAINTENANCE]: Weld mammoth bunk ladder in 104


async def fixtures_one_to_one_composition(pool: pgd.Pool, rooms: list[Room]) -> None:
    # Overlapping optional roles use explicit 1:1 unique FKs: RoomFixture -> Bath -> MudBath
    # plus TrunkShower on the same RoomFixture (no discriminator needed, standard CASCADE deletes).
    async with pool.transaction() as tx:
        fixture = await tx.one(
            pgd.insert(RoomFixture)
            .values(RoomFixture(room_id=rooms[0].room_id, installed_on=date(2026, 4, 1)))
            .returning(RoomFixture)
        )
        bath = await tx.one(
            pgd.insert(Bath)
            .values(Bath(room_fixture_id=fixture.room_fixture_id, capacity_liters=900))
            .returning(Bath)
        )
        async with tx.pipeline(commit=True) as pipe:
            pipe.add(pgd.insert(MudBath).values(MudBath(bath_id=bath.bath_id, mud_temp_c=41)))
            pipe.add(
                pgd.insert(TrunkShower).values(
                    TrunkShower(room_fixture_id=fixture.room_fixture_id, nozzle_count=6)
                )
            )
    print(f"composed mud bath + trunk shower on fixture #{fixture.room_fixture_id}")
    # => composed mud bath + trunk shower on fixture #1

    # Explicit JOINs traverse the 1:1 composition graph cleanly with zero hidden magic.
    async with pool.pipeline() as pipe:
        h_warm_spas = pipe.add(
            pgd.select(Room)
            .join(RoomFixture)
            .join(Bath)
            .join(MudBath)
            .columns(Room.number, Bath.capacity_liters, MudBath.mud_temp_c)
            .where(MudBath.mud_temp_c >= 40)
        )
        h_showers = pipe.add(pgd.select(TrunkShower).join(RoomFixture).columns(RoomFixture.room_id))
    print("warm spas:", h_warm_spas.all())
    # => warm spas: [('101', 900, 41)]
    print("trunk showers in rooms:", [room_id for (room_id,) in h_showers.all()])
    # => trunk showers in rooms: [1]

    # Deleting the root RoomFixture cascades cleanly to Bath, MudBath, and TrunkShower.
    gone = await pool.execute(
        pgd.delete(RoomFixture).where(RoomFixture.installed_on < date(2026, 5, 1))
    )
    left = await pool.all(pgd.select(RoomFixture))
    print(f"retired {gone} fixture(s); fixtures left: {len(left)}")
    # => retired 1 fixture(s); fixtures left: 0


async def setup(pool: pgd.Pool) -> tuple[Dormitory, list[Room], list[Guest]]:
    await pool.create_all(*ACT2_TABLES)
    return await seed_lisbon_dorm(pool)


async def run(pool: pgd.Pool, ctx: tuple[Dormitory, list[Room], list[Guest]]) -> None:
    dorm, rooms, guests = ctx
    await polymorphic_payments_sti(pool, dorm, guests[0])
    await polymorphic_tasks_sti(pool, rooms)
    await fixtures_one_to_one_composition(pool, rooms)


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
