from datetime import date
from decimal import Decimal

import pgdorm as pg
from schema import Dormitory, Guest, Room, RoomCategory, Species, StayPreferences

FLOOR_LAYOUT: tuple[tuple[str, RoomCategory, int, int, tuple[str, ...]], ...] = (
    ("01", RoomCategory.BUNK, 2_000, 2, ("peanut_bin",)),
    ("02", RoomCategory.POD, 3_500, 2, ("acoustic_curtain",)),
    ("03", RoomCategory.PRIVATE, 6_000, 3, ("reinforced_floor", "mud_shower")),
    ("04", RoomCategory.PENTHOUSE, 9_000, 4, ("reinforced_floor", "river_view", "mud_spa")),
)


async def seed_lisbon_dorm(pool: pg.Pool) -> tuple[Dormitory, list[Room], list[Guest]]:
    """Populate a baseline Lisbon Elephant Dormitory for Acts II-V examples."""
    async with pool.transaction() as tx:
        dorm = await tx.one(
            pg.insert(Dormitory)
            .values(
                Dormitory(
                    code="LIS",
                    name="The Elephant Dormitory — Lisbon",
                    city="Lisbon",
                    country="PT",
                    timezone="Europe/Lisbon",
                    city_tax=Decimal("4.00"),
                    opened_on=date(2024, 5, 1),
                )
            )
            .returning(Dormitory)
        )
        rooms = await tx.all(
            pg.insert_many(
                Room,
                [
                    Room(
                        dormitory_id=dorm.dormitory_id,
                        number=f"{floor}{suffix}",
                        floor=floor,
                        room_category_type_id=category,
                        max_weight_kg=max_weight,
                        max_guests=max_guests,
                        amenities=list(amenities),
                    )
                    for floor in (1, 2, 3)
                    for suffix, category, max_weight, max_guests, amenities in FLOOR_LAYOUT
                ],
            ).returning(Room)
        )
        guests = await tx.all(
            pg.insert_many(
                Guest,
                [
                    Guest(
                        email="jumbo@savanna.org",
                        first_name="Jumbo",
                        last_name="Kalahari",
                        species_type_id=Species.SAVANNA,
                        country="BW",
                        preferences=StayPreferences(reinforced_floor=True, extra_peanuts=True),
                    ),
                    Guest(
                        email="pip@borneo.org",
                        first_name="Pip",
                        last_name="Kinabatangan",
                        species_type_id=Species.PYGMY,
                        country="MY",
                        preferences=StayPreferences(pillow="bamboo"),
                    ),
                    Guest(
                        email="bram@tundra.org",
                        first_name="Bram",
                        last_name="Pleistocene",
                        species_type_id=Species.MAMMOTH,
                        country="IS",
                        preferences=StayPreferences(reinforced_floor=True, mud_bath_access=True),
                    ),
                ],
            ).returning(Guest)
        )
    return dorm, rooms, guests
