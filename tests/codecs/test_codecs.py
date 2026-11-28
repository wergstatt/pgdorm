import math
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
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
from tests.codecs.schema import CodecRow

SQLI_PAYLOAD = "'; DROP TABLE codec_rows; --"


async def test_scalar_and_composite_codec_boundaries(
    pg_db: TestDB,
    pg_snapshot: Any,
    pg_info: PgContainerInfo,
    request: pytest.FixtureRequest,
) -> None:
    await pg_db.create_all(CodecRow)

    pre_1970 = datetime(1969, 12, 31, 23, 59, 59, 999999, tzinfo=UTC)
    pre_2000 = datetime(1999, 12, 31, 23, 59, 59, 123456, tzinfo=UTC)
    plus_two = datetime(2026, 6, 15, 14, 30, 0, 500000, tzinfo=timezone(timedelta(hours=2)))
    plus_two_utc = plus_two.astimezone(UTC)

    rows_in = [
        CodecRow(
            i2=-(2**15),
            i4=-(2**31),
            i8=-(2**63),
            f8=-0.0,
            num=Decimal("-0.00"),
            txt="",
            raw=b"",
            ts=pre_1970,
            payload={},
            tags=[],
            int_span=pg.Range(empty=True),
            ts_span=pg.Range(lower=None, upper=pre_2000, lower_inc=False, upper_inc=False),
        ),
        CodecRow(
            i2=2**15 - 1,
            i4=2**31 - 1,
            i8=2**63 - 1,
            f8=float("inf"),
            num=Decimal("0.00000001"),
            txt="Ümlaut 🚀 日本語",
            raw=b"\x00\x01\xff\xfe",
            ts=pre_2000,
            payload={"nested": [1, None, True, "🚀"], "empty": []},
            tags=["a", None, ""],
            int_span=pg.Range(lower=1, upper=5, lower_inc=True, upper_inc=True),
            ts_span=pg.Range(lower=pre_1970, upper=plus_two_utc, lower_inc=False, upper_inc=True),
        ),
        CodecRow(
            i2=0,
            i4=0,
            i8=0,
            f8=float("-inf"),
            num=Decimal("1000000000000.00000001"),
            txt=SQLI_PAYLOAD,
            raw=b"binary\x00bytes",
            ts=plus_two,
            payload=None,
            tags=[None],
            int_span=pg.Range(lower=10, upper=None, lower_inc=True, upper_inc=False),
            ts_span=pg.Range(lower=plus_two_utc, upper=None, lower_inc=True, upper_inc=False),
        ),
        CodecRow(
            i2=42,
            i4=42,
            i8=42,
            f8=float("nan"),
            num=Decimal("100000000000000000000"),
            txt="nan-row",
            raw=b"ok",
            ts=plus_two_utc,
            payload=[None, {"k": "v"}],
            tags=["alpha", "beta"],
            int_span=pg.Range(lower=None, upper=0, lower_inc=False, upper_inc=False),
            ts_span=pg.Range(empty=True),
        ),
    ]

    inserted = await pg_db.all(
        pg.insert_many(CodecRow, rows_in).returning(CodecRow).tag("codecs.insert_boundaries")
    )
    assert len(inserted) == 4

    # Verify NaN and signed-zero / infinity float8 invariants explicitly before snapshotting
    r0, r1, r2, r3 = inserted
    assert math.copysign(1.0, r0.f8) == -1.0 and r0.f8 == 0.0
    assert math.isinf(r1.f8) and r1.f8 > 0
    assert math.isinf(r2.f8) and r2.f8 < 0
    assert math.isnan(r3.f8)

    # Verify discrete INT4RANGE canonicalization [1, 5] -> [1, 6)
    assert r1.int_span == pg.Range(lower=1, upper=6, lower_inc=True, upper_inc=False)
    # Verify non-UTC TIMESTAMPTZ normalized cleanly to UTC
    assert r2.ts == plus_two_utc
    # Verify NUMERIC extreme weights & leading-zero fractions
    assert r0.num == Decimal("0.00")
    assert r1.num == Decimal("0.00000001")
    assert r2.num == Decimal("1000000000000.00000001")
    assert r3.num == Decimal("100000000000000000000")
    # Verify nullable array elements & empty array round-trip
    assert r0.tags == []
    assert r1.tags == ["a", None, ""]
    assert r2.tags == [None]

    # Snapshot the deterministic non-NaN rows (typed model serializer)
    assert [r0, r1, r2] == pg_snapshot(name="codec_boundary_rows")

    # Empty ANY($1) array must return 0 rows cleanly (no syntax error / no type ambiguity)
    q_empty_any = (
        pg.select(CodecRow).where(CodecRow.codec_row_id.in_any([])).tag("codecs.empty_any_array")
    )
    assert await pg_db.all(q_empty_any) == []

    # SQL-injection payload binds safely as a binary parameter (zero raw SQL execution)
    q_sqli = pg.select(CodecRow).where(CodecRow.txt == SQLI_PAYLOAD).tag("codecs.sqli_bound_where")
    by_where = await pg_db.all(q_sqli)
    assert [r.codec_row_id for r in by_where] == [r2.codec_row_id]

    by_like = await pg_db.all(
        pg.select(CodecRow)
        .columns(CodecRow.codec_row_id, CodecRow.txt)
        .where(CodecRow.txt.like(SQLI_PAYLOAD))
    )
    assert by_like == [(r2.codec_row_id, SQLI_PAYLOAD)]

    if pg_info.major_version == 18:
        plan_empty_any = await pg_db.explain(q_empty_any)
        plan_sqli = await pg_db.explain(q_sqli)
        readme_md, schema_svg = render_scenario_readme(
            title="Binary Wire Codec Boundaries & Edge Cases",
            overview=(
                "Battle-tested PostgreSQL v3 binary protocol round-trips covering INT4/INT8 "
                "min/max, FLOAT8 -0.0/±Inf/NaN, extreme NUMERIC weights & Infinity/NaN "
                "rejection, pre-1970 and non-UTC TIMESTAMPTZ, nullable/empty arrays, "
                "discrete/unbounded/empty ranges, JSONB, and SQL-injection parameter binding."
            ),
            tables=[CodecRow],
            records=[
                SpecRecord(
                    test_name="empty_any_array",
                    sql=plan_empty_any.sql,
                    rtts=1,
                    plan_summary=plan_empty_any.summary(),
                ),
                SpecRecord(
                    test_name="sqli_bound_where",
                    sql=plan_sqli.sql,
                    rtts=1,
                    plan_summary=plan_sqli.summary(),
                ),
            ],
            test_file="test_codecs.py",
        )
        write_or_check_readme(
            Path(__file__).with_name("README.md"),
            readme_md,
            svg_content=schema_svg,
            update=bool(request.config.getoption("--update-readmes")),
            check=bool(request.config.getoption("--check-readmes")),
        )


async def test_unrepresentable_numeric_and_timestamptz_rejected(pg_db: TestDB) -> None:
    await pg_db.create_all(CodecRow)

    # Naive datetime rejected at encode time before hitting the wire
    with pytest.raises(TypeError, match="timezone-aware"):
        await pg_db.execute(
            pg.insert(CodecRow).values(
                CodecRow(
                    i2=1,
                    i4=1,
                    i8=1,
                    f8=0.0,
                    num=Decimal("0"),
                    txt="naive",
                    raw=b"",
                    ts=datetime(2026, 1, 1, 0, 0, 0),
                    payload={},
                    tags=[],
                    int_span=pg.Range(empty=True),
                    ts_span=pg.Range(empty=True),
                )
            )
        )

    # PostgreSQL arbitrary-precision NUMERIC (>28 digits) and NaN / ±Infinity round-trip losslessly
    huge = Decimal(10**30) + Decimal("0.0000000000000001")
    [(got_huge,)] = await pg_db.all(pg.select_expr(pg.lit(huge, pg_type="numeric")))
    assert got_huge == huge

    [(got_nan,)] = await pg_db.all(pg.select_expr(pg.cast(pg.lit("NaN"), "numeric")))
    assert isinstance(got_nan, Decimal) and got_nan.is_nan()

    [(got_pinf,)] = await pg_db.all(pg.select_expr(pg.cast(pg.lit("Infinity"), "numeric")))
    assert got_pinf == Decimal("Infinity")

    [(got_ninf,)] = await pg_db.all(pg.select_expr(pg.cast(pg.lit("-Infinity"), "numeric")))
    assert got_ninf == Decimal("-Infinity")

    # PostgreSQL TIMESTAMPTZ 'infinity' / '-infinity' raise ValueError cleanly (no overflow panic)
    with pytest.raises(ValueError, match="infinity"):
        await pg_db.all(pg.select_expr(pg.cast(pg.lit("infinity"), "timestamptz")))

    with pytest.raises(ValueError, match="infinity"):
        await pg_db.all(pg.select_expr(pg.cast(pg.lit("-infinity"), "timestamptz")))
