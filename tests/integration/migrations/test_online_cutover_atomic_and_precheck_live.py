"""Live PG tests for zero-copy RANGE cutover, atomic migrations, pre-checks, and read_only drift."""

import asyncio
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.testing import TestDB
from tests.test_support.dorm import (
    Dormitory,
    FrontDeskNote,
    Guest,
    GuestReview,
    LoyaltyTierType,
    Region,
    Room,
    RoomCategoryType,
    SpeciesType,
)
from tests.test_support.model_schema_fixtures import (
    ExternalDoc,
    ExternalDocNote,
    PartCaLog,
    PartDefLog,
)

pytestmark = pytest.mark.integration


async def test_zero_copy_range_cutover_under_concurrent_writers_and_destructive_refusal(
    pg_db: TestDB,
) -> None:
    await pg_db.create_all(SpeciesType, LoyaltyTierType, Guest, GuestReview)
    guest = await pg_db.one(
        pgd.insert(Guest)
        .values(
            Guest(
                email="rev@dorm.test",
                first_name="Ada",
                last_name="Tusk",
                species_type_id=SpeciesType.SAVANNA,
                peanut_points=5,
            )
        )
        .returning(Guest)
    )
    base_ts = datetime(2026, 1, 10, 12, 0, tzinfo=UTC)
    cut_ts = datetime(2026, 6, 1, 0, 0, tzinfo=UTC)
    await pg_db.execute(
        pgd.insert(GuestReview).values(
            [
                {
                    "guest_id": guest.guest_id,
                    "title": f"seed-{i}",
                    "body": "body",
                    "score": Decimal("4.5"),
                    "created_at": base_ts + timedelta(hours=i),
                }
                for i in range(25)
            ],
            by_name=True,
        )
    )

    cur_snap = await pgdm.introspect_schema(pg_db, "desk")
    cur_tbl = cur_snap.tables["guest_review"]
    part_tbl = pgdm.TableSnapshot(
        name=cur_tbl.name,
        schema=cur_tbl.schema,
        columns=cur_tbl.columns,
        primary_key_columns=("guest_review_id", "created_at"),
        foreign_keys=cur_tbl.foreign_keys,
        indexes=cur_tbl.indexes,
        partition_by=pgdm.PartitionSnapshot(
            strategy=pgd.enums.PartitionStrategy.RANGE,
            columns=("created_at",),
        ),
    )
    target_snap = pgdm.SchemaSnapshot(
        schema="desk",
        tables={**cur_snap.tables, "guest_review": part_tbl},
    )

    # 1. diff_snapshots refuses destructive repartitioning (allow_destructive=True is not enough)
    with pytest.raises(pgdm.MigrationError, match="plan_range_partition_cutover"):
        pgdm.diff_snapshots(cur_snap, target_snap)

    # 2. Plan & run zero-copy RANGE cutover while a concurrent writer inserts rows!
    prep_mig, swap_mig = pgdm.plan_range_partition_cutover(
        cur_snap,
        target_snap,
        table="guest_review",
        cut_bound=cut_ts,
    )
    assert not prep_mig.atomic
    assert swap_mig.atomic

    writer_pool = await pgd.Pool.connect(pg_db.dsn, max_size=2)
    stop_writing = asyncio.Event()
    written_titles: list[str] = []

    async def _writer() -> None:
        i = 0
        while not stop_writing.is_set():
            title = f"live-{i}"
            i += 1
            try:
                await writer_pool.execute(
                    pgd.insert(GuestReview).values(
                        {
                            "guest_id": guest.guest_id,
                            "title": title,
                            "body": "live",
                            "score": Decimal("5.0"),
                            "created_at": base_ts + timedelta(minutes=i),
                        },
                        by_name=True,
                    )
                )
                written_titles.append(title)
            except pgd.errors.PostgresError:
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.005)

    writer_task = asyncio.create_task(_writer())
    try:
        await asyncio.sleep(0.05)
        await pgdm.upgrade_schema(
            pg_db,
            (prep_mig, swap_mig),
            schema="desk",
            policy=pgdm.MigrationPolicy(schemas=("desk", "core"), allow_breaking=True),
        )
        # Insert a post-cutover row into the default partition too!
        await writer_pool.execute(
            pgd.insert(GuestReview).values(
                {
                    "guest_id": guest.guest_id,
                    "title": "post-cutover",
                    "body": "new",
                    "score": Decimal("5.0"),
                    "created_at": cut_ts + timedelta(days=5),
                },
                by_name=True,
            )
        )
        written_titles.append("post-cutover")
    finally:
        stop_writing.set()
        await writer_task
        await writer_pool.close()

    rows = await pg_db.all(pgd.select(GuestReview))
    ids = [r.guest_review_id for r in rows]
    titles = {r.title for r in rows}
    assert len(ids) == len(set(ids)), "duplicate IDs after zero-copy cutover"
    for i in range(25):
        assert f"seed-{i}" in titles
    for title in written_titles:
        assert title in titles
    after_snap = await pgdm.introspect_schema(pg_db, "desk")
    assert after_snap.tables["guest_review"].partition_by is not None


async def test_partition_key_defaults_and_created_at_partition_roundtrip(pg_db: TestDB) -> None:
    await pg_db.create_all(PartDefLog, PartCaLog)
    await pg_db.create_partitions(PartDefLog, [("part_def_log_def", pgd.PartitionBounds.default())])
    await pg_db.create_partitions(PartCaLog, [("part_ca_log_def", pgd.PartitionBounds.default())])

    d_row = await pg_db.one(
        pgd.insert(PartDefLog).values(PartDefLog(msg="a")).returning(PartDefLog)
    )
    c_row = await pg_db.one(pgd.insert(PartCaLog).values(PartCaLog(msg="b")).returning(PartCaLog))
    assert d_row.at is not None
    assert c_row.created_at is not None

    await pgdm.baseline_schema(pg_db, (PartDefLog, PartCaLog), schema="ops")
    drift = await pgdm.check_drift(pg_db, tables=(PartDefLog, PartCaLog), schema="ops")
    assert drift.in_sync is True


async def test_atomic_migration_rollback_preserves_append_only_trigger_and_logs_failed(
    pg_db: TestDB,
) -> None:
    await pg_db.create_all(RoomCategoryType, Region, Dormitory, Room, FrontDeskNote)
    reg = await pg_db.one(
        pgd.insert(Region).values(Region(code="EU", name="Europe")).returning(Region)
    )
    dorm = await pg_db.one(
        pgd.insert(Dormitory)
        .values(
            Dormitory(
                region_id=reg.region_id,
                code="LIS",
                name="Lisbon",
                city="Lisbon",
                country="PT",
                timezone="Europe/Lisbon",
                opened_on=date(2020, 1, 1),
                city_tax=Decimal("1.00"),
            )
        )
        .returning(Dormitory)
    )
    note = await pg_db.one(
        pgd.insert(FrontDeskNote)
        .values(FrontDeskNote(dormitory_id=dorm.dormitory_id, message="immutable"))
        .returning(FrontDeskNote)
    )
    await pgdm.apply_ddl(pg_db, pgdm.SetAppendOnly(table=FrontDeskNote, enabled=True), schema="ops")

    should_fail = True

    async def _rewrite(tx: pgd.Transaction) -> None:
        await tx.execute(
            pgd.update(FrontDeskNote)
            .set(message="rewritten")
            .where(FrontDeskNote.front_desk_note_id == note.front_desk_note_id)
        )
        if should_fail:
            raise RuntimeError("boom mid-rewrite")

    mig = pgdm.Migration(
        version="20260701_aaaaaa",
        title="atomic_rewrite",
        atomic=True,
        ops=(
            pgdm.SetAppendOnly(table=FrontDeskNote, enabled=False),
            pgdm.RunPython(name="rewrite", fn=_rewrite),
            pgdm.SetAppendOnly(table=FrontDeskNote, enabled=True),
        ),
    )

    with pytest.raises(RuntimeError, match="boom mid-rewrite"):
        await pgdm.upgrade_schema(
            pg_db,
            (mig,),
            schema="ops",
            policy=pgdm.MigrationPolicy(schemas=("ops", "core"), allow_breaking=True),
        )

    # Append-only trigger MUST still be active after rollback!
    with pytest.raises(pgd.errors.PostgresError):
        await pg_db.execute(
            pgd.update(FrontDeskNote)
            .set(message="tampered")
            .where(FrontDeskNote.front_desk_note_id == note.front_desk_note_id)
        )

    # Ledger records the FAILED attempt despite the rolled-back atomic transaction!
    hist = await pgdm.migration_history(pg_db, schema="ops")
    assert any(
        r.version == mig.version
        and r.migration_status_type_id == int(pgdm.enums.MigrationStatusEnum.FAILED)
        for r in hist
    )

    # Fixing the Python step and running again succeeds cleanly!
    should_fail = False
    applied = await pgdm.upgrade_schema(
        pg_db,
        (mig,),
        schema="ops",
        policy=pgdm.MigrationPolicy(schemas=("ops", "core"), allow_breaking=True),
    )
    assert [r.version for r in applied] == [mig.version]
    refreshed = await pg_db.get(FrontDeskNote, note.front_desk_note_id)
    assert refreshed is not None
    assert refreshed.message == "rewritten"


async def test_constraint_precheck_and_cleanup_keeps_old_rows_updatable(pg_db: TestDB) -> None:
    await pg_db.create_all(RoomCategoryType, Region, Dormitory, Room, FrontDeskNote)
    reg = await pg_db.one(
        pgd.insert(Region).values(Region(code="EU", name="Europe")).returning(Region)
    )
    dorm = await pg_db.one(
        pgd.insert(Dormitory)
        .values(
            Dormitory(
                region_id=reg.region_id,
                code="LIS",
                name="Lisbon",
                city="Lisbon",
                country="PT",
                timezone="Europe/Lisbon",
                opened_on=date(2020, 1, 1),
                city_tax=Decimal("1.00"),
            )
        )
        .returning(Dormitory)
    )
    room = await pg_db.one(
        pgd.insert(Room)
        .values(
            Room(
                dormitory_id=dorm.dormitory_id,
                number="101",
                floor=1,
                room_category_type_id=RoomCategoryType.POD,
                max_guests=2,
            )
        )
        .returning(Room)
    )
    note = await pg_db.one(
        pgd.insert(FrontDeskNote)
        .values(FrontDeskNote(dormitory_id=dorm.dormitory_id, room_id=None, message="bad"))
        .returning(FrontDeskNote)
    )

    # 1. NOT NULL fails on old NULL row; old row remains updatable on unrelated `message` column!
    m_nn = pgdm.Migration(
        version="20260702_aaaaaa",
        title="require_room_id",
        ops=(pgdm.SetNotNull(table=FrontDeskNote, column="room_id"),),
    )
    with pytest.raises(pgdm.MigrationError, match=r"(?i)backfill"):
        await pgdm.upgrade_schema(
            pg_db, (m_nn,), schema="ops", policy=pgdm.MigrationPolicy(schemas=("ops", "core"))
        )
    # Updating unrelated column still works (no lingering NOT VALID constraint!)
    await pg_db.execute(
        pgd.update(FrontDeskNote)
        .set(message="still-updatable")
        .where(FrontDeskNote.front_desk_note_id == note.front_desk_note_id)
    )

    # 2. CHECK fails on old violating row; old row remains updatable; backfill then succeeds!
    m_ck = pgdm.Migration(
        version="20260702_aaaaab",
        title="check_msg_len",
        ops=(
            pgdm.AddCheck(
                table=FrontDeskNote,
                check=pgdm.CheckSnapshot(name="ck_note_msg_prefix", expr_sql="message LIKE 'ok:%'"),
            ),
        ),
    )
    with pytest.raises(pgdm.MigrationError, match=r"(?i)backfill"):
        await pgdm.upgrade_schema(
            pg_db, (m_ck,), schema="ops", policy=pgdm.MigrationPolicy(schemas=("ops", "core"))
        )
    await pg_db.execute(
        pgd.update(FrontDeskNote)
        .set(message="still-updatable-2")
        .where(FrontDeskNote.front_desk_note_id == note.front_desk_note_id)
    )

    # Backfill both columns and re-run both migrations -> both succeed!
    await pg_db.execute(
        pgd.update(FrontDeskNote)
        .set(room_id=room.room_id, message="ok:backfilled")
        .where(FrontDeskNote.front_desk_note_id == note.front_desk_note_id)
    )
    applied = await pgdm.upgrade_schema(
        pg_db,
        (m_nn, m_ck),
        schema="ops",
        policy=pgdm.MigrationPolicy(schemas=("ops", "core")),
    )
    assert [r.version for r in applied] == [m_nn.version, m_ck.version]


async def test_read_only_table_excluded_from_live_drift_and_plans(pg_db: TestDB) -> None:
    await pg_db.create_all(ExternalDocNote)
    # Create the external read_only table + an undeclared extra table in `ext` schema.
    ext_doc_tbl = pgdm.TableSnapshot(
        name="external_doc",
        schema="ext",
        columns=(
            pgdm.ColumnSnapshot(
                name="external_doc_id", pg_type="bigint", nullable=False, primary_key=True
            ),
            pgdm.ColumnSnapshot(name="_version", pg_type="bigint", nullable=False),
        ),
        primary_key_columns=("external_doc_id",),
    )
    extra_tbl = pgdm.TableSnapshot(
        name="rogue_table",
        schema="ext",
        columns=(
            pgdm.ColumnSnapshot(
                name="rogue_table_id", pg_type="bigint", nullable=False, primary_key=True
            ),
        ),
        primary_key_columns=("rogue_table_id",),
    )
    await pgdm.apply_ddl(
        pg_db, pgdm.CreateTable(table=ext_doc_tbl), pgdm.CreateTable(table=extra_tbl), schema="ext"
    )

    plan = await pgdm.plan_migration(
        pg_db,
        (ExternalDoc, ExternalDocNote),
        schema="ext",
        policy=pgdm.MigrationPolicy(schemas=("ext",), allow_destructive=True),
    )
    dropped = [op.table for op in plan.ops if isinstance(op, pgdm.DropTable)]
    assert "external_doc" not in dropped
    assert "rogue_table" in dropped

    drift = await pgdm.check_drift(pg_db, tables=(ExternalDoc, ExternalDocNote), schema="ext")
    assert drift.in_sync is False
    all_items = [*drift.items, *drift.pending]
    assert not any("external_doc" in str(i) for i in all_items)
    assert any("rogue_table" in str(i) for i in all_items)
