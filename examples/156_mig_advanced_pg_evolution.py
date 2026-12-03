# Advanced PG evolution: SyncTypeTable, self-FK, RLS policies, partitions & extensions.

import asyncio
from enum import IntEnum

import pgdorm as pg
import pgdorm.migrate as pgm
from _variants import replace_tables
from schema import (
    DATABASE_URL,
    DoorEvent,
    Dormitory,
    FrontDeskNote,
    Rate,
    Region,
    Room,
    RoomCategoryType,
    SpeciesType,
)

SCHEMA = "ex_mig_advanced_pg_evolution"

BASE_TABLES: tuple[type[pg.Table], ...] = (
    SpeciesType,
    RoomCategoryType,
    Region,
    Dormitory,
    Room,
    FrontDeskNote,
    DoorEvent,
)


class RoomCategoryEvolved(IntEnum):
    BUNK = 1
    CAPSULE = 2
    PRIVATE = 3
    PENTHOUSE = 4
    SUITE = 5


class EvolvedCategories:
    class RoomCategoryType(pg.TypeTable, enum=RoomCategoryEvolved):
        room_category_type_id: pg.Col[RoomCategoryEvolved] = pg.pk()


EVOLVED_TABLES = replace_tables(BASE_TABLES, EvolvedCategories.RoomCategoryType)
WITH_RATE_TABLES: tuple[type[pg.Table], ...] = (*EVOLVED_TABLES, Rate)

M_RLS = pgm.Migration(
    version="20260601_aaaaaa",
    title="enable_front_desk_note_rls",
    ops=(
        pgm.enable_rls(FrontDeskNote, force=True),
        pgm.create_policy(
            FrontDeskNote,
            name="front_desk_note_dorm_iso",
            using=pg.cast(FrontDeskNote.dormitory_id, "text", returns=str)
            == pg.func("current_setting", "app.dormitory_id", True, returns=str),
        ),
    ),
)


async def evolve_type_tables_lock_free(pool: pg.Pool) -> None:
    # Initial sync seeds canonical RoomCategoryType + Region (self-FK), FrontDeskNote & DoorEvent.
    await pgm.sync_schema(pool, BASE_TABLES, title="init_estate")

    # Evolve RoomCategoryType in place: rename POD->CAPSULE & add SUITE at LockMode.NONE!
    plan = await pgm.plan_migration(pool, EVOLVED_TABLES, title="evolve_categories")
    locks = [(s.op_kind, s.lock_mode.name) for s in plan.steps]
    print(f"type_table evolution locks: {locks}")
    # => type_table evolution locks: [('sync_type_table', 'NONE')]

    await pgm.sync_schema(pool, EVOLVED_TABLES, title="evolve_categories")
    cats = await pool.all(
        pg.select(EvolvedCategories.RoomCategoryType).order_by(
            EvolvedCategories.RoomCategoryType.room_category_type_id.asc()
        )
    )
    print(f"synced: {[(c.room_category_type_id.value, c.code) for c in cats]}")
    # => synced: [(1, 'bunk'), (2, 'capsule'), (3, 'private'), (4, 'penthouse'), (5, 'suite')]


async def deferrable_fk_and_rls_migrations(pool: pg.Pool) -> None:
    # Canonical Region uses a self-FK (parent_region_id -> region_id) for nested regions.
    (eu_id,) = await pool.one(
        pg.insert(Region).values(Region(code="EU", name="Europe")).returning(Region.region_id)
    )
    await pool.execute(
        pg.insert(Region).values(Region(code="PT", name="Portugal", parent_region_id=eu_id))
    )
    count = await pool.one(pg.select(Region).columns(pg.count()))
    print(f"self-FK regions committed: {count[0]}")
    # => self-FK regions committed: 2

    # Apply EnableRls + CreatePolicy on canonical FrontDeskNote inside a versioned Migration!
    applied = await pgm.upgrade_schema(pool, (M_RLS,))
    (schema_name,) = await pool.one(pg.select_expr(pg.func("current_schema")))
    assert isinstance(schema_name, str)
    note_rel = await pool.read_only().one(
        pg.select(pgm.PgClass)
        .join(pgm.PgNamespace)
        .where(
            (pgm.PgNamespace.nspname == schema_name) & (pgm.PgClass.relname == "front_desk_note")
        )
    )
    live = await pgm.introspect_schema(
        pool, schema_name, type_tables=(EvolvedCategories.RoomCategoryType,)
    )
    door_snap = live.tables["door_event"]
    print(f"rls applied={[r.slug for r in applied]} relrowsecurity={note_rel.relrowsecurity}")
    # => rls applied=['<UTC_VER>_enable_front_desk_note_rls'] relrowsecurity=True
    print(f"partitioned door_event={door_snap.partition_by is not None}")
    # => partitioned door_event=True


async def extensions_explicit_and_inferred(pool: pg.Pool) -> None:
    # 1. Explicit extension op in a versioned migration (e.g. pg_trgm, citext, ltree).
    m_ext = pgm.Migration(
        version="20260602_aaaaaa",
        title="install_pg_trgm",
        ops=(pgm.CreateExtension(name="pg_trgm"),),
    )
    applied = await pgm.upgrade_schema(pool, (M_RLS, m_ext))
    print(f"explicit extension applied={[r.slug for r in applied]}")
    # => explicit extension applied=['<UTC_VER>_install_pg_trgm']

    # 2. Automatic inference: adding canonical Rate (TemporalUnique) infers `btree_gist`.
    plan = await pgm.plan_migration(pool, WITH_RATE_TABLES, title="add_rates")
    op_kinds = [s.op_kind for s in plan.steps]
    print(f"temporal table plan ops={op_kinds}")
    # => temporal table plan ops=['create_table', 'create_table', 'create_table']
    m_rates = pgm.Migration(version=plan.version, title=plan.title, ops=plan.ops)
    await pgm.upgrade_schema(pool, (M_RLS, m_ext, m_rates), tables=WITH_RATE_TABLES)


async def run(pool: pg.Pool) -> None:
    await evolve_type_tables_lock_free(pool)
    await deferrable_fk_and_rls_migrations(pool)
    await extensions_explicit_and_inferred(pool)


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
