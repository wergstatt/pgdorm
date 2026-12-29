# Tri-state UNSET patches, RETURNING OLD/NEW, unsafe-DML guard, and typed constraint errors.

import asyncio
from datetime import date

import pgdorm as pgd
import pgdorm.typing as pgt
from schema import ACT1_TABLES, DATABASE_URL, Dormitory, Guest, Room, RoomCategory, Species

SCHEMA = "ex_patch_and_returning"


async def patch_guest(
    pool: pgd.Pool,
    guest_id: int,
    *,
    phone: str | pgt.UnsetType | None = pgd.UNSET,
    country: str | pgt.UnsetType | None = pgd.UNSET,
    marketing_opt_in: bool | pgt.UnsetType = pgd.UNSET,
) -> Guest:
    # UNSET skips the column, None writes SQL NULL, and a concrete value overwrites it.
    return await pool.one(
        pgd.update(Guest)
        .set(phone=phone, country=country, marketing_opt_in=marketing_opt_in)
        .where(Guest.guest_id == guest_id)
        .returning(Guest)
    )


async def check_in_pip(pool: pgd.Pool) -> tuple[Dormitory, Guest]:
    # Provision Act 1 tables and seed Lisbon plus pygmy guest Pip for partial-patch demos.
    await pool.create_all(*ACT1_TABLES)
    dorm = await pool.one(
        pgd.insert(Dormitory)
        .values(
            Dormitory(
                code="LIS",
                name="The Elephant Dormitory — Lisbon",
                city="Lisbon",
                country="PT",
                timezone="Europe/Lisbon",
                opened_on=date(2024, 5, 1),
            )
        )
        .returning(Dormitory)
    )
    pip = await pool.one(
        pgd.insert(Guest)
        .values(
            Guest(
                email="pip@borneo.org",
                first_name="Pip",
                last_name="Kinabatangan",
                species_type_id=Species.PYGMY,
                phone="+60 88 555 019",
                country="MY",
            )
        )
        .returning(Guest)
    )
    return dorm, pip


async def run(pool: pgd.Pool, ctx: tuple[Dormitory, Guest]) -> None:
    dorm, pip = ctx

    pip = await patch_guest(pool, pip.guest_id, marketing_opt_in=True)
    print(f"opted in: phone={pip.phone}, country={pip.country}, opt_in={pip.marketing_opt_in}")
    # => opted in: phone=+60 88 555 019, country=MY, opt_in=True

    pip = await patch_guest(pool, pip.guest_id, phone=None)
    print(f"cleared phone: phone={pip.phone}, country={pip.country}")
    # => cleared phone: phone=None, country=MY

    await credit_points(pool, pip.guest_id)
    await reject_bad_writes(pool, dorm)


async def credit_points(pool: pgd.Pool, guest_id: int) -> None:
    # Server-side arithmetic prevents lost updates; RETURNING OLD/NEW + expr reports all in 1 RTT.
    async with pool.trace() as tr:
        before, after, doubled = await pool.one(
            pgd.update(Guest)
            .set(peanut_points=Guest.peanut_points + 1_250)
            .where(Guest.guest_id == guest_id)
            .returning(
                pgd.old(Guest.peanut_points),
                pgd.new(Guest.peanut_points),
                (Guest.peanut_points * 2).alias("doubled"),
            )
        )
    print(f"peanut points: {before} -> {after} (2x={doubled}, {tr.rtts} RTT)")
    # => peanut points: 0 -> 1250 (2x=2500, 1 RTT)


async def reject_bad_writes(pool: pgd.Pool, dorm: Dormitory) -> None:
    room_101 = Room(
        dormitory_id=dorm.dormitory_id,
        number="101",
        floor=1,
        room_category_type_id=RoomCategory.BUNK,
        max_guests=2,
    )
    await pool.execute(pgd.insert(Room).values(room_101))

    # Constraint violations surface as typed exceptions carrying the exact constraint name.
    try:
        await pool.execute(pgd.insert(Room).values(room_101))
    except pgd.errors.UniqueViolationError as err:
        print(f"duplicate room blocked: {err.constraint_name}")
        # => duplicate room blocked: uq__room__dormitory_id__number__zpapyc

    try:
        await pool.execute(
            pgd.insert(Room).values(
                Room(
                    dormitory_id=dorm.dormitory_id,
                    number="999",
                    floor=9,
                    room_category_type_id=RoomCategory.PENTHOUSE,
                    max_guests=20,
                )
            )
        )
    except pgd.errors.CheckViolationError as err:
        print(f"overcrowded room blocked: {err.constraint_name}")
        # => overcrowded room blocked: ck__room__max_guests_between_1_and_8__rklvfl

    try:
        await pool.execute(
            pgd.insert(Room).values(
                Room(
                    dormitory_id=-1,
                    number="404",
                    floor=4,
                    room_category_type_id=RoomCategory.POD,
                    max_guests=2,
                )
            )
        )
    except pgd.errors.ForeignKeyViolationError as err:
        print(f"orphan room blocked: {err.constraint_name}")
        # => orphan room blocked: fk__room__dormitory_id__dormitory__mwnhzk

    # Bare DELETE / UPDATE without WHERE is refused at compile time unless explicitly justified.
    try:
        pgd.compile(pgd.delete(Room))
    except pgd.errors.UnsafeDmlError:
        print("full-table delete refused by UnsafeDmlError")
        # => full-table delete refused by UnsafeDmlError


async def setup(pool: pgd.Pool) -> tuple[Dormitory, Guest]:
    return await check_in_pip(pool)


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
