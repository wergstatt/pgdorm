"""Live PostgreSQL tests for atomic, lock-safe, PG-verified `create_partitions()`."""

import asyncio
from datetime import time, timedelta

import psycopg
import pytest

import pgdorm as pgd
from pgdorm.testing import TestDB
from tests.test_support.codecs_ddl_fixtures import (
    PartIntervalRangeTable,
    PartTimeRangeTable,
    ScanPartitionTable,
)


async def test_create_partitions_never_drops_another_sessions_partition_or_rows_live(
    pg_db: TestDB,
) -> None:
    """Concurrent session creating a partition with different bounds never loses partition/rows."""
    await pg_db.create_all(ScanPartitionTable)
    b_created = asyncio.Event()
    a_started = asyncio.Event()

    async def _session_b() -> None:
        async with (
            await pgd.Pool.connect(pg_db.dsn, max_size=1) as pool_b,
            pool_b.transaction() as tx_b,
        ):
            await tx_b.create_partitions(
                ScanPartitionTable,
                [("scan_2026_01", pgd.PartitionBounds.range(10, 20))],
            )
            await tx_b.insert(
                [ScanPartitionTable(day=10 + (i % 10), payload=f"row-{i}") for i in range(1000)]
            )
            b_created.set()
            await a_started.wait()
            await asyncio.sleep(0.05)

    async def _session_a() -> None:
        await b_created.wait()
        async with await pgd.Pool.connect(pg_db.dsn, max_size=1) as pool_a:
            a_started.set()
            with pytest.raises(pgd.errors.SchemaLintError, match="has bounds"):
                await pool_a.create_partitions(
                    ScanPartitionTable,
                    [
                        ("scan_2025_12", pgd.PartitionBounds.range(0, 10)),
                        ("scan_2026_01", pgd.PartitionBounds.range(10, 21)),
                    ],
                )

    await asyncio.gather(_session_b(), _session_a())

    # Session B's partition and all 1,000 rows MUST still exist; Session A's new partition
    # (`scan_2025_12`) MUST have been rolled back cleanly.
    rows = await pg_db.all(pgd.select(ScanPartitionTable))
    assert len(rows) == 1000

    async with await psycopg.AsyncConnection.connect(pg_db.dsn, autocommit=True) as conn:
        cur = await conn.execute(
            "SELECT c.relname FROM pg_catalog.pg_class c "
            "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'ddl_part' AND c.relname IN ('scan_2025_12', 'scan_2026_01') "
            "ORDER BY c.relname"
        )
        present = [r[0] for r in await cur.fetchall()]
    assert present == ["scan_2026_01"]


async def test_concurrent_workers_creating_same_partition_succeed_without_errors_live(
    pg_db: TestDB,
) -> None:
    """Multiple concurrent workers calling `create_partitions` for the same partition all pass."""
    await pg_db.create_all(ScanPartitionTable)
    async with await pgd.Pool.connect(pg_db.dsn, max_size=8, pool_mode=pg_db.pool_mode) as pool:
        for round_idx in range(15):
            lo = round_idx * 10
            hi = lo + 10
            part_name = f"scan_conc_{round_idx}"
            bounds = pgd.PartitionBounds.range(lo, hi)
            results = await asyncio.gather(
                *(
                    pool.create_partitions(ScanPartitionTable, [(part_name, bounds)])
                    for _ in range(4)
                )
            )
            assert all(len(r) == 1 for r in results)


async def test_time_and_interval_partition_keys_verify_via_postgres_live(pg_db: TestDB) -> None:
    """`time` and `interval` partition keys succeed with `if_not_exists=True` and catch drift."""
    await pg_db.create_all(PartTimeRangeTable, PartIntervalRangeTable)

    # `time` key: '01:00' normalizes to '01:00:00' in PostgreSQL.
    await pg_db.create_partitions(
        PartTimeRangeTable,
        [("part_time_01", pgd.PartitionBounds.range("01:00", "02:00"))],
    )
    await pg_db.insert(PartTimeRangeTable(slot_time=time(1, 30, 0)))
    # Equivalent literals both pass idempotently.
    await pg_db.create_partitions(
        PartTimeRangeTable,
        [("part_time_01", pgd.PartitionBounds.range("01:00", "02:00"))],
    )
    await pg_db.create_partitions(
        PartTimeRangeTable,
        [("part_time_01", pgd.PartitionBounds.range("01:00:00", "02:00:00"))],
    )
    # Different bounds raise SchemaLintError without dropping the existing partition or its rows.
    with pytest.raises(pgd.errors.SchemaLintError, match="has bounds"):
        await pg_db.create_partitions(
            PartTimeRangeTable,
            [("part_time_01", pgd.PartitionBounds.range("01:00", "03:00"))],
        )
    assert [r.slot_time for r in await pg_db.all(pgd.select(PartTimeRangeTable))] == [
        time(1, 30, 0)
    ]

    # `interval` key: '1 hour' normalizes to '01:00:00' in PostgreSQL.
    await pg_db.create_partitions(
        PartIntervalRangeTable,
        [("part_iv_1h", pgd.PartitionBounds.range("1 hour", "1 day"))],
    )
    await pg_db.insert(PartIntervalRangeTable(duration=timedelta(hours=2)))
    await pg_db.create_partitions(
        PartIntervalRangeTable,
        [("part_iv_1h", pgd.PartitionBounds.range("01:00:00", "1 day"))],
    )
    with pytest.raises(pgd.errors.SchemaLintError, match="has bounds"):
        await pg_db.create_partitions(
            PartIntervalRangeTable,
            [("part_iv_1h", pgd.PartitionBounds.range("1 hour", "2 days"))],
        )
    assert [r.duration for r in await pg_db.all(pgd.select(PartIntervalRangeTable))] == [
        timedelta(hours=2)
    ]

    # Overlapping standalone partition creation translates PG error and rolls back cleanly.
    with pytest.raises(pgd.errors.PostgresError):
        await pg_db.create_partitions(
            PartTimeRangeTable,
            [
                ("part_time_rolled_back", pgd.PartitionBounds.range("04:00", "05:00")),
                ("part_time_overlap", pgd.PartitionBounds.range("01:30", "02:30")),
            ],
        )
    await pg_db.create_partitions(
        PartTimeRangeTable,
        [("part_time_rolled_back", pgd.PartitionBounds.range("06:00", "07:00"))],
    )


async def test_tx_create_partitions_savepoint_rollback_preserves_outer_tx_live(
    pg_db: TestDB,
) -> None:
    """Inside an open transaction, a bounds mismatch rolls back only the savepoint."""
    await pg_db.create_all(ScanPartitionTable)
    await pg_db.create_partitions(
        ScanPartitionTable,
        [("scan_tx_base", pgd.PartitionBounds.range(0, 10))],
    )

    async with pg_db.transaction() as tx:
        await tx.insert(ScanPartitionTable(day=5, payload="keep-me"))
        with pytest.raises(pgd.errors.SchemaLintError, match="has bounds"):
            await tx.create_partitions(
                ScanPartitionTable,
                [
                    ("scan_tx_uncommitted", pgd.PartitionBounds.range(10, 20)),
                    ("scan_tx_base", pgd.PartitionBounds.range(0, 11)),
                ],
            )
        # Outer transaction remains healthy and can still create valid partitions + commit.
        await tx.create_partitions(
            ScanPartitionTable,
            [("scan_tx_valid", pgd.PartitionBounds.range(20, 30))],
        )
        await tx.insert(ScanPartitionTable(day=25, payload="also-keep"))

    rows = await pg_db.all(pgd.select(ScanPartitionTable).order_by(ScanPartitionTable.day))
    assert [(r.day, r.payload) for r in rows] == [(5, "keep-me"), (25, "also-keep")]
    async with await psycopg.AsyncConnection.connect(pg_db.dsn, autocommit=True) as conn:
        cur = await conn.execute(
            "SELECT c.relname FROM pg_catalog.pg_class c "
            "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'ddl_part' AND c.relkind = 'r' AND c.relname LIKE 'scan_tx_%' "
            "ORDER BY c.relname"
        )
        assert [r[0] for r in await cur.fetchall()] == ["scan_tx_base", "scan_tx_valid"]
