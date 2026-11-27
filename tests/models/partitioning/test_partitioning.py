from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

import pgdorm as pg
from pgdorm.testing import (
    PgContainerInfo,
    SpecRecord,
    TestDB,
    render_scenario_readme,
    write_or_check_readme,
)
from tests.models.partitioning.schema import MetricEvent


async def test_declarative_range_partitioning_and_pg18_partition_pruning(
    pg_db: TestDB,
    pg_snapshot: Any,
    pg_info: PgContainerInfo,
    request: pytest.FixtureRequest,
) -> None:
    await pg_db.create_all(MetricEvent)
    await pg_db.create_partition(
        MetricEvent,
        name="metric_event_2026_01",
        for_values="FROM ('2026-01-01 00:00:00+00') TO ('2026-02-01 00:00:00+00')",
    )
    await pg_db.create_partition(
        MetricEvent,
        name="metric_event_2026_02",
        for_values="FROM ('2026-02-01 00:00:00+00') TO ('2026-03-01 00:00:00+00')",
    )

    await pg_db.all(
        pg.insert_many(
            MetricEvent,
            [
                MetricEvent(
                    occurred_at=datetime(2026, 1, 15, 12, 0, tzinfo=UTC),
                    service="api",
                    latency_ms=14,
                ),
                MetricEvent(
                    occurred_at=datetime(2026, 2, 10, 9, 30, tzinfo=UTC),
                    service="api",
                    latency_ms=22,
                ),
            ],
        ).returning(MetricEvent)
    )

    q_jan = (
        pg.select(MetricEvent)
        .where(
            (MetricEvent.occurred_at >= datetime(2026, 1, 1, 0, 0, tzinfo=UTC))
            & (MetricEvent.occurred_at < datetime(2026, 2, 1, 0, 0, tzinfo=UTC))
        )
        .tag("partitioning.jan_metrics")
    )
    jan_rows = await pg_db.all(q_jan)
    assert jan_rows == pg_snapshot(name="jan_partition_rows")

    # Verify live PostgreSQL 18 partition pruning: ONLY `metric_event_2026_01` appears in EXPLAIN!
    plan_jan = await pg_db.explain(q_jan, disable_seqscan=True)
    plan_jan.assert_no_seq_scan()
    assert "metric_event_2026_01" in plan_jan.raw_json
    assert "metric_event_2026_02" not in plan_jan.raw_json

    if pg_info.major_version == 18:
        assert plan_jan == pg_snapshot(name="plan_jan_metrics")
        readme_md, schema_svg = render_scenario_readme(
            title="Declarative PostgreSQL Partitioning (`PARTITION BY RANGE`) & Pruning",
            overview=(
                "Declares a `PARTITION BY RANGE (occurred_at)` table, creates monthly child "
                "partitions via `db.create_partition(...)`, and proves PostgreSQL 18 partition "
                "pruning eliminates untouched months directly in `EXPLAIN (FORMAT JSON)`."
            ),
            tables=[MetricEvent],
            records=[
                SpecRecord(
                    test_name="jan_metrics (prunes Feb)",
                    sql=plan_jan.sql,
                    rtts=1,
                    plan_summary=plan_jan.summary(),
                )
            ],
            test_file="test_partitioning.py",
        )
        write_or_check_readme(
            Path(__file__).with_name("README.md"),
            readme_md,
            svg_content=schema_svg,
            update=bool(request.config.getoption("--update-readmes")),
            check=bool(request.config.getoption("--check-readmes")),
        )


async def test_list_hash_partitioning_and_temporal_unique(pg_db: TestDB) -> None:
    class RegionEvent(
        pg.Table,
        name="region_event",
        partition_by=pg.PartitionBy.list("region"),
    ):
        region_event_id: pg.Col[int] = pg.pk(default=pg.identity())
        region: pg.Col[str] = pg.pk()
        payload: pg.Col[str] = pg.col()

    class ShardedEvent(
        pg.Table,
        name="sharded_event",
        partition_by=pg.PartitionBy.hash("shard_key"),
    ):
        sharded_event_id: pg.Col[int] = pg.pk(default=pg.identity())
        shard_key: pg.Col[int] = pg.pk()
        label: pg.Col[str] = pg.col()

    class SlotReservation(pg.Table, name="slot_reservation"):
        slot_reservation_id: pg.Col[int] = pg.pk(default=pg.identity())
        resource_id: pg.Col[int] = pg.col()
        span: pg.Col[pg.Range[int]] = pg.col()
        __constraints__ = (pg.TemporalUnique(resource_id, span, name="uq_slot_no_overlap"),)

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
