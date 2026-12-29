"""Binary, JSON, and DDL expression codec boundary invariants."""

import json
from datetime import UTC, date, datetime, time, timedelta, timezone
from decimal import Decimal

import pytest

import pgdorm as pgd
from pgdorm.enums import JsonMode, PgInfinity
from pgdorm.testing import TestDB
from pgdorm.types import Box, Point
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


async def test_extreme_pg_date_rejects_out_of_python_range_without_wraparound(
    pg_db: TestDB,
) -> None:
    stmt = pgd.select_expr(pgd.cast(pgd.lit("586541-04-11"), date).alias("d"))

    with pytest.raises(ValueError, match="out of"):
        await pg_db.one(stmt)

    client_json = json.loads(await pg_db.json_one(stmt, mode=JsonMode.CLIENT))
    server_json = json.loads(await pg_db.json_one(stmt, mode=JsonMode.SERVER))
    assert client_json["d"] == server_json["d"]


async def test_unknown_oid_binary_fallback_inside_transaction_and_json(pg_db: TestDB) -> None:
    q_mac = pgd.select_expr(
        pgd.cast(pgd.lit("41:42:43:44:45:46"), "macaddr", returns=str).alias("m")
    )
    q_tsv = pgd.select_expr(pgd.func("to_tsvector", pgd.lit("hello world")).alias("t"))

    async with pg_db.transaction() as tx:
        mac_row = await tx.one(q_mac)
    assert mac_row == ("41:42:43:44:45:46",)

    async with pg_db.transaction() as tx:
        tsv_row = await tx.one(q_tsv)
    assert "\x00" not in str(tsv_row[0])
    assert "'hello':1 'world':2" in str(tsv_row[0])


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


async def test_interval_month_and_year_semantics_preserved(pg_db: TestDB) -> None:
    row = await pg_db.one(pgd.select_expr(pgd.cast(pgd.lit("1 year"), pgd.types.Interval)))
    assert row[0] != timedelta(days=360)


async def test_json_client_vs_server_parity_for_naive_timestamp_and_bc_date(
    pg_db: TestDB,
) -> None:
    q_ts = pgd.select_expr(
        pgd.cast(pgd.lit("2025-06-15 12:00:00"), pgd.types.Timestamp).alias("ts")
    )
    ts_client = json.loads(await pg_db.json_one(q_ts, mode=JsonMode.CLIENT))
    ts_server = json.loads(await pg_db.json_one(q_ts, mode=JsonMode.SERVER))
    assert ts_client == ts_server

    q_bc = pgd.select_expr(pgd.cast(pgd.lit("0001-01-01 BC"), date).alias("d"))
    bc_client = json.loads(await pg_db.json_one(q_bc, mode=JsonMode.CLIENT))
    bc_server = json.loads(await pg_db.json_one(q_bc, mode=JsonMode.SERVER))
    assert bc_client == bc_server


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


async def test_ddl_daterange_with_pg_infinity_emits_infinity_literal(pg_db: TestDB) -> None:
    _ = pg_db
    rng = pgd.types.Range(
        lower=PgInfinity.NEGATIVE,
        upper=date(2025, 1, 1),
        lower_inc=True,
        upper_inc=False,
    )
    ddl_sql = pgd.lit(rng, pg_type="daterange").to_ddl_sql()
    assert ddl_sql == "'[-infinity,2025-01-01)'::daterange"


async def test_time_24h_and_interval_infinity_boundary_vectors(pg_db: TestDB) -> None:
    q_time24 = pgd.select_expr(pgd.cast(pgd.lit("24:00:00"), time).alias("t"))
    with pytest.raises(ValueError, match="out of Python time range"):
        await pg_db.one(q_time24)

    t24_client = json.loads(await pg_db.json_one(q_time24, mode=JsonMode.CLIENT))
    assert t24_client["t"] == "24:00:00.000000"

    q_iv_inf = pgd.select_expr(
        pgd.cast(pgd.lit("infinity"), pgd.types.Interval).alias("pos"),
        pgd.cast(pgd.lit("-infinity"), pgd.types.Interval).alias("neg"),
    )
    iv_pos, iv_neg = await pg_db.one(q_iv_inf)
    assert iv_pos is PgInfinity.POSITIVE
    assert iv_neg is PgInfinity.NEGATIVE

    q_iv_rt = pgd.select_expr(
        pgd.lit(PgInfinity.POSITIVE, pg_type="interval").alias("pos"),
        pgd.lit(PgInfinity.NEGATIVE, pg_type="interval").alias("neg"),
        pgd.lit([PgInfinity.NEGATIVE, PgInfinity.POSITIVE], pg_type="interval[]").alias("arr"),
    )
    rt_pos, rt_neg, rt_arr = await pg_db.one(q_iv_rt)
    assert rt_pos is PgInfinity.POSITIVE
    assert rt_neg is PgInfinity.NEGATIVE
    assert rt_arr == [PgInfinity.NEGATIVE, PgInfinity.POSITIVE]

    iv_client = json.loads(await pg_db.json_one(q_iv_inf, mode=JsonMode.CLIENT))
    iv_server = json.loads(await pg_db.json_one(q_iv_inf, mode=JsonMode.SERVER))
    assert iv_client == iv_server == {"pos": "infinity", "neg": "-infinity"}


async def test_pg_lsn_xid8_and_tid_binary_arrays_json_and_validation(pg_db: TestDB) -> None:
    max_u64 = (1 << 64) - 1
    q = pgd.select_expr(
        pgd.lit("16/16B3748", pg_type="pg_lsn").alias("lsn"),
        pgd.lit(max_u64, pg_type="xid8").alias("xid"),
        pgd.lit((42, 7), pg_type="tid").alias("tid"),
        pgd.lit(["0/0", "FFFFFFFF/FFFFFFFF"], pg_type="pg_lsn[]").alias("lsns"),
        pgd.lit([3, max_u64], pg_type="xid8[]").alias("xids"),
        pgd.lit([(0, 1), (4_294_967_295, 65_535)], pg_type="tid[]").alias("tids"),
    )
    lsn, xid, tid, lsns, xids, tids = await pg_db.one(q)
    assert lsn == "16/16B3748"
    assert xid == max_u64
    assert tid == (42, 7)
    assert lsns == ["0/0", "FFFFFFFF/FFFFFFFF"]
    assert xids == [3, max_u64]
    assert tids == [(0, 1), (4_294_967_295, 65_535)]

    client_json = json.loads(await pg_db.json_one(q, mode=JsonMode.CLIENT))
    assert client_json == {
        "lsn": "16/16B3748",
        "xid": max_u64,
        "tid": "(42,7)",
        "lsns": ["0/0", "FFFFFFFF/FFFFFFFF"],
        "xids": [3, max_u64],
        "tids": ["(0,1)", "(4294967295,65535)"],
    }
    server_json = json.loads(await pg_db.json_one(q, mode=JsonMode.SERVER))
    assert server_json["tid"] == "(42,7)"
    assert server_json["tids"] == ["(0,1)", "(4294967295,65535)"]
    assert server_json["xid"] == str(max_u64)
    assert server_json["xids"] == ["3", str(max_u64)]
    assert server_json["lsn"] in {"16/16B3748", "16/016B3748"}
    assert server_json["lsns"][1] == "FFFFFFFF/FFFFFFFF"

    # DDL literal formatting
    assert pgd.lit(max_u64, pg_type="xid8").to_ddl_sql() == f"'{max_u64}'::xid8"
    assert pgd.lit("16/16b3748", pg_type="pg_lsn").to_ddl_sql() == "'16/16B3748'::pg_lsn"
    assert pgd.lit((42, 7), pg_type="tid").to_ddl_sql() == "'(42,7)'::tid"

    # Reject booleans and malformed literals cleanly
    with pytest.raises(TypeError, match="boolean"):
        pgd.lit(True, pg_type="xid8")
    with pytest.raises(TypeError, match="boolean"):
        pgd.lit((True, 1), pg_type="tid")
    with pytest.raises(TypeError, match="boolean"):
        pgd.lit((0, False), pg_type="tid")
    with pytest.raises(ValueError, match="invalid pg_lsn"):
        pgd.lit("not-an-lsn", pg_type="pg_lsn")
    with pytest.raises(TypeError, match="2-tuple"):
        pgd.lit("(0,1)", pg_type="tid")
    with pytest.raises(ValueError, match="2 elements"):
        pgd.lit((0, 1, 2), pg_type="tid")

    # Python type aliases resolve cleanly and DatumVersionMismatchError subclasses PostgresError
    assert issubclass(pgd.errors.DatumVersionMismatchError, pgd.errors.PostgresError)
    from pgdorm.model import Col, resolve_pg_type

    assert resolve_pg_type(pgd.types.Oid8, col_origin=Col).pg_type == "oid8"
    assert resolve_pg_type(pgd.types.Xid8, col_origin=Col).pg_type == "xid8"
    assert resolve_pg_type(pgd.types.PgLsn, col_origin=Col).pg_type == "pg_lsn"
    assert resolve_pg_type(pgd.types.Tid, col_origin=Col).pg_type == "tid"
    assert resolve_pg_type(list[pgd.types.Tid], col_origin=Col).pg_type == "tid[]"


@pytest.mark.pg(">=19")
async def test_pg19_oid8_binary_arrays_json_and_ddl(pg_db: TestDB) -> None:
    max_u64 = (1 << 64) - 1
    q = pgd.select_expr(
        pgd.lit(42, pg_type="oid8").alias("small"),
        pgd.lit(max_u64, pg_type="oid8").alias("big"),
        pgd.lit([0, 42, max_u64], pg_type="oid8[]").alias("arr"),
    )
    small, big, arr = await pg_db.one(q)
    assert small == 42
    assert big == max_u64
    assert arr == [0, 42, max_u64]

    client_json = json.loads(await pg_db.json_one(q, mode=JsonMode.CLIENT))
    assert client_json == {"small": 42, "big": max_u64, "arr": [0, 42, max_u64]}
    server_json = json.loads(await pg_db.json_one(q, mode=JsonMode.SERVER))
    assert server_json == {"small": "42", "big": str(max_u64), "arr": ["0", "42", str(max_u64)]}

    assert pgd.lit(42, pg_type="oid8").to_ddl_sql() == "42::oid8"
    assert pgd.lit(max_u64, pg_type="oid8").to_ddl_sql() == f"'{max_u64}'::oid8"
    with pytest.raises(TypeError, match="boolean"):
        pgd.lit(True, pg_type="oid8")


async def test_pg_text_parsers_live_roundtrip(pg_db: TestDB) -> None:
    """Verify PG text round-trip for quoted ranges, empty, infinity, geometry, and BC/>9999."""
    [(ts_rng, d_inf, num_inf, empty_rng, pt, bx)] = await pg_db.all(
        pgd.select_expr(
            pgd.cast(
                pgd.lit('["2026-01-01 00:00:00+00","2026-01-02 12:30:00+00")'),
                pgd.types.Range[datetime],
            ),
            pgd.cast(
                pgd.lit("[-infinity,infinity]"),
                pgd.types.Range[date | pgd.enums.PgInfinity],
            ),
            pgd.cast(
                pgd.lit("[-infinity,infinity]"),
                pgd.types.Range[Decimal],
            ),
            pgd.cast(pgd.lit("empty"), pgd.types.Range[int]),
            pgd.lit(Point(1.5, -2.25), pg_type="point"),
            pgd.lit(Box(Point(3.0, 4.0), Point(1.0, 2.0)), pg_type="box"),
        )
    )
    assert ts_rng == pgd.types.Range(
        datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
        datetime(2026, 1, 2, 12, 30, tzinfo=UTC),
    )
    assert d_inf == pgd.types.Range(
        pgd.enums.PgInfinity.NEGATIVE,
        pgd.enums.PgInfinity.POSITIVE,
        lower_inc=True,
        upper_inc=True,
    )
    assert num_inf == pgd.types.Range(
        Decimal("-Infinity"), Decimal("Infinity"), lower_inc=True, upper_inc=True
    )
    assert empty_rng == pgd.types.Range(empty=True, lower_inc=False, upper_inc=False)
    assert pt == Point(1.5, -2.25)
    assert bx == Box(Point(3.0, 4.0), Point(1.0, 2.0))

    # Dates BC and after year 9999 raise clean out-of-range ValueErrors from live PG
    with pytest.raises(ValueError, match="out of Python date range"):
        await pg_db.scalar(pgd.select_expr(pgd.cast(pgd.lit("0044-03-15 BC"), date)))
    with pytest.raises(ValueError, match="out of Python date range"):
        await pg_db.scalar(pgd.select_expr(pgd.cast(pgd.lit("12000-01-01"), date)))
    # JSON text mode renders BC and >9999 dates losslessly without overflowing Python date
    bc_json = await pg_db.json(
        pgd.select_expr(
            pgd.cast(pgd.lit("0044-03-15 BC"), date).alias("bc"),
            pgd.cast(pgd.lit("12000-01-01"), date).alias("far_ad"),
        )
    )
    assert json.loads(bc_json) == [{"bc": "0044-03-15 BC", "far_ad": "12000-01-01"}]
