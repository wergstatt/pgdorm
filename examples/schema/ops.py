from datetime import date
from decimal import Decimal

import pgdorm as pg
from pgdorm import Col
from schema._types import Code, Money, OpsTable, RoomCategory, TaskKindType
from schema.core import Dormitory


class Room(OpsTable):
    room_id: Col[int] = pg.pk()
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    number: Col[Code]
    floor: Col[pg.Int2]
    room_category_type_id: Col[RoomCategory]
    max_weight_kg: Col[pg.Int4] = pg.col(default=6_000)
    max_guests: Col[pg.Int2]
    amenities: Col[list[str]] = pg.col(default_factory=list)
    out_of_service: Col[bool] = pg.col(default=False)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.Check(cls.max_weight_kg >= 500),
            pg.Check(cls.max_guests.between(1, 8)),
            pg.Unique(cls.dormitory_id, cls.number),
            pg.Index(
                cls.dormitory_id, cls.room_category_type_id, where=cls.out_of_service.is_false()
            ),
        )


class Task(OpsTable):
    task_id: Col[int] = pg.pk()
    task_kind_type_id: Col[TaskKindType] = pg.discriminator(TaskKindType)
    room_id: Col[int] = pg.fk(Room, on_delete=pg.enums.OnDelete.CASCADE)
    summary: Col[str]
    claimed_by: Col[str | None] = pg.col(default=None)
    done: Col[bool] = pg.col(default=False)


class CleaningTask(Task, variant=TaskKindType.CLEANING):
    extra_towels: Col[pg.Int2] = pg.col(default=2)
    peanut_refill_kg: Col[pg.Int2] = pg.col(default=5)


class MaintenanceTask(Task, variant=TaskKindType.MAINTENANCE):
    requires_welder: Col[bool] = pg.col(default=False)
    parts_cost: Col[Money] = pg.col(default=Decimal("0.00"))


class FrontDeskNote(OpsTable, optimistic_lock=True):
    front_desk_note_id: Col[int] = pg.pk()
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    room_id: Col[int | None] = pg.fk(Room, on_delete=pg.enums.OnDelete.SET_NULL, default=None)
    message: Col[str]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Index(cls.dormitory_id, cls.room_id),)


class RoomFixture(OpsTable):
    """Composable fixture anchor: one fixture may play several roles via 1:1 unique FKs."""

    room_fixture_id: Col[int] = pg.pk()
    room_id: Col[int] = pg.fk(Room, on_delete=pg.enums.OnDelete.CASCADE)
    installed_on: Col[date]


class Bath(OpsTable):
    bath_id: Col[int] = pg.pk()
    room_fixture_id: Col[int] = pg.fk(RoomFixture, on_delete=pg.enums.OnDelete.CASCADE, unique=True)
    capacity_liters: Col[pg.Int4]


class MudBath(OpsTable):
    mud_bath_id: Col[int] = pg.pk()
    bath_id: Col[int] = pg.fk(Bath, on_delete=pg.enums.OnDelete.CASCADE, unique=True)
    mud_temp_c: Col[pg.Int2]


class TrunkShower(OpsTable):
    trunk_shower_id: Col[int] = pg.pk()
    room_fixture_id: Col[int] = pg.fk(RoomFixture, on_delete=pg.enums.OnDelete.CASCADE, unique=True)
    nozzle_count: Col[pg.Int2]


class RoomAvailability(OpsTable, unlogged=True):
    """Ephemeral unlogged cache of room availability for fast desk lookups."""

    room_availability_id: Col[int] = pg.pk()
    room_id: Col[int] = pg.fk(Room, on_delete=pg.enums.OnDelete.CASCADE)
    available_on: Col[date]
    is_available: Col[bool] = pg.col(default=True)
