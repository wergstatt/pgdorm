from collections.abc import Sequence
from datetime import date, datetime, time
from decimal import Decimal
from uuid import UUID

import pgdorm as pg
from schema import (
    ALL_TABLES,
    Code,
    Country,
    Email,
    LoyaltyTier,
    LoyaltyTierType,
    Money,
    Region,
    Room,
    Species,
    SpeciesType,
    StayPreferences,
)


def replace_tables(
    base: Sequence[type[pg.Table]],
    *replacements: type[pg.Table],
) -> tuple[type[pg.Table], ...]:
    """Return a table group with matching physical tables replaced by evolution variants.

    Each replacement class uses the same singular ``snake_case`` table name as its
    canonical counterpart in ``examples/schema.py`` (or introduces a new table at the end).
    """
    by_name: dict[str, type[pg.Table]] = {t.__pg_table__: t for t in replacements}
    result: list[type[pg.Table]] = []
    seen: set[str] = set()
    for table in base:
        name = table.__pg_table__
        result.append(by_name.get(name, table))
        seen.add(name)
    for table in replacements:
        if table.__pg_table__ not in seen:
            result.append(table)
    return tuple(result)


class Renovated:
    class Dormitory(pg.Table):
        dormitory_id: pg.Col[int] = pg.pk(default=pg.identity())
        region_id: pg.Col[int | None] = pg.fk(Region, default=None)
        code: pg.Col[Code] = pg.col(unique=True)
        name: pg.Col[str]
        city: pg.Col[str]
        country: pg.Col[Country]
        timezone: pg.Col[str]
        check_in: pg.Col[time] = pg.col(default=time(15, 0))
        check_out: pg.Col[time] = pg.col(default=time(11, 0))
        city_tax: pg.Col[Money] = pg.col(default=Decimal("2.50"))
        opened_on: pg.Col[date]
        quiet_hours: pg.Col[bool] = pg.col(default=True)

    class Guest(pg.Table):
        guest_id: pg.Col[int] = pg.pk(default=pg.identity())
        public_id: pg.Col[UUID] = pg.col(default=pg.uuidv7(), unique=True)
        email: pg.Col[Email] = pg.col(unique=True)
        first_name: pg.Col[str]
        last_name: pg.Col[str]
        full_name: pg.Col[str] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)
        species: pg.Col[Species] = pg.fk(SpeciesType, default=Species.SAVANNA)
        phone_e164: pg.Col[str] = pg.col(index=True)
        country: pg.Col[Country | None] = pg.col(default=None)
        birth_date: pg.Col[date | None] = pg.col(default=None)
        loyalty_tier: pg.Col[LoyaltyTier] = pg.fk(LoyaltyTierType, default=LoyaltyTier.CALF)
        peanut_points: pg.Col[int] = pg.col(default=0)
        preferences: pg.Col[pg.Jsonb[StayPreferences]] = pg.col(default_factory=StayPreferences)
        marketing_opt_in: pg.Col[bool] = pg.col(default=False)
        created_at: pg.Col[datetime] = pg.col(default=pg.now(), server_managed=True)

        @classmethod
        def __generated__(cls) -> tuple[pg.Generated, ...]:
            return (pg.Generated(cls.full_name, cls.first_name.concat(" ").concat(cls.last_name)),)

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.Index(cls.last_name, cls.guest_id),
                pg.Check(pg.func("length", cls.phone_e164, returns=int) > 0),
            )

    class MaintenanceNote(pg.Table):
        maintenance_note_id: pg.Col[int] = pg.pk(default=pg.identity())
        room_id: pg.Col[int] = pg.fk(Room, on_delete=pg.enums.OnDelete.CASCADE)
        summary: pg.Col[str] = pg.col()


RENOVATED_TABLES: tuple[type[pg.Table], ...] = replace_tables(
    ALL_TABLES,
    Renovated.Dormitory,
    Renovated.Guest,
    Renovated.MaintenanceNote,
)
