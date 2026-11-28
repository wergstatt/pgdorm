# Tri-state UNSET patches, PG 18 RETURNING OLD/NEW, unsafe-DML guard, and typed constraint errors.

import asyncio
from datetime import date

import pgdorm as pg
from schema import ACT1_TABLES, DATABASE_URL, Dormitory, Guest, Room, RoomCategory, Species

SCHEMA = "ex_patch_and_returning"


async def patch_guest(
    pool: pg.Pool,
    guest_id: int,
    *,
    phone: str | pg.UnsetType | None = pg.UNSET,
    country: str | pg.UnsetType | None = pg.UNSET,
    marketing_opt_in: bool | pg.UnsetType = pg.UNSET,
) -> Guest:
    # UNSET skips the column, None writes SQL NULL, and a concrete value overwrites it.
    return await pool.one(
        pg.update(Guest)
        .set(phone=phone, country=country, marketing_opt_in=marketing_opt_in)
        .where(Guest.guest_id == guest_id)
        .returning(Guest)
    )


async def run(pool: pg.Pool) -> None:
    await pool.create_all(*ACT1_TABLES)

    dorm = await pool.one(
        pg.insert(Dormitory)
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
        pg.insert(Guest)
        .values(
            Guest(
                email="pip@borneo.org",
                first_name="Pip",
                last_name="Kinabatangan",
                species=Species.PYGMY,
                phone="+60 88 555 019",
                country="MY",
            )
        )
        .returning(Guest)
    )

    pip = await patch_guest(pool, pip.guest_id, marketing_opt_in=True)
    print(f"opted in: phone={pip.phone}, country={pip.country}, opt_in={pip.marketing_opt_in}")
    # => opted in: phone=+60 88 555 019, country=MY, opt_in=True

    pip = await patch_guest(pool, pip.guest_id, phone=None)
    print(f"cleared phone: phone={pip.phone}, country={pip.country}")
    # => cleared phone: phone=None, country=MY

    # Server-side arithmetic prevents lost updates; PG 18 RETURNING OLD/NEW reports both in 1 RTT.
    async with pool.trace() as tr:
        before, after = await pool.one(
            pg.update(Guest)
            .set(peanut_points=Guest.peanut_points + 1_250)
            .where(Guest.guest_id == pip.guest_id)
            .returning(pg.old(Guest.peanut_points), pg.new(Guest.peanut_points))
        )
    print(f"peanut points: {before} -> {after} ({tr.rtts} RTT)")
    # => peanut points: 0 -> 1250 (1 RTT)

    await pool.execute(
        pg.insert(Room).values(
            Room(
                dormitory_id=dorm.dormitory_id,
                number="101",
                floor=1,
                category=RoomCategory.BUNK,
                max_guests=2,
            )
        )
    )

    # Constraint violations surface as typed exceptions carrying the exact constraint name.
    try:
        await pool.execute(
            pg.insert(Room).values(
                Room(
                    dormitory_id=dorm.dormitory_id,
                    number="101",
                    floor=1,
                    category=RoomCategory.BUNK,
                    max_guests=2,
                )
            )
        )
    except pg.UniqueViolationError as err:
        print(f"duplicate room blocked: {err.constraint}")
        # => duplicate room blocked: room_dormitory_id_number_key

    try:
        await pool.execute(
            pg.insert(Room).values(
                Room(
                    dormitory_id=dorm.dormitory_id,
                    number="999",
                    floor=9,
                    category=RoomCategory.PENTHOUSE,
                    max_guests=20,
                )
            )
        )
    except pg.CheckViolationError as err:
        print(f"overcrowded room blocked: {err.constraint}")
        # => overcrowded room blocked: room_max_guests

    try:
        await pool.execute(
            pg.insert(Room).values(
                Room(
                    dormitory_id=-1,
                    number="404",
                    floor=4,
                    category=RoomCategory.POD,
                    max_guests=2,
                )
            )
        )
    except pg.ForeignKeyViolationError as err:
        print(f"orphan room blocked: {err.constraint}")
        # => orphan room blocked: room_dormitory_id_fkey

    # Bare DELETE / UPDATE without WHERE is refused at compile time unless explicitly justified.
    try:
        pg.compile(pg.delete(Room))
    except pg.UnsafeDmlError:
        print("full-table delete refused by UnsafeDmlError")
        # => full-table delete refused by UnsafeDmlError


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
