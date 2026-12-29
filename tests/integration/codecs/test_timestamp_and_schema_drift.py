"""Live PostgreSQL tests for timestamp/timestamptz OID drift and timezone-invariant filters."""

from datetime import UTC, datetime
from decimal import Decimal

import psycopg
import pytest

import pgdorm as pgd
from pgdorm.testing import TestDB
from tests.test_support.codecs_ddl_fixtures import (
    AwareEventAsTimestamp,
    AwareEventTable,
    DriftLedgerTable,
    DriftLedgerWrongInt,
    DriftLedgerWrongText,
    DriftLedgerWrongTimestamptz,
    NaiveEventAsTimestamptz,
    NaiveEventTable,
)
from tests.test_support.dorm import SpeciesType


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


async def test_verify_schema_reports_column_type_drift_and_matches_read_path_live(
    pg_db: TestDB,
) -> None:
    """Every column type mismatch that fails on read is reported by `verify_schema()` in 1 RTT."""
    await pg_db.create_all(DriftLedgerTable, NaiveEventTable, AwareEventTable)
    await pg_db.insert(
        DriftLedgerTable(
            balance=Decimal("12.50"),
            label="opening",
            created_at=datetime(2024, 6, 1, 12, 0, 0),
        )
    )
    await pg_db.insert(NaiveEventTable(ts=datetime(2024, 6, 1, 12, 0, 0)))
    await pg_db.insert(AwareEventTable(ts=datetime(2024, 6, 1, 12, 0, 0, tzinfo=UTC)))

    # Matching models pass both verify_schema() and live SELECT.
    ok_rep = await pg_db.verify_schema(
        pgd.Registry(DriftLedgerTable, NaiveEventTable, AwareEventTable)
    )
    assert ok_rep.ok is True
    assert ok_rep.issues == ()

    # Every drifted model fails on SELECT AND is reported by verify_schema() + on_connect.
    drifted_models: list[tuple[type[pgd.Table], str]] = [
        (DriftLedgerWrongInt, "balance"),
        (DriftLedgerWrongText, "label"),
        (DriftLedgerWrongTimestamptz, "created_at"),
        (NaiveEventAsTimestamptz, "pgd.types.Timestamp"),
        (AwareEventAsTimestamp, "pgd.types.Timestamp"),
    ]
    for model_cls, expected_fragment in drifted_models:
        with pytest.raises(ValueError, match="Schema drift") as read_exc:
            await pg_db.all(pgd.select(model_cls))
        assert expected_fragment in str(read_exc.value)

        reg = pgd.Registry(model_cls)
        report = await pg_db.verify_schema(reg)
        assert report.ok is False
        assert len(report.issues) == 1
        assert report.issues[0].sqlstate is None
        assert "Schema drift" in report.issues[0].message
        assert expected_fragment in report.issues[0].message

        with pytest.raises(pgd.errors.SchemaLintError, match="Schema drift"):
            await pgd.Pool.connect(
                pg_db.dsn,
                config=pgd.PoolConfig(registry=reg, verify_schema_on_connect=True),
            )

    # TypeTable PK drift (text PK instead of integer) is also caught by verify_schema().
    async with await psycopg.AsyncConnection.connect(pg_db.dsn, autocommit=True) as conn:
        await conn.execute("CREATE SCHEMA IF NOT EXISTS core")
        await conn.execute(
            "CREATE TABLE core.species_type (species_type_id text PRIMARY KEY, code text NOT NULL)"
        )
    tt_rep = await pg_db.verify_schema(pgd.Registry(SpeciesType))
    assert tt_rep.ok is False
    assert any("TypeTable SpeciesType" in i.message for i in tt_rep.issues)
