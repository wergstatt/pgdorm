from datetime import date
from decimal import Decimal

import pgdorm as pgd
from pgdorm import Col
from schema._types import Code, Money, OpsTable, RoomCategory, TaskKindType
from schema.core import Dormitory


class Room(OpsTable):
    room_id: Col[int] = pgd.pk()
    dormitory_id: Col[int] = pgd.fk(Dormitory, on_delete=pgd.enums.OnDelete.CASCADE)
    number: Col[Code]
    floor: Col[pgd.types.Int2]
    room_category_type_id: Col[RoomCategory]
    max_weight_kg: Col[pgd.types.Int4] = pgd.col(default=6_000)
    max_guests: Col[pgd.types.Int2]
    amenities: Col[list[str]] = pgd.col(default_factory=list)
    out_of_service: Col[bool] = pgd.col(default=False)

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (
            pgd.Check(cls.max_weight_kg >= 500),
            pgd.Check(cls.max_guests.between(1, 8)),
            pgd.Unique(cls.dormitory_id, cls.number),
            pgd.Index(
                cls.dormitory_id, cls.room_category_type_id, where=cls.out_of_service.is_false()
            ),
        )


class Task(OpsTable):
    task_id: Col[int] = pgd.pk()
    task_kind_type_id: Col[TaskKindType] = pgd.discriminator(TaskKindType)
    room_id: Col[int] = pgd.fk(Room, on_delete=pgd.enums.OnDelete.CASCADE)
    summary: Col[str]
    claimed_by: Col[str | None] = pgd.col(default=None)
    done: Col[bool] = pgd.col(default=False)


class CleaningTask(Task, variant=TaskKindType.CLEANING):
    extra_towels: Col[pgd.types.Int2] = pgd.col(default=2)
    peanut_refill_kg: Col[pgd.types.Int2] = pgd.col(default=5)


class MaintenanceTask(Task, variant=TaskKindType.MAINTENANCE):
    requires_welder: Col[bool] = pgd.col(default=False)
    parts_cost: Col[Money] = pgd.col(default=Decimal("0.00"))


class FrontDeskNote(OpsTable, optimistic_lock=True):
    front_desk_note_id: Col[int] = pgd.pk()
    dormitory_id: Col[int] = pgd.fk(Dormitory, on_delete=pgd.enums.OnDelete.CASCADE)
    room_id: Col[int | None] = pgd.fk(Room, on_delete=pgd.enums.OnDelete.SET_NULL, default=None)
    message: Col[str]

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (pgd.Index(cls.dormitory_id, cls.room_id),)


class RoomFixture(OpsTable):
    """Composable fixture anchor: one fixture may play several roles via 1:1 unique FKs."""

    room_fixture_id: Col[int] = pgd.pk()
    room_id: Col[int] = pgd.fk(Room, on_delete=pgd.enums.OnDelete.CASCADE)
    installed_on: Col[date]


class Bath(OpsTable):
    bath_id: Col[int] = pgd.pk()
    room_fixture_id: Col[int] = pgd.fk(
        RoomFixture, on_delete=pgd.enums.OnDelete.CASCADE, unique=True
    )
    capacity_liters: Col[pgd.types.Int4]


class MudBath(OpsTable):
    mud_bath_id: Col[int] = pgd.pk()
    bath_id: Col[int] = pgd.fk(Bath, on_delete=pgd.enums.OnDelete.CASCADE, unique=True)
    mud_temp_c: Col[pgd.types.Int2]


class TrunkShower(OpsTable):
    trunk_shower_id: Col[int] = pgd.pk()
    room_fixture_id: Col[int] = pgd.fk(
        RoomFixture, on_delete=pgd.enums.OnDelete.CASCADE, unique=True
    )
    nozzle_count: Col[pgd.types.Int2]


class RoomAvailability(OpsTable, unlogged=True):
    """Ephemeral unlogged cache of room availability for fast desk lookups."""

    room_availability_id: Col[int] = pgd.pk()
    room_id: Col[int] = pgd.fk(Room, on_delete=pgd.enums.OnDelete.CASCADE)
    available_on: Col[date]
    is_available: Col[bool] = pgd.col(default=True)
