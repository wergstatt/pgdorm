# Stateless pgdorm vs. Unit of Work & Identity Map across four Dormitory shifts.

import asyncio
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

import pgdorm as pgd
from _seed import seed_lisbon_dorm
from schema import (
    ACT2_TABLES,
    DATABASE_URL,
    Booking,
    Charge,
    ChargeKind,
    Guest,
    LoyaltyTier,
    Species,
)

SCHEMA = "ex_uow_and_identity_map"


@dataclass(frozen=True, kw_only=True, slots=True)
class OpeningCharge:
    charge_kind_type_id: ChargeKind
    description: str
    quantity: int
    unit_price: Decimal


async def masked_receipt_without_silent_write(pool: pgd.Pool, guest_id: int) -> None:
    # 1. Hydrated models are detached __slots__ values: formatting or mutating a local
    #    display copy never schedules a hidden UPDATE on commit.
    async with pool.trace() as tr_read:
        pip = await pool.get(Guest, guest_id)
    assert pip is not None

    async with pool.trace() as tr_preview, pool.transaction():
        pip.email = f"{pip.email[0]}***@{pip.email.split('@', 1)[1]}"
    print(f"preview={pip.email} (db_writes={tr_preview.statement_count}, reads={tr_read.rtts} RTT)")
    # => preview=p***@borneo.org (db_writes=0, reads=1 RTT)

    # 2. Writes are explicit commands: Patch[Guest] carries only the dirty column in 1 RTT.
    patch = pgd.Patch(Guest, phone="+60 88 555 019")
    async with pool.trace() as tr_write:
        updated = await pool.one(
            pgd.update(Guest).patch(patch).where(Guest.guest_id == guest_id).returning(Guest)
        )
    print(f"persisted email={updated.email} phone={updated.phone} ({tr_write.rtts} RTT)")
    # => persisted email=pip@borneo.org phone=+60 88 555 019 (1 RTT)


async def atomic_points_and_generated_truth(pool: pgd.Pool, guest_id: int) -> None:
    # No Identity Map: two lookups yield equal, independent value objects (never aliased).
    desk_a = await pool.get(Guest, guest_id)
    desk_b = await pool.get(Guest, guest_id)
    assert desk_a is not None and desk_b is not None
    print(f"equal={desk_a == desk_b} aliased={desk_a is desk_b}")
    # => equal=True aliased=False

    # Compute the increment and virtual GENERATED full_name in PostgreSQL — returned in 1 RTT.
    async with pool.trace() as tr:
        old_pts, new_pts, full_name = await pool.one(
            pgd.update(Guest)
            .set(
                last_name="Kalahari-Okavango",
                loyalty_tier_type_id=LoyaltyTier.SILVER,
                peanut_points=Guest.peanut_points + 250,
            )
            .where(Guest.guest_id == guest_id)
            .returning(pgd.old(Guest.peanut_points), pgd.new(Guest.peanut_points), Guest.full_name)
        )
    print(f"atomic update: {full_name} points={old_pts}->{new_pts} ({tr.rtts} RTT)")
    # => atomic update: Jumbo Kalahari-Okavango points=0->250 (1 RTT)


async def checkin_and_charges_in_one_rtt(pool: pgd.Pool, dorm_id: int, guest_id: int) -> None:
    opening = [
        OpeningCharge(
            charge_kind_type_id=ChargeKind.NIGHTLY_RATE,
            description="Savanna penthouse (3 nights)",
            quantity=3,
            unit_price=Decimal("180.00"),
        ),
        OpeningCharge(
            charge_kind_type_id=ChargeKind.MUD_SPA,
            description="Glacier-mud spa pass",
            quantity=1,
            unit_price=Decimal("45.00"),
        ),
        OpeningCharge(
            charge_kind_type_id=ChargeKind.PEANUT_BAR,
            description="Roasted peanut platter",
            quantity=2,
            unit_price=Decimal("15.00"),
        ),
    ]

    # Explicit 1-RTT pipeline: BEGIN + parent Booking + 3 currval() Charges + COMMIT.
    async with pool.trace() as tr, pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        h_booking = pipe.add(
            pgd.insert(Booking)
            .values(
                Booking(
                    dormitory_id=dorm_id,
                    primary_guest_id=guest_id,
                    stay=pgd.types.Range(lower=date(2026, 10, 1), upper=date(2026, 10, 4)),
                    reference_code="FN-UOW-001",
                )
            )
            .returning(Booking)
        )
        h_charges = [
            pipe.add(
                pgd.insert(Charge)
                .values(item, by_name=True, booking_id=pgd.fn.currval(Booking.booking_id))
                .returning(Charge)
            )
            for item in opening
        ]

    booking = h_booking.one()
    charges = [h.one() for h in h_charges]
    total = sum((c.amount for c in charges), Decimal("0.00"))
    print(
        f"checked in {booking.reference_code} with {len(charges)} charges "
        f"(EUR {total}) in {tr.rtts} RTT ({tr.statement_count} stmts)"
    )
    # => checked in FN-UOW-001 with 3 charges (EUR 615.00) in 1 RTT (6 stmts)


async def set_based_upsert_and_slotted_rows(pool: pgd.Pool) -> None:
    # Set-based upsert in 1 RTT (no Identity Map preload/diff), preserving Jumbo's loyalty state.
    async with pool.trace() as tr:
        synced = await pool.all(
            pgd.insert_many(
                Guest,
                [
                    Guest(
                        email="jumbo@savanna.org",
                        first_name="Jumbo",
                        last_name="Kalahari-Okavango",
                        species_type_id=Species.SAVANNA,
                        country="BW",
                        phone="+267 71 555 001",
                    ),
                    Guest(
                        email="koko@congo.org",
                        first_name="Koko",
                        last_name="Odzala",
                        species_type_id=Species.FOREST,
                        country="CG",
                        phone=None,
                    ),
                ],
            )
            .on_conflict_do_update(
                Guest.email,
                by_name=True,
                exclude=(Guest.loyalty_tier_type_id, Guest.peanut_points),
            )
            .returning(Guest)
        )
    has_dict = any(hasattr(g, "__dict__") for g in synced)
    summary = ", ".join(
        f"{g.first_name}[{g.loyalty_tier_type_id.name}:{g.peanut_points}]" for g in synced
    )
    print(f"set-based sync ({tr.rtts} RTT, __dict__={has_dict}): {summary}")
    # => set-based sync (1 RTT, __dict__=False): Jumbo[SILVER:250], Koko[CALF:0]


async def setup(pool: pgd.Pool) -> tuple[int, list[int]]:
    await pool.create_all(*ACT2_TABLES)
    dorm, _, guests = await seed_lisbon_dorm(pool)
    return dorm.dormitory_id, [g.guest_id for g in guests]


async def run(pool: pgd.Pool, ctx: tuple[int, list[int]]) -> None:
    dorm_id, guest_ids = ctx
    jumbo_id, pip_id, bram_id = guest_ids
    await masked_receipt_without_silent_write(pool, pip_id)
    await atomic_points_and_generated_truth(pool, jumbo_id)
    await checkin_and_charges_in_one_rtt(pool, dorm_id, bram_id)
    await set_based_upsert_and_slotted_rows(pool)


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
