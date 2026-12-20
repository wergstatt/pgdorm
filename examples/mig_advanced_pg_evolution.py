# Advanced PG evolution: SyncTypeTable, self-FK, RLS policies, partitions & extensions.

import asyncio
from datetime import UTC, datetime
from typing import Annotated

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

BASE_TABLES: tuple[pg.AnyTable, ...] = (
    SpeciesType,
    RoomCategoryType,
    Region,
    Dormitory,
    Room,
    FrontDeskNote,
    DoorEvent,
)


class EvolvedCategories:
    class RoomCategoryType(pg.TypeTable, schema="core"):
        BUNK = 1
        POD = 2
        PRIVATE = 3
        PENTHOUSE = 4
        SUITE = 5


class EvolvedRls:
    class FrontDeskNote(pg.Table, schema="ops", optimistic_lock=True):
        front_desk_note_id: pg.Col[int] = pg.pk()
        dormitory_id: pg.Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
        room_id: pg.Col[int | None] = pg.fk(
            Room, on_delete=pg.enums.OnDelete.SET_NULL, default=None
        )
        message: pg.Col[str]

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (pg.Index(cls.dormitory_id, cls.room_id),)

        @classmethod
        def __policies__(cls) -> tuple[pg.Policy, ...]:
            return (
                pg.Policy(
                    name="front_desk_note_dorm_iso",
                    using=(
                        pg.cast(cls.dormitory_id, "TEXT")
                        == pg.func("current_setting", "app.dormitory_id", True)
                    ),
                ),
            )


EVOLVED_TABLES = replace_tables(BASE_TABLES, EvolvedCategories.RoomCategoryType)
WITH_RATE_TABLES: tuple[pg.AnyTable, ...] = (
    *replace_tables(EVOLVED_TABLES, EvolvedRls.FrontDeskNote),
    Rate,
)

M_RLS = pgm.Migration(
    version="20260601_aaaaaa",
    title="enable_front_desk_note_rls",
    ops=(
        pgm.EnableRls(table=FrontDeskNote, force=True),
        pgm.CreatePolicy(
            table=FrontDeskNote,
            name="front_desk_note_dorm_iso",
            using=(
                pg.cast(FrontDeskNote.dormitory_id, "TEXT")
                == pg.func("current_setting", "app.dormitory_id", True)
            ),
        ),
    ),
)


async def evolve_type_tables_lock_free(pool: pg.Pool) -> None:
    # Initial sync seeds canonical RoomCategoryType + Region (self-FK), FrontDeskNote & DoorEvent.
    await pgm.sync_schema(pool, BASE_TABLES, title="init_estate")

    # Evolve RoomCategoryType in place: add SUITE at LockMode.NONE!
    plan = await pgm.plan_migration(pool, EVOLVED_TABLES, title="evolve_categories")
    locks = [(s.op_kind, s.lock_mode.name) for s in plan.steps]
    print(f"type_table evolution locks: {locks}")
    # => type_table evolution locks: [('sync_type_table', 'NONE')]

    await pgm.sync_schema(pool, EVOLVED_TABLES, title="evolve_categories")
    cats = await pool.all(
        pg.select(EvolvedCategories.RoomCategoryType).order_by(
            EvolvedCategories.RoomCategoryType.pk.asc()
        )
    )
    print(f"synced: {[(c.value, c.code) for c in cats]}")
    # => synced: [(1, 'bunk'), (2, 'pod'), (3, 'private'), (4, 'penthouse'), (5, 'suite')]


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
    applied = await pgm.upgrade_schema(
        pool,
        (M_RLS,),
        schema="ops",
        policy=pgm.MigrationPolicy(schemas=("core", "desk", "ops", "security")),
    )
    note_rel = await pool.read_only().one(
        pg.select(pgm.PgClass)
        .join(pgm.PgNamespace)
        .where((pgm.PgNamespace.nspname == "ops") & (pgm.PgClass.relname == "front_desk_note"))
    )
    live = await pgm.introspect_schema(pool, "security")
    ops_live = await pgm.introspect_schema(pool, "ops")
    note_policies = ops_live.tables["front_desk_note"].policies
    assert note_policies and isinstance(note_policies[0], pgm.PolicySnapshot)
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
    applied = await pgm.upgrade_schema(
        pool,
        (M_RLS, m_ext),
        schema="ops",
        policy=pgm.MigrationPolicy(schemas=("core", "desk", "ops", "security")),
    )
    print(f"explicit extension applied={[r.slug for r in applied]}")
    # => explicit extension applied=['<UTC_VER>_install_pg_trgm']

    # 2. Automatic inference: adding canonical Rate (TemporalUnique) infers `btree_gist`.
    plan = await pgm.plan_migration(pool, WITH_RATE_TABLES, title="add_rates")
    op_kinds = [s.op_kind for s in plan.steps]
    print(f"temporal table plan ops={op_kinds}")
    # => temporal table plan ops=['create_schema', 'create_table', 'create_table', 'create_table']
    m_rates = pgm.Migration(version=plan.version, title=plan.title, ops=plan.ops)
    await pgm.upgrade_schema(
        pool,
        (M_RLS, m_ext, m_rates),
        tables=WITH_RATE_TABLES,
        schema="ops",
        policy=pgm.MigrationPolicy(schemas=("core", "desk", "ops", "security")),
    )


def verify_not_enforced_constraint_plan() -> None:
    # Compile constraint, RLS toggle, and typed snapshot DDL statically without a DB round trip.
    dorm_fk = pg.constraint_name(Room, Room.dormitory_id, kind=pg.enums.ConstraintKind.FK)
    audit_table = pgm.TableSnapshot(
        name="audit_log",
        schema="ops",
        columns=(
            pgm.ColumnSnapshot(name="audit_log_id", pg_type="bigint", nullable=False),
            pgm.ColumnSnapshot(name="dormitory_id", pg_type="bigint", nullable=False),
            pgm.ColumnSnapshot(name="code", pg_type="text", nullable=False),
        ),
        primary_key_columns=("audit_log_id",),
        foreign_keys=(
            pgm.FkSnapshot(
                name="fk_audit_dorm",
                columns=("dormitory_id",),
                ref_schema="core",
                ref_table="dormitory",
                ref_columns=("dormitory_id",),
                on_delete="CASCADE",
            ),
        ),
        unique_constraints=(pgm.UniqueSnapshot(name="uq_audit_code", columns=("code",)),),
    )
    plan = pgm.compile_plan(
        (
            pgm.AlterConstraintEnforced(table=Room, name=dorm_fk, enforced=False),
            pgm.AlterConstraintEnforced(table=Room, name=dorm_fk, enforced=True),
            pgm.ForceRls(table=FrontDeskNote),
            pgm.DropPolicy(table=FrontDeskNote, name="front_desk_note_dorm_iso"),
            pgm.DisableRls(table=FrontDeskNote),
            pgm.CreateTable(table=audit_table),
            pgm.DropNotNull(table=Room, column=Room.floor),
            pgm.DropConstraint(
                table=Room, name=dorm_fk, constraint_kind=pgm.enums.ConstraintKind.FK
            ),
            pgm.CreatePartitions(
                table=DoorEvent,
                partitions=(
                    (
                        "door_event_2026_05",
                        pg.PartitionBounds.range(
                            datetime(2026, 5, 1, tzinfo=UTC),
                            datetime(2026, 6, 1, tzinfo=UTC),
                        ),
                    ),
                    pgm.PartitionSpec(name="door_event_default", is_default=True),
                ),
            ),
            pgm.CreateAppendOnlyTrigger(table=DoorEvent, message="door_event rows are immutable"),
            pgm.DropAppendOnlyTrigger(table=DoorEvent),
        ),
        schema="ops",
    )
    assert plan.steps[0].sql == f"ALTER TABLE ops.room\n  ALTER CONSTRAINT {dorm_fk} NOT ENFORCED"
    assert plan.steps[1].sql == f"ALTER TABLE ops.room\n  ALTER CONSTRAINT {dorm_fk} ENFORCED"
    assert [s.op_kind for s in plan.steps[2:]] == [
        "force_rls",
        "drop_policy",
        "disable_rls",
        "disable_rls",
        "create_table",
        "drop_not_null",
        "drop_constraint",
        "create_partitions",
        "create_partitions",
        "create_append_only_trigger",
        "create_append_only_trigger",
        "drop_append_only_trigger",
        "drop_append_only_trigger",
    ]


async def collations_covering_and_opclasses(pool: pg.Pool) -> None:
    # Create an ICU natural-sort collation, covering INCLUDE index, and per-column opclasses.
    await pgm.apply_ddl(
        pool,
        pgm.CreateCollation(
            schema="ops",
            name="room_natural",
            provider=pgm.enums.CollationProvider.ICU,
            locale="und-u-kn-true",
            deterministic=False,
        ),
        schema="ops",
    )

    class RoomLabel(pg.Table, schema="ops"):
        room_label_id: pg.Col[int] = pg.pk()
        code: pg.Col[str]
        label: pg.Col[Annotated[str, pg.Collate("ops.room_natural")]]
        wing: pg.Col[str]

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.Index(
                    pg.Index.col(cls.code, opclass="text_pattern_ops"),
                    cls.label,
                    include=(cls.wing,),
                ),
            )

    await pool.create_all(RoomLabel)
    await pool.execute(
        pg.insert_many(
            RoomLabel,
            [
                {"code": "A10", "label": "Room 10", "wing": "east"},
                {"code": "A2", "label": "Room 2", "wing": "west"},
                {"code": "A1", "label": "Room 1", "wing": "east"},
            ],
            by_name=True,
        )
    )
    ordered = await pool.scalars(
        pg.select(RoomLabel).columns(RoomLabel.label).order_by(RoomLabel.label.asc())
    )
    print(f"natural sort: {ordered}")
    # => natural sort: ['Room 1', 'Room 2', 'Room 10']
    ops_snap = await pgm.introspect_schema(pool, "ops")
    idx = ops_snap.tables["room_label"].indexes[0]
    print(f"index include={idx.include} opclasses={idx.opclasses}")
    # => index include=('wing',) opclasses=('text_pattern_ops', None)
    await pgm.apply_ddl(
        pool,
        pgm.DropTable(table="ops.room_label"),
        pgm.DropCollation(name="room_natural", schema="ops", if_exists=True),
        schema="ops",
    )


async def run(pool: pg.Pool) -> None:
    await evolve_type_tables_lock_free(pool)
    await deferrable_fk_and_rls_migrations(pool)
    await extensions_explicit_and_inferred(pool)
    await collations_covering_and_opclasses(pool)
    verify_not_enforced_constraint_plan()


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
