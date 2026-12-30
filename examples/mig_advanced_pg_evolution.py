# Advanced PG evolution: SyncTypeTable, self-FK, RLS policies, partitions & extensions.

import asyncio
from datetime import UTC, datetime
from typing import Annotated

import pgdorm as pgd
import pgdorm.migrate as pgdm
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

BASE_TABLES: tuple[pgd.AnyTable, ...] = (
    SpeciesType,
    RoomCategoryType,
    Region,
    Dormitory,
    Room,
    FrontDeskNote,
    DoorEvent,
)


class EvolvedCategories:
    class RoomCategoryType(pgd.TypeTable, schema="core"):
        BUNK = 1
        POD = 2
        PRIVATE = 3
        PENTHOUSE = 4
        SUITE = 5


class EvolvedRls:
    class FrontDeskNote(pgd.Table, schema="ops", optimistic_lock=True):
        front_desk_note_id: pgd.Col[int] = pgd.pk()
        dormitory_id: pgd.Col[int] = pgd.fk(Dormitory, on_delete=pgd.enums.OnDelete.CASCADE)
        room_id: pgd.Col[int | None] = pgd.fk(
            Room, on_delete=pgd.enums.OnDelete.SET_NULL, default=None
        )
        message: pgd.Col[str]

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (pgd.Index(cls.dormitory_id, cls.room_id),)

        @classmethod
        def __policies__(cls) -> tuple[pgd.Policy, ...]:
            return (
                pgd.Policy(
                    name="front_desk_note_dorm_iso",
                    using=(
                        pgd.cast(cls.dormitory_id, str)
                        == pgd.func("current_setting", "app.dormitory_id", True)
                    ),
                ),
            )


EVOLVED_TABLES = replace_tables(BASE_TABLES, EvolvedCategories.RoomCategoryType)
WITH_RATE_TABLES: tuple[pgd.AnyTable, ...] = (
    *replace_tables(EVOLVED_TABLES, EvolvedRls.FrontDeskNote),
    Rate,
)

M_RLS = pgdm.Migration(
    version="20260601_aaaaaa",
    title="enable_front_desk_note_rls",
    ops=(
        pgdm.EnableRls(table=FrontDeskNote, force=True),
        pgdm.CreatePolicy(
            table=FrontDeskNote,
            name="front_desk_note_dorm_iso",
            using=(
                pgd.cast(FrontDeskNote.dormitory_id, str)
                == pgd.func("current_setting", "app.dormitory_id", True)
            ),
        ),
    ),
)


async def evolve_type_tables_lock_free(pool: pgd.Pool) -> None:
    # Initial sync seeds canonical RoomCategoryType + Region (self-FK), FrontDeskNote & DoorEvent.
    await pgdm.sync_schema(pool, BASE_TABLES, title="init_estate")

    # Evolve RoomCategoryType in place: add SUITE at LockMode.NONE!
    plan = await pgdm.plan_migration(pool, EVOLVED_TABLES, title="evolve_categories")
    locks = [(s.op_kind, s.lock_mode.name) for s in plan.steps]
    print(f"type_table evolution locks: {locks}")
    # => type_table evolution locks: [('sync_type_table', 'NONE')]

    await pgdm.sync_schema(pool, EVOLVED_TABLES, title="evolve_categories")
    cats = await pool.all(
        pgd.select(EvolvedCategories.RoomCategoryType).order_by(
            EvolvedCategories.RoomCategoryType.pk.asc()
        )
    )
    print(f"synced: {[(c.value, c.code) for c in cats]}")
    # => synced: [(1, 'bunk'), (2, 'pod'), (3, 'private'), (4, 'penthouse'), (5, 'suite')]


async def deferrable_fk_and_rls_migrations(pool: pgd.Pool) -> None:
    # Canonical Region uses a self-FK (parent_region_id -> region_id) for nested regions.
    (eu_id,) = await pool.one(
        pgd.insert(Region).values(Region(code="EU", name="Europe")).returning(Region.region_id)
    )
    await pool.execute(
        pgd.insert(Region).values(Region(code="PT", name="Portugal", parent_region_id=eu_id))
    )
    count = await pool.one(pgd.select(Region).columns(pgd.fn.count()))
    print(f"self-FK regions committed: {count[0]}")
    # => self-FK regions committed: 2

    # Apply EnableRls + CreatePolicy on canonical FrontDeskNote inside a versioned Migration!
    applied = await pgdm.upgrade_schema(
        pool,
        (M_RLS,),
        schema="ops",
        policy=pgdm.MigrationPolicy(schemas=("core", "desk", "ops", "security")),
    )
    note_rel = await pool.read_only().one(
        pgd.select(pgdm.PgClass)
        .join(pgdm.PgNamespace)
        .where((pgdm.PgNamespace.nspname == "ops") & (pgdm.PgClass.relname == "front_desk_note"))
    )
    live = await pgdm.introspect_schema(pool, "security")
    ops_live = await pgdm.introspect_schema(pool, "ops")
    note_policies = ops_live.tables["front_desk_note"].policies
    assert note_policies and isinstance(note_policies[0], pgdm.PolicySnapshot)
    door_snap = live.tables["door_event"]
    print(f"rls applied={[r.slug for r in applied]} relrowsecurity={note_rel.relrowsecurity}")
    # => rls applied=['<UTC_VER>_enable_front_desk_note_rls'] relrowsecurity=True
    print(f"partitioned door_event={door_snap.partition_by is not None}")
    # => partitioned door_event=True


async def extensions_explicit_and_inferred(pool: pgd.Pool) -> None:
    # 1. Explicit extension op in a versioned migration (e.g. pg_trgm, citext, ltree).
    m_ext = pgdm.Migration(
        version="20260602_aaaaaa",
        title="install_pg_trgm",
        ops=(pgdm.CreateExtension(name="pg_trgm"),),
    )
    applied = await pgdm.upgrade_schema(
        pool,
        (M_RLS, m_ext),
        schema="ops",
        policy=pgdm.MigrationPolicy(schemas=("core", "desk", "ops", "security")),
    )
    print(f"explicit extension applied={[r.slug for r in applied]}")
    # => explicit extension applied=['<UTC_VER>_install_pg_trgm']

    # 2. Automatic inference: adding canonical Rate (TemporalUnique) infers `btree_gist`.
    plan = await pgdm.plan_migration(pool, WITH_RATE_TABLES, title="add_rates")
    op_kinds = [s.op_kind for s in plan.steps]
    print(f"temporal table plan ops={op_kinds}")
    # => temporal table plan ops=['create_schema', 'create_table', 'create_index', 'create_index']
    m_rates = pgdm.Migration(version=plan.version, title=plan.title, ops=plan.ops)
    await pgdm.upgrade_schema(
        pool,
        (M_RLS, m_ext, m_rates),
        tables=WITH_RATE_TABLES,
        schema="ops",
        policy=pgdm.MigrationPolicy(schemas=("core", "desk", "ops", "security")),
    )


def verify_not_enforced_constraint_plan() -> None:
    # Compile constraint, RLS toggle, and typed snapshot DDL statically without a DB round trip.
    dorm_fk = pgd.constraint_name(Room, Room.dormitory_id, kind=pgd.enums.ConstraintKind.FK)
    audit_table = pgdm.TableSnapshot(
        name="audit_log",
        schema="ops",
        columns=(
            pgdm.ColumnSnapshot(name="audit_log_id", pg_type="bigint", nullable=False),
            pgdm.ColumnSnapshot(name="dormitory_id", pg_type="bigint", nullable=False),
            pgdm.ColumnSnapshot(name="code", pg_type="text", nullable=False),
        ),
        primary_key_columns=("audit_log_id",),
        foreign_keys=(
            pgdm.FkSnapshot(
                name="fk_audit_dorm",
                columns=("dormitory_id",),
                ref_schema="core",
                ref_table="dormitory",
                ref_columns=("dormitory_id",),
                on_delete="CASCADE",
            ),
        ),
        unique_constraints=(pgdm.UniqueSnapshot(name="uq_audit_code", columns=("code",)),),
    )
    plan = pgdm.compile_plan(
        (
            pgdm.AlterConstraintEnforced(table=Room, name=dorm_fk, enforced=False),
            pgdm.AlterConstraintEnforced(table=Room, name=dorm_fk, enforced=True),
            pgdm.AlterConstraintDeferrable(
                table=Room,
                name=dorm_fk,
                deferrable=True,
                initially_deferred=True,
            ),
            pgdm.ForceRls(table=FrontDeskNote),
            pgdm.DropPolicy(table=FrontDeskNote, name="front_desk_note_dorm_iso"),
            pgdm.DisableRls(table=FrontDeskNote),
            pgdm.CreateTable(table=audit_table),
            pgdm.DropIdentity(table=audit_table.name, column="audit_log_id"),
            pgdm.SyncIdentitySequence(table=audit_table.name, column="audit_log_id"),
            pgdm.DropNotNull(table=Room, column=Room.floor),
            pgdm.DropConstraint(
                table=Room, name=dorm_fk, constraint_kind=pgdm.enums.ConstraintKind.FK
            ),
            pgdm.CreatePartitions(
                table=DoorEvent,
                partitions=(
                    (
                        "door_event_2026_05",
                        pgd.PartitionBounds.range(
                            datetime(2026, 5, 1, tzinfo=UTC),
                            datetime(2026, 6, 1, tzinfo=UTC),
                        ),
                    ),
                    pgdm.PartitionSpec(name="door_event_default", is_default=True),
                ),
            ),
            pgdm.AttachPartition(
                table=DoorEvent,
                partition="door_event_legacy",
                bounds=pgd.PartitionBounds.range(
                    pgd.PartitionBounds.MINVALUE,
                    datetime(2026, 5, 1, tzinfo=UTC),
                ),
            ),
            pgdm.SetAppendOnly(table=DoorEvent, enabled=True),
            pgdm.SetAppendOnly(table=DoorEvent, enabled=False),
        ),
        schema="ops",
    )
    assert plan.steps[0].sql == f"ALTER TABLE ops.room\n  ALTER CONSTRAINT {dorm_fk} NOT ENFORCED"
    assert plan.steps[1].sql == f"ALTER TABLE ops.room\n  ALTER CONSTRAINT {dorm_fk} ENFORCED"
    assert plan.steps[2].op_kind == "alter_constraint_deferrable"
    assert [s.op_kind for s in plan.steps[3:]] == [
        "force_rls",
        "drop_policy",
        "disable_rls",
        "disable_rls",
        "create_table",
        "drop_identity",
        "sync_identity_sequence",
        "drop_not_null",
        "drop_constraint",
        "create_partitions",
        "create_partitions",
        "attach_partition",
        "set_append_only",
        "set_append_only",
        "set_append_only",
        "set_append_only",
        "set_append_only",
    ]
    # Zero-copy RANGE partitioning cutover helper plans online prep + atomic swap migrations.
    cur_snap = pgdm.SchemaSnapshot(
        schema="ops",
        tables={
            "audit_log": pgdm.TableSnapshot(
                name="audit_log",
                schema="ops",
                columns=(
                    pgdm.ColumnSnapshot(
                        name="audit_log_id",
                        pg_type="bigint",
                        nullable=False,
                        primary_key=True,
                        identity=True,
                    ),
                    pgdm.ColumnSnapshot(
                        name="recorded_at",
                        pg_type="timestamp with time zone",
                        nullable=False,
                    ),
                ),
                primary_key_columns=("audit_log_id",),
            )
        },
    )
    tgt_snap = pgdm.SchemaSnapshot(
        schema="ops",
        tables={
            "audit_log": pgdm.TableSnapshot(
                name="audit_log",
                schema="ops",
                columns=cur_snap.tables["audit_log"].columns,
                primary_key_columns=("audit_log_id", "recorded_at"),
                partition_by=pgdm.PartitionSnapshot(
                    strategy=pgd.enums.PartitionStrategy.RANGE,
                    columns=("recorded_at",),
                ),
            )
        },
    )
    prep_mig, swap_mig = pgdm.plan_range_partition_cutover(
        cur_snap,
        tgt_snap,
        table="audit_log",
        cut_bound=datetime(2026, 5, 1, tzinfo=UTC),
    )
    assert not prep_mig.atomic and swap_mig.atomic


async def collations_covering_and_opclasses(pool: pgd.Pool) -> None:
    # Create an ICU natural-sort collation, covering INCLUDE index, and per-column opclasses.
    await pgdm.apply_ddl(
        pool,
        pgdm.CreateCollation(
            schema="ops",
            name="room_natural",
            provider=pgdm.enums.CollationProvider.ICU,
            locale="und-u-kn-true",
            deterministic=False,
        ),
        schema="ops",
    )

    class RoomLabel(pgd.Table, schema="ops"):
        room_label_id: pgd.Col[int] = pgd.pk()
        code: pgd.Col[str]
        label: pgd.Col[Annotated[str, pgd.types.Collate("ops.room_natural")]]
        wing: pgd.Col[str]

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (
                pgd.Index(
                    pgd.Index.col(cls.code, opclass="text_pattern_ops"),
                    cls.label,
                    include=(cls.wing,),
                ),
            )

    await pool.create_all(RoomLabel)
    await pool.execute(
        pgd.insert(RoomLabel).values(
            [
                {"code": "A10", "label": "Room 10", "wing": "east"},
                {"code": "A2", "label": "Room 2", "wing": "west"},
                {"code": "A1", "label": "Room 1", "wing": "east"},
            ],
            by_name=True,
        )
    )
    ordered = await pool.scalars(
        pgd.select(RoomLabel).columns(RoomLabel.label).order_by(RoomLabel.label.asc())
    )
    print(f"natural sort: {ordered}")
    # => natural sort: ['Room 1', 'Room 2', 'Room 10']
    ops_snap = await pgdm.introspect_schema(pool, "ops")
    idx = ops_snap.tables["room_label"].indexes[0]
    print(f"index include={idx.include} opclasses={idx.opclasses}")
    # => index include=('wing',) opclasses=('text_pattern_ops', None)
    sp_plan = pgdm.compile_plan(
        (pgdm.AlterTableStorageParams(table=Room, set_params=(("fillfactor", "85"),)),),
        schema="ops",
        title="tune_room_fillfactor",
    )
    assert "SET (fillfactor = 85)" in (sp_plan.steps[0].sql or "")
    await pgdm.apply_ddl(
        pool,
        pgdm.DropTable(table="ops.room_label"),
        pgdm.DropCollation(name="room_natural", schema="ops", if_exists=True),
        schema="ops",
    )


async def run(pool: pgd.Pool) -> None:
    await evolve_type_tables_lock_free(pool)
    await deferrable_fk_and_rls_migrations(pool)
    await extensions_explicit_and_inferred(pool)
    await collations_covering_and_opclasses(pool)
    verify_not_enforced_constraint_plan()


async def main() -> None:
    pool = await pgd.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await pgdm.ensure_pgdorm_schema(pool)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
