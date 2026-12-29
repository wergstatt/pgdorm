"""Live PostgreSQL tests for timestamp/timestamptz OID drift and timezone-invariant filters."""

from datetime import UTC, datetime

import pytest

import pgdorm as pgd
from pgdorm.testing import TestDB
from tests.test_support.codecs_ddl_fixtures import (
    AwareEventAsTimestamp,
    AwareEventTable,
    NaiveEventAsTimestamptz,
    NaiveEventTable,
)


async def test_timestamp_and_timestamptz_oid_drift_both_directions_live(pg_db: TestDB) -> None:
    """`Col[datetime]` on `timestamp` and `Col[Timestamp]` on `timestamptz` both fail loudly."""
    await pg_db.create_all(NaiveEventTable, AwareEventTable)
    await pg_db.insert(NaiveEventTable(ts=datetime(2024, 6, 1, 12, 0, 0)))
    await pg_db.insert(AwareEventTable(ts=datetime(2024, 6, 1, 12, 0, 0, tzinfo=UTC)))

    # Direction 1: Col[datetime] (timestamptz) declared over a timestamp column
    with pytest.raises(ValueError, match=r"Schema drift.*pgd\.types\.Timestamp"):
        await pg_db.all(pgd.select(NaiveEventAsTimestamptz))

    # Direction 2: Col[pgd.types.Timestamp] declared over a timestamptz column
    with pytest.raises(ValueError, match=r"Schema drift.*pgd\.types\.Timestamp"):
        await pg_db.all(pgd.select(AwareEventAsTimestamp))


async def test_timestamp_and_timestamptz_filters_are_server_timezone_invariant_live(
    pg_db: TestDB,
) -> None:
    """Time filters on both `Timestamp` and `datetime` return identical rows across server TZs."""
    await pg_db.create_all(NaiveEventTable, AwareEventTable)
    await pg_db.insert(NaiveEventTable(ts=datetime(2024, 6, 1, 12, 0, 0)))
    await pg_db.insert(AwareEventTable(ts=datetime(2024, 6, 1, 12, 0, 0, tzinfo=UTC)))

    naive_q = pgd.select(NaiveEventTable).where(NaiveEventTable.ts > datetime(2024, 6, 1, 11, 0, 0))
    aware_q = pgd.select(AwareEventTable).where(
        AwareEventTable.ts > datetime(2024, 6, 1, 11, 0, 0, tzinfo=UTC)
    )

    naive_results: dict[str, list[datetime]] = {}
    aware_results: dict[str, list[datetime]] = {}
    for tz in ("UTC", "Europe/Berlin"):
        async with pg_db.transaction(pgd.TxOptions(local_settings={"TimeZone": tz})) as tx:
            naive_rows = await tx.all(naive_q)
            aware_rows = await tx.all(aware_q)
            naive_results[tz] = [r.ts for r in naive_rows]
            aware_results[tz] = [r.ts for r in aware_rows]

    assert naive_results["UTC"] == [datetime(2024, 6, 1, 12, 0, 0)]
    assert naive_results["Europe/Berlin"] == naive_results["UTC"]
    assert aware_results["UTC"] == [datetime(2024, 6, 1, 12, 0, 0, tzinfo=UTC)]
    assert aware_results["Europe/Berlin"] == aware_results["UTC"]
