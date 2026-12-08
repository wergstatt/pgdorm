"""Binary, JSON, and DDL expression codec boundary invariants."""

import json
from datetime import date, time, timedelta, timezone
from decimal import Decimal

import pytest

import pgdorm as pg
from pgdorm.enums import JsonMode, PgInfinity
from pgdorm.testing import TestDB
from tests.test_support.dorm import (
    Dormitory,
    Guest,
    LoyaltyTier,
    LoyaltyTierType,
    Region,
    Species,
    SpeciesType,
)

pytestmark = pytest.mark.integration


@pytest.mark.xfail(
    strict=True,
    reason=(
        "DATE values beyond year ~294276 AD wrap i64 microsecond multiplication in release "
        "builds, silently decoding '586541-04-11' as 1987-03-24 in both Python and JSON"
    ),
)
async def test_extreme_pg_date_rejects_out_of_python_range_without_wraparound(
    pg_db: TestDB,
) -> None:
    stmt = pg.select_expr(pg.cast(pg.lit("586541-04-11"), "date").alias("d"))

    with pytest.raises(ValueError, match="out of"):
        await pg_db.one(stmt)

    client_json = json.loads(await pg_db.json_one(stmt, mode=JsonMode.CLIENT))
    server_json = json.loads(await pg_db.json_one(stmt, mode=JsonMode.SERVER))
    assert client_json["d"] == server_json["d"]


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Inside multi-statement pipelines and transaction first queries, non-binary OIDs "
        "(macaddr, tsvector) skip the text-format fallback and decode raw binary bytes as UTF-8"
    ),
)
async def test_unknown_oid_binary_fallback_inside_transaction_and_json(pg_db: TestDB) -> None:
    q_mac = pg.select_expr(pg.cast(pg.lit("41:42:43:44:45:46"), "macaddr").alias("m"))
    q_tsv = pg.select_expr(pg.func("to_tsvector", pg.lit("hello world")).alias("t"))

    async with pg_db.transaction() as tx:
        mac_row = await tx.one(q_mac)
    assert mac_row == ("41:42:43:44:45:46",)

    async with pg_db.transaction() as tx:
        tsv_row = await tx.one(q_tsv)
    assert "\x00" not in str(tsv_row[0])
    assert "'hello':1 'world':2" in str(tsv_row[0])


@pytest.mark.xfail(
    strict=True,
    reason="TIME bind conversion silently drops tzinfo on timezone-aware datetime.time",
)
async def test_time_column_rejects_timezone_aware_time(pg_db: TestDB) -> None:
    await pg_db.create_all(Region, Dormitory)
    aware_time = time(14, 0, tzinfo=timezone(timedelta(hours=5)))

    with pytest.raises((TypeError, ValueError)):
        await pg_db.insert(
            Dormitory(
                code="TZ-TIME",
                name="Offset Lodge",
                city="Berlin",
                country="DE",
                timezone="UTC",
                check_in=aware_time,
                check_out=time(11, 0),
                city_tax=Decimal("2.50"),
                opened_on=date(2025, 1, 1),
            )
        )


@pytest.mark.xfail(
    strict=True,
    reason=(
        "INTERVAL decoding collapses calendar months via months * 30, turning "
        "INTERVAL '1 year' into timedelta(days=360) and losing 5-6 days per year"
    ),
)
async def test_interval_month_and_year_semantics_preserved(pg_db: TestDB) -> None:
    row = await pg_db.one(pg.select_expr(pg.cast(pg.lit("1 year"), "interval")))
    assert row[0] != timedelta(days=360)


@pytest.mark.xfail(
    strict=True,
    reason=(
        "JsonMode.CLIENT appends UTC 'Z' to naive TIMESTAMP and formats BC dates as "
        "astronomical year '0000-01-01', diverging from JsonMode.SERVER"
    ),
)
async def test_json_client_vs_server_parity_for_naive_timestamp_and_bc_date(
    pg_db: TestDB,
) -> None:
    q_ts = pg.select_expr(pg.cast(pg.lit("2025-06-15 12:00:00"), "timestamp").alias("ts"))
    ts_client = json.loads(await pg_db.json_one(q_ts, mode=JsonMode.CLIENT))
    ts_server = json.loads(await pg_db.json_one(q_ts, mode=JsonMode.SERVER))
    assert ts_client == ts_server

    q_bc = pg.select_expr(pg.cast(pg.lit("0001-01-01 BC"), "date").alias("d"))
    bc_client = json.loads(await pg_db.json_one(q_bc, mode=JsonMode.CLIENT))
    bc_server = json.loads(await pg_db.json_one(q_bc, mode=JsonMode.SERVER))
    assert bc_client == bc_server


@pytest.mark.xfail(
    strict=True,
    reason="Integer bind conversion silently coerces Python bool True into integer 1",
)
async def test_int_column_rejects_python_bool(pg_db: TestDB) -> None:
    await pg_db.create_all(SpeciesType, LoyaltyTierType, Guest)
    with pytest.raises(TypeError):
        await pg_db.insert(
            Guest(
                email="bool-int@dorm.example",
                first_name="Bool",
                last_name="Int",
                species_type_id=Species.SAVANNA,
                loyalty_tier_type_id=LoyaltyTier.CALF,
                peanut_points=True,
            )
        )


@pytest.mark.xfail(
    strict=True,
    reason=(
        "DDL range literal formatting passes PgInfinity sentinel i32::MIN to civil date "
        "math, emitting invalid '-5877611-06-22' instead of '-infinity'"
    ),
)
async def test_ddl_daterange_with_pg_infinity_emits_infinity_literal(pg_db: TestDB) -> None:
    _ = pg_db
    rng = pg.Range(
        lower=PgInfinity.NEGATIVE,
        upper=date(2025, 1, 1),
        lower_inc=True,
        upper_inc=False,
    )
    ddl_sql = pg.lit(rng, pg_type="daterange")._rust.to_ddl_sql()
    assert ddl_sql == "'[-infinity,2025-01-01)'::daterange"
