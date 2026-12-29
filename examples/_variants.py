from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from uuid import UUID

import pgdorm as pgd
from pgdorm import Col
from pgdorm.types import Range
from schema import (
    ALL_TABLES,
    BookingChannel,
    BookingStatus,
    Code,
    Country,
    Dormitory,
    Email,
    Guest,
    LoyaltyTier,
    Money,
    Region,
    RoomCategory,
    Species,
)


def replace_tables(
    base: Sequence[pgd.AnyTable],
    *replacements: pgd.AnyTable,
) -> tuple[pgd.AnyTable, ...]:
    """Return a table group with matching physical tables replaced by evolution variants.

    Each replacement class uses the same singular ``snake_case`` table name as its
    canonical counterpart in ``examples/schema.py`` (or introduces a new table at the end).
    """
    by_name: dict[str, pgd.AnyTable] = {t.__pg_table__: t for t in replacements}
    result: list[pgd.AnyTable] = []
    seen: set[str] = set()
    for table in base:
        name = table.__pg_table__
        result.append(by_name.get(name, table))
        seen.add(name)
    for table in replacements:
        if table.__pg_table__ not in seen:
            result.append(table)
    return tuple(result)


@dataclass(frozen=True, kw_only=True, slots=True)
class RenovationStep:
    chapter: int
    slug: str
    replacements: tuple[pgd.AnyTable, ...]
    expected_op_kinds: tuple[str, ...]


class Step1:
    class Dormitory(pgd.Table, schema="core"):
        dormitory_id: Col[int] = pgd.pk()
        region_id: Col[int | None] = pgd.fk(
            Region, on_delete=pgd.enums.OnDelete.SET_NULL, default=None
        )
        code: Col[str] = pgd.col(unique=True)
        name: Col[str]
        city: Col[str]
        country: Col[Country]
        timezone: Col[str]
        check_in: Col[time] = pgd.col(default=time(15, 0))
        check_out: Col[time] = pgd.col(default=time(11, 0))
        city_tax: Col[Money] = pgd.col(default=Decimal("3.00"))
        opened_on: Col[date]
        quiet_hours: Col[bool] = pgd.col(default=True)


class Step2:
    class Room(pgd.Table, schema="ops"):
        room_id: Col[int] = pgd.pk()
        dormitory_id: Col[int] = pgd.fk(Dormitory, on_delete=pgd.enums.OnDelete.CASCADE)
        number: Col[Code]
        floor: Col[pgd.types.Int2]
        room_category_type_id: Col[RoomCategory]
        max_weight_kg: Col[pgd.types.Int4] = pgd.col(default=6_000)
        max_guests: Col[pgd.types.Int2]
        amenities: Col[list[str]] = pgd.col(default_factory=list)
        out_of_service: Col[bool] = pgd.col(default=False)
        heavy_duty: Col[bool] = pgd.generated(mode=pgd.enums.GeneratedMode.VIRTUAL)

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (
                pgd.Check(cls.max_weight_kg >= 500),
                pgd.Check(cls.max_guests.between(1, 8)),
                pgd.Check(cls.floor >= 0),
                pgd.Unique(cls.dormitory_id, cls.number),
                pgd.Unique(cls.dormitory_id, cls.floor, cls.number),
                pgd.Index(
                    cls.dormitory_id, cls.room_category_type_id, where=cls.out_of_service.is_false()
                ),
            )

        @classmethod
        def __generated__(cls) -> tuple[pgd.Generated, ...]:
            return (pgd.Generated(cls.heavy_duty, cls.max_weight_kg >= 6000),)


class Step3:
    class Guest(
        pgd.Table, schema="desk", comment="Registered elephant guests across all dormitories."
    ):
        guest_id: Col[int] = pgd.pk()
        public_id: Col[UUID] = pgd.public_id()
        email: Col[Email] = pgd.col(
            unique=True, comment="Primary contact email for booking confirmations."
        )
        first_name: Col[str]
        last_name: Col[str]
        full_name: Col[str] = pgd.generated(mode=pgd.enums.GeneratedMode.VIRTUAL)
        species_type_id: Col[Species] = pgd.col(default=Species.SAVANNA)
        contact_phone: Col[str | None] = pgd.col(default=None)
        country: Col[Country | None] = pgd.col(default=None)
        birth_date: Col[date | None] = pgd.col(default=None)
        loyalty_tier_type_id: Col[LoyaltyTier] = pgd.col(default=LoyaltyTier.CALF)
        peanut_points: Col[int] = pgd.col(default=0)
        reinforced_floor: Col[bool] = pgd.col(default=False)
        extra_peanuts: Col[bool] = pgd.col(default=False)
        mud_bath_access: Col[bool] = pgd.col(default=False)
        pillow: Col[str | None] = pgd.col(default=None)
        marketing_opt_in: Col[bool] = pgd.col(default=False)
        created_at: Col[datetime] = pgd.created_at()

        @classmethod
        def __generated__(cls) -> tuple[pgd.Generated, ...]:
            return (pgd.Generated(cls.full_name, cls.first_name.concat(" ").concat(cls.last_name)),)

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (
                pgd.Index(cls.last_name, cls.guest_id),
                pgd.Index(
                    pgd.Index.col(pgd.func("lower", cls.last_name), opclass="gin_trgm_ops"),
                    using=pgd.enums.IndexMethod.GIN,
                ),
            )


class Step4:
    class Guest(
        pgd.Table, schema="desk", comment="Registered elephant guests across all dormitories."
    ):
        guest_id: Col[int] = pgd.pk()
        public_id: Col[UUID] = pgd.public_id()
        email: Col[Email] = pgd.col(
            unique=True, comment="Primary contact email for booking confirmations."
        )
        first_name: Col[str]
        last_name: Col[str]
        full_name: Col[str] = pgd.generated(mode=pgd.enums.GeneratedMode.VIRTUAL)
        species_type_id: Col[Species] = pgd.col(default=Species.SAVANNA)
        phone_e164: Col[str | None] = pgd.col(default=None, index=True)
        country: Col[Country | None] = pgd.col(default=None)
        birth_date: Col[date | None] = pgd.col(default=None)
        loyalty_tier_type_id: Col[LoyaltyTier] = pgd.col(default=LoyaltyTier.CALF)
        peanut_points: Col[int] = pgd.col(default=0)
        reinforced_floor: Col[bool] = pgd.col(default=False)
        extra_peanuts: Col[bool] = pgd.col(default=False)
        mud_bath_access: Col[bool] = pgd.col(default=False)
        pillow: Col[str | None] = pgd.col(default=None)
        marketing_opt_in: Col[bool] = pgd.col(default=False)
        created_at: Col[datetime] = pgd.created_at()

        @classmethod
        def __generated__(cls) -> tuple[pgd.Generated, ...]:
            return (pgd.Generated(cls.full_name, cls.first_name.concat(" ").concat(cls.last_name)),)

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (
                pgd.Index(cls.last_name, cls.guest_id),
                pgd.Index(
                    pgd.Index.col(pgd.func("lower", cls.last_name), opclass="gin_trgm_ops"),
                    using=pgd.enums.IndexMethod.GIN,
                ),
            )


class Step5:
    class Guest(
        pgd.Table, schema="desk", comment="Registered elephant guests across all dormitories."
    ):
        guest_id: Col[int] = pgd.pk()
        public_id: Col[UUID] = pgd.public_id()
        email: Col[Email] = pgd.col(
            unique=True, comment="Primary contact email for booking confirmations."
        )
        first_name: Col[str]
        last_name: Col[str]
        full_name: Col[str] = pgd.generated(mode=pgd.enums.GeneratedMode.VIRTUAL)
        species_type_id: Col[Species] = pgd.col(default=Species.SAVANNA)
        phone_e164: Col[str] = pgd.col(index=True)
        country: Col[Country | None] = pgd.col(default=None)
        birth_date: Col[date | None] = pgd.col(default=None)
        loyalty_tier_type_id: Col[LoyaltyTier] = pgd.col(default=LoyaltyTier.CALF)
        peanut_points: Col[int] = pgd.col(default=0)
        reinforced_floor: Col[bool] = pgd.col(default=False)
        extra_peanuts: Col[bool] = pgd.col(default=False)
        mud_bath_access: Col[bool] = pgd.col(default=False)
        pillow: Col[str | None] = pgd.col(default=None)
        marketing_opt_in: Col[bool] = pgd.col(default=False)
        created_at: Col[datetime] = pgd.created_at()

        @classmethod
        def __generated__(cls) -> tuple[pgd.Generated, ...]:
            return (pgd.Generated(cls.full_name, cls.first_name.concat(" ").concat(cls.last_name)),)

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (
                pgd.Index(cls.last_name, cls.guest_id),
                pgd.Index(
                    pgd.Index.col(pgd.func("lower", cls.last_name), opclass="gin_trgm_ops"),
                    using=pgd.enums.IndexMethod.GIN,
                ),
                pgd.Check(pgd.func("length", cls.phone_e164, returns=int) > 0),
            )

    class Booking(pgd.Table, schema="desk"):
        booking_id: Col[int] = pgd.pk()
        dormitory_id: Col[int] = pgd.fk(Dormitory, on_delete=pgd.enums.OnDelete.CASCADE)
        primary_guest_id: Col[int] = pgd.fk(Guest, on_delete=pgd.enums.OnDelete.RESTRICT)
        booking_status_type_id: Col[BookingStatus] = pgd.col(default=BookingStatus.CONFIRMED)
        booking_channel_type_id: Col[BookingChannel] = pgd.col(default=BookingChannel.DIRECT)
        stay: Col[Range[date]]
        reference_code: Col[str] = pgd.col(unique=True)
        confirmation_note: Col[str | None] = pgd.col(default=None)
        created_at: Col[datetime] = pgd.created_at()
        updated_at: Col[datetime] = pgd.updated_at()


class Step6:
    class RoomCategoryType(pgd.TypeTable, schema="core"):
        BUNK = 1
        POD = 2
        PRIVATE = 3
        PENTHOUSE = 4
        SUITE = 5


RENOVATION_STEPS: tuple[RenovationStep, ...] = (
    RenovationStep(
        chapter=1,
        slug="mig_blueprints_and_sync",
        replacements=(Step1.Dormitory,),
        expected_op_kinds=("AddColumn", "AlterColumnType", "SetColumnDefault"),
    ),
    RenovationStep(
        chapter=2,
        slug="mig_online_ddl_and_hazards",
        replacements=(Step2.Room,),
        expected_op_kinds=("AddCheck", "AddColumn", "AddUnique"),
    ),
    RenovationStep(
        chapter=3,
        slug="mig_versioned_migrations",
        replacements=(Step3.Guest,),
        expected_op_kinds=("AddColumn", "DropColumn"),
    ),
    RenovationStep(
        chapter=4,
        slug="mig_backfills_expand_contract",
        replacements=(Step4.Guest,),
        expected_op_kinds=("AddColumn", "CreateIndex", "DropColumn"),
    ),
    RenovationStep(
        chapter=5,
        slug="mig_locks_pgbouncer_recovery",
        replacements=(Step5.Guest, Step5.Booking),
        expected_op_kinds=("AddCheck", "AddColumn", "SetNotNull"),
    ),
    RenovationStep(
        chapter=6,
        slug="mig_advanced_pg_evolution",
        replacements=(Step6.RoomCategoryType,),
        expected_op_kinds=("SyncTypeTable",),
    ),
)


def renovated_tables(upto: int) -> tuple[pgd.AnyTable, ...]:
    """Return the canonical schema with all Renovation chapters ``<= upto`` applied."""
    tables: tuple[pgd.AnyTable, ...] = ALL_TABLES
    for step in RENOVATION_STEPS:
        if step.chapter <= upto:
            tables = replace_tables(tables, *step.replacements)
    return tables


RENOVATED_TABLES: tuple[pgd.AnyTable, ...] = renovated_tables(8)
