from datetime import UTC, datetime
from decimal import Decimal

import pytest

import pgdorm as pg
from pgdorm.testing import (
    TestDB,
)
from tests.test_support.dorm import ACT4_TABLES, DoorEvent, Species
from tests.test_support.factories import seed_lisbon


async def test_declarative_range_partitioning_and_pg18_partition_pruning(pg_db: TestDB) -> None:
    await pg_db.create_all(*ACT4_TABLES)
    dorm, rooms, _guests = await seed_lisbon(pg_db)
    await pg_db.create_partition(
        DoorEvent,
        name="door_event_2026_05",
        for_values="FROM ('2026-05-01 00:00:00+00') TO ('2026-06-01 00:00:00+00')",
    )
    await pg_db.create_partition(
        DoorEvent,
        name="door_event_2026_06",
        for_values="FROM ('2026-06-01 00:00:00+00') TO ('2026-07-01 00:00:00+00')",
    )

    def scan(at: datetime, badge: str) -> DoorEvent:
        return DoorEvent(
            scanned_at=at,
            dormitory_id=dorm.dormitory_id,
            room_id=rooms[0].room_id,
            badge_code=badge,
            species_type_id=Species.SAVANNA,
            granted=True,
            weight_kg=5400.0,
            tariff_eur=Decimal("0.00"),
        )

    await pg_db.execute(
        pg.insert_many(
            DoorEvent,
            [
                scan(datetime(2026, 5, 18, 21, 0, tzinfo=UTC), "MAY-1"),
                scan(datetime(2026, 6, 2, 7, 30, tzinfo=UTC), "JUN-1"),
            ],
        )
    )

    q_may = (
        pg.select(DoorEvent)
        .columns(DoorEvent.badge_code)
        .where(
            (DoorEvent.scanned_at >= datetime(2026, 5, 1, tzinfo=UTC))
            & (DoorEvent.scanned_at < datetime(2026, 6, 1, tzinfo=UTC))
        )
        .tag("partitioning.may_scans")
    )
    assert await pg_db.all(q_may) == [("MAY-1",)]

    # Live PostgreSQL 18 partition pruning: ONLY `door_event_2026_05` appears in EXPLAIN!
    plan_may = await pg_db.explain(q_may, disable_seqscan=True)
    plan_may.assert_no_seq_scan()
    assert "door_event_2026_05" in plan_may.raw_json
    assert "door_event_2026_06" not in plan_may.raw_json


async def test_list_hash_partitioning_and_temporal_unique(pg_db: TestDB) -> None:
    class RegionEvent(pg.Table):
        region_event_id: pg.Col[int] = pg.pk(default=pg.identity())
        region: pg.Col[str] = pg.pk()
        payload: pg.Col[str] = pg.col()

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (pg.PartitionBy.list(cls.region),)

    class ShardedEvent(pg.Table):
        sharded_event_id: pg.Col[int] = pg.pk(default=pg.identity())
        shard_key: pg.Col[int] = pg.pk()
        label: pg.Col[str] = pg.col()

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (pg.PartitionBy.hash(cls.shard_key),)

    class SlotReservation(pg.Table):
        slot_reservation_id: pg.Col[int] = pg.pk(default=pg.identity())
        resource_id: pg.Col[int] = pg.col()
        span: pg.Col[pg.Range[int]] = pg.col()

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (pg.TemporalUnique(cls.resource_id, cls.span),)

    await pg_db.create_all(RegionEvent, ShardedEvent, SlotReservation)
    await pg_db.create_partition(RegionEvent, name="region_event_eu", for_values="IN ('eu')")
    await pg_db.create_partition(
        ShardedEvent, name="sharded_event_0", for_values="WITH (MODULUS 1, REMAINDER 0)"
    )

    await pg_db.execute(pg.insert(RegionEvent).values(RegionEvent(region="eu", payload="ok")))
    await pg_db.execute(pg.insert(ShardedEvent).values(ShardedEvent(shard_key=42, label="s0")))
    await pg_db.execute(
        pg.insert(SlotReservation).values(
            SlotReservation(resource_id=1, span=pg.Range(lower=10, upper=20))
        )
    )
    with pytest.raises((pg.UniqueViolationError, pg.ExclusionViolationError)):
        await pg_db.execute(
            pg.insert(SlotReservation).values(
                SlotReservation(resource_id=1, span=pg.Range(lower=15, upper=25))
            )
        )
