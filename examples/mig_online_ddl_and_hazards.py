# Online DDL choreography, lock modes, safe widenings, and hazard guards on canonical Room.

import asyncio
from datetime import date
from decimal import Decimal
from typing import Annotated
from uuid import UUID

import pgdorm as pg
import pgdorm.migrate as pgm
from _variants import replace_tables
from schema import (
    DATABASE_URL,
    Dormitory,
    Region,
    Room,
    RoomCategory,
    RoomCategoryType,
)

SCHEMA = "ex_mig_online_ddl_and_hazards"

BASE_TABLES: tuple[pg.AnyTable, ...] = (Region, RoomCategoryType, Dormitory, Room)


class OnlineHardened:
    class Room(pg.Table, schema="ops"):
        room_id: pg.Col[int] = pg.pk()
        dormitory_id: pg.Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
        number: pg.Col[str]
        floor: pg.Col[pg.Int2]
        room_category_type_id: pg.Col[RoomCategory]
        max_weight_kg: pg.Col[pg.Int4] = pg.col(default=6_000)
        max_guests: pg.Col[pg.Int2]
        amenities: pg.Col[list[str]] = pg.col(default_factory=list)
        out_of_service: pg.Col[bool] = pg.col(default=False)
        heavy_duty: pg.Col[bool] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.Check(cls.max_weight_kg >= 500),
                pg.Check(cls.max_guests.between(1, 8)),
                pg.Check(cls.floor >= 0),
                pg.Unique(cls.dormitory_id, cls.number),
                pg.Unique(cls.dormitory_id, cls.floor, cls.number),
                pg.Index(
                    cls.dormitory_id, cls.room_category_type_id, where=cls.out_of_service.is_false()
                ),
            )

        @classmethod
        def __generated__(cls) -> tuple[pg.Generated, ...]:
            return (pg.Generated(cls.heavy_duty, cls.max_weight_kg >= 6000),)


class RewriteBlocked:
    class Room(pg.Table, schema="ops"):
        room_id: pg.Col[int] = pg.pk()
        dormitory_id: pg.Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
        number: pg.Col[str]
        floor: pg.Col[pg.Int2]
        room_category_type_id: pg.Col[RoomCategory]
        max_weight_kg: pg.Col[pg.Int4] = pg.col(default=6_000)
        max_guests: pg.Col[pg.Int2]
        amenities: pg.Col[list[str]] = pg.col(default_factory=list)
        out_of_service: pg.Col[bool] = pg.col(default=False)
        heavy_duty: pg.Col[bool] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)
        trace_id: pg.Col[UUID] = pg.col(default=pg.uuidv7())
        stored_load_t: pg.Col[Annotated[Decimal, pg.Numeric(10, 2)]] = pg.generated(
            mode=pg.enums.GeneratedMode.STORED
        )

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.Check(cls.max_weight_kg >= 500),
                pg.Check(cls.max_guests.between(1, 8)),
                pg.Check(cls.floor >= 0),
                pg.Unique(cls.dormitory_id, cls.number),
                pg.Unique(cls.dormitory_id, cls.floor, cls.number),
                pg.Index(
                    cls.dormitory_id, cls.room_category_type_id, where=cls.out_of_service.is_false()
                ),
            )

        @classmethod
        def __generated__(cls) -> tuple[pg.Generated, ...]:
            return (
                pg.Generated(cls.heavy_duty, cls.max_weight_kg >= 6000),
                pg.Generated(cls.stored_load_t, cls.max_weight_kg * Decimal("0.001")),
            )


class DropOutOfService:
    class Room(pg.Table, schema="ops"):
        room_id: pg.Col[int] = pg.pk()
        dormitory_id: pg.Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
        number: pg.Col[str]
        floor: pg.Col[pg.Int2]
        room_category_type_id: pg.Col[RoomCategory]
        max_weight_kg: pg.Col[pg.Int4] = pg.col(default=6_000)
        max_guests: pg.Col[pg.Int2]
        amenities: pg.Col[list[str]] = pg.col(default_factory=list)
        heavy_duty: pg.Col[bool] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.Check(cls.max_weight_kg >= 500),
                pg.Check(cls.max_guests.between(1, 8)),
                pg.Check(cls.floor >= 0),
                pg.Unique(cls.dormitory_id, cls.number),
                pg.Unique(cls.dormitory_id, cls.floor, cls.number),
                pg.Index(cls.dormitory_id, cls.room_category_type_id),
            )

        @classmethod
        def __generated__(cls) -> tuple[pg.Generated, ...]:
            return (pg.Generated(cls.heavy_duty, cls.max_weight_kg >= 6000),)


ONLINE_TABLES = replace_tables(BASE_TABLES, OnlineHardened.Room)
REWRITE_TABLES = replace_tables(BASE_TABLES, RewriteBlocked.Room)
DROP_TABLES = replace_tables(BASE_TABLES, DropOutOfService.Room)


async def online_choreography_and_widenings(pool: pg.Pool) -> None:
    await pgm.sync_schema(pool, BASE_TABLES, title="init_rooms")
    (dorm_id,) = await pool.one(
        pg.insert(Dormitory)
        .values(
            Dormitory(
                code="LIS-01",
                name="Tagus House",
                city="Lisbon",
                country="PT",
                timezone="Europe/Lisbon",
                opened_on=date(2024, 5, 1),
            )
        )
        .returning(Dormitory.dormitory_id)
    )
    await pool.execute(
        pg.insert(Room).values(
            Room(
                dormitory_id=dorm_id,
                number="101",
                floor=1,
                room_category_type_id=RoomCategory.PRIVATE,
                max_weight_kg=6_500,
                max_guests=2,
            )
        )
    )

    # Plan online changes: widen VARCHAR(8)->TEXT, add VIRTUAL column, add UNIQUE index
    # CONCURRENTLY, and enforce CHECK (floor >= 0) online via NOT VALID + VALIDATE.
    plan = await pgm.plan_migration(pool, ONLINE_TABLES, title="online_hardening")
    print(f"online hazards: breaking={plan.has_breaking} destructive={plan.has_destructive}")
    # => online hazards: breaking=False destructive=False

    step_summary = [
        (s.op_kind, s.lock_mode.name, s.transactional, s.separate_tx) for s in plan.steps
    ]
    print(f"online step count={len(step_summary)}")
    # => online step count=6
    has_concurrent_uniq = any(
        s.sql and "CREATE UNIQUE INDEX CONCURRENTLY" in s.sql and not s.transactional
        for s in plan.steps
    )
    has_separate_validate = any(
        s.sql and "VALIDATE CONSTRAINT" in s.sql and s.separate_tx for s in plan.steps
    )
    print(
        f"online steps: concurrent_uniq={has_concurrent_uniq} "
        f"separate_validate={has_separate_validate}"
    )
    # => online steps: concurrent_uniq=True separate_validate=True

    await pgm.sync_schema(pool, ONLINE_TABLES, title="online_hardening")
    row = await pool.one(pg.select(OnlineHardened.Room).where(OnlineHardened.Room.number == "101"))
    print(f"preserved row: number={row.number} heavy_duty={row.heavy_duty}")
    # => preserved row: number=101 heavy_duty=True

    # Promote a prebuilt UNIQUE covering index, REINDEX CONCURRENTLY, and PG 19 REPACK.
    await pgm.apply_ddl(
        pool,
        pgm.CreateIndex(
            table="ops.room",
            index=pgm.IndexSnapshot(
                name="uix_room_code_inc",
                columns=("dormitory_id", "number"),
                unique=True,
                include=("floor",),
            ),
        ),
        pgm.AddUnique(
            table="ops.room",
            unique=pgm.UniqueSnapshot(
                name="uq_room_promoted",
                columns=("dormitory_id", "number"),
            ),
            using_index="uix_room_code_inc",
        ),
        pgm.ReindexIndex(name="uq_room_promoted", concurrently=True, schema="ops"),
        schema="ops",
        online=True,
    )
    if pool.server_version_num >= 190_000:
        await pgm.apply_ddl(
            pool,
            pgm.RepackTable(table="ops.room", concurrently=True, analyze=True),
            schema="ops",
            online=True,
        )
    await pgm.apply_ddl(
        pool,
        pgm.DropConstraint(
            table="ops.room",
            name="uq_room_promoted",
            constraint_kind=pgm.enums.ConstraintKind.UNIQUE,
        ),
        schema="ops",
        online=True,
    )
    print(f"online maintenance complete (repack_supported={pool.server_version_num >= 190_000})")
    # => online maintenance complete (repack_supported=True)


async def hazard_guardrails_and_opt_ins(pool: pg.Pool) -> None:
    # Volatile defaults (uuidv7) and STORED generated columns force a full table rewrite.
    try:
        await pgm.sync_schema(pool, REWRITE_TABLES, title="rewrite_blocked")
    except pgm.UnsafeMigrationError as exc:
        codes = ", ".join(sorted(h.code for h in exc.hazards))
        print(f"rewrite hazards: {codes}")
        # => rewrite hazards: stored_generated_column_rewrite, volatile_column_default_rewrite

    # Dropping out_of_service + INT4->INT8 rewrite on max_weight_kg both fail closed.
    try:
        await pgm.sync_schema(pool, DROP_TABLES, title="cleanup_blocked")
    except pgm.UnsafeMigrationError as exc:
        pairs = ", ".join(sorted({f"{h.level.name}:{h.code}" for h in exc.hazards}))
        print(f"drop+rewrite: {pairs}")
        # => drop+rewrite: DESTRUCTIVE:drop_column

    # Once reviewed for a maintenance window, explicit opt-in flags allow execution.
    rec = await pgm.sync_schema(
        pool,
        DROP_TABLES,
        title="drop_legacy_and_widen_int8",
        policy=pgm.MigrationPolicy(allow_breaking=True, allow_destructive=True),
    )
    assert rec is not None
    drift = await pgm.check_drift(pool, tables=DROP_TABLES)
    print(f"opted-in migration={rec.slug} in_sync={drift.in_sync}")
    # => opted-in migration=<UTC_VER>_drop_legacy_and_widen_int8 in_sync=True


async def run(pool: pg.Pool) -> None:
    await online_choreography_and_widenings(pool)
    await hazard_guardrails_and_opt_ins(pool)


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await pgm.ensure_pgdorm_schema(pool)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
