import math
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, timezone
from decimal import Decimal
from ipaddress import IPv4Address, IPv4Interface, IPv6Address, IPv6Interface
from pathlib import Path
from typing import Annotated, Any

import pytest
from pydantic import BaseModel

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


class _PayloadModel(BaseModel):
    label: str
    count: int


@dataclass(frozen=True, kw_only=True, slots=True)
class _PayloadDc:
    key: str
    active: bool


class _UpperText(pg.TypeDecorator[str, str]):
    impl = "text"

    def process_bind_param(self, value: str) -> str:
        return value.upper()

    def process_result_value(self, value: str) -> str:
        return value.lower()


async def test_extended_codecs_type_decorator_typed_json_and_text_fallback(
    pg_db: TestDB,
) -> None:
    class ExtendedCodecRow(pg.Table, name="extended_codec_row"):
        extended_codec_row_id: pg.Col[int] = pg.pk(default=pg.identity())
        f4: pg.Col[pg.Float4] = pg.col()
        d: pg.Col[date] = pg.col()
        t: pg.Col[time] = pg.col()
        span: pg.Col[timedelta] = pg.col()
        ip4: pg.Col[IPv4Address] = pg.col()
        ip6: pg.Col[IPv6Address] = pg.col()
        net4: pg.Col[IPv4Interface] = pg.col()
        net6: pg.Col[IPv6Interface] = pg.col()
        d_range: pg.Col[pg.Range[date]] = pg.col()
        dates: pg.Col[list[date]] = pg.col()
        ips: pg.Col[list[IPv4Address]] = pg.col()
        doc_model: pg.Col[pg.Jsonb[_PayloadModel]] = pg.col()
        doc_dc: pg.Col[pg.Json[_PayloadDc] | None] = pg.col()
        decorated: pg.Col[Annotated[str, _UpperText()] | None] = pg.col()
        mac: pg.Col[Annotated[str, pg.CustomType(pg_type="macaddr")]] = pg.col()

    await pg_db.create_all(ExtendedCodecRow)

    row = ExtendedCodecRow(
        f4=1.5,
        d=date(2026, 11, 28),
        t=time(14, 30, 15, 123456),
        span=timedelta(days=3, hours=4, minutes=5, seconds=6, microseconds=789),
        ip4=IPv4Address("192.168.1.42"),
        ip6=IPv6Address("2001:db8::1"),
        net4=IPv4Interface("10.0.0.5/24"),
        net6=IPv6Interface("fe80::1/64"),
        d_range=pg.Range(lower=date(2026, 1, 1), upper=date(2026, 12, 31)),
        dates=[date(2025, 1, 1), date(2026, 6, 15)],
        ips=[IPv4Address("127.0.0.1"), IPv4Address("10.1.2.3")],
        doc_model=_PayloadModel(label="alpha", count=7),
        doc_dc=_PayloadDc(key="k1", active=True),
        decorated="MiXeD",
        mac="08:00:2b:01:02:03",
    )

    inserted = await pg_db.one(pg.insert(ExtendedCodecRow).values(row).returning(ExtendedCodecRow))
    assert inserted.f4 == pytest.approx(1.5)
    assert inserted.d == date(2026, 11, 28)
    assert inserted.t == time(14, 30, 15, 123456)
    assert inserted.span == timedelta(days=3, hours=4, minutes=5, seconds=6, microseconds=789)
    assert inserted.ip4 == IPv4Address("192.168.1.42")
    assert inserted.ip6 == IPv6Address("2001:db8::1")
    assert inserted.net4 == IPv4Interface("10.0.0.5/24")
    assert inserted.net6 == IPv6Interface("fe80::1/64")
    assert inserted.d_range == pg.Range(lower=date(2026, 1, 1), upper=date(2026, 12, 31))
    assert inserted.dates == [date(2025, 1, 1), date(2026, 6, 15)]
    assert inserted.ips == [IPv4Address("127.0.0.1"), IPv4Address("10.1.2.3")]
    assert inserted.doc_model == _PayloadModel(label="alpha", count=7)
    assert inserted.doc_dc == _PayloadDc(key="k1", active=True)
    # TypeDecorator bound "MIXED" into PG and hydrated "mixed" back
    assert inserted.decorated == "mixed"
    assert inserted.mac == "08:00:2b:01:02:03"

    # Verify TypeDecorator bound transform actually stored uppercase in PostgreSQL
    raw_stored = await pg_db.all(
        pg.select(ExtendedCodecRow)
        .columns(ExtendedCodecRow.decorated)
        .where(ExtendedCodecRow.decorated == "mixed")
    )
    assert raw_stored == [("MIXED",)]

    # Verify TypeDecorator on in_any / ne_all / UPDATE / None
    found = await pg_db.all(
        pg.select(ExtendedCodecRow).where(ExtendedCodecRow.decorated.in_any(["mixed", "other"]))
    )
    assert len(found) == 1 and found[0].decorated == "mixed"
    not_found = await pg_db.all(
        pg.select(ExtendedCodecRow).where(ExtendedCodecRow.decorated.ne_all(["mixed"]))
    )
    assert not_found == []
    updated = await pg_db.one(
        pg.update(ExtendedCodecRow)
        .set(decorated="NeW")
        .where(ExtendedCodecRow.extended_codec_row_id == inserted.extended_codec_row_id)
        .returning(ExtendedCodecRow)
    )
    assert updated.decorated == "new"
    updated_null = await pg_db.one(
        pg.update(ExtendedCodecRow)
        .set(decorated=None, doc_dc=None)
        .where(ExtendedCodecRow.extended_codec_row_id == inserted.extended_codec_row_id)
        .returning(ExtendedCodecRow)
    )
    assert updated_null.decorated is None and updated_null.doc_dc is None

    # Cold + warm SELECT of unknown/extension OID (`point`, `macaddr`) uses per-column text fallback
    q_point = pg.select_expr(pg.cast(pg.lit("(1,2)"), "custom:point"))
    [(pt_cold,)] = await pg_db.all(q_point)
    [(pt_warm,)] = await pg_db.all(q_point)
    assert pt_cold == "(1,2)" and pt_warm == "(1,2)"

    # AT TIME ZONE returns naive TIMESTAMP without time zone (OID 1114)
    ts_utc = datetime(2026, 6, 15, 12, 0, 0, tzinfo=UTC)
    [(naive_ts,)] = await pg_db.all(pg.select_expr(pg.lit(ts_utc).at_time_zone("UTC")))
    assert isinstance(naive_ts, datetime)
    assert naive_ts == datetime(2026, 6, 15, 12, 0, 0) and naive_ts.tzinfo is None

    # Zero-hydration json() works cleanly on extended codecs & text-format columns
    raw_json = await pg_db.json(pg.select(ExtendedCodecRow))
    assert b"08:00:2b:01:02:03" in raw_json

    # Strict RFC 8259 JSON rejects NaN/Infinity (O8)
    with pytest.raises(ValueError, match="Out of range float"):
        await pg_db.execute(
            pg.insert(CodecRow).values(
                CodecRow(
                    i2=1,
                    i4=1,
                    i8=1,
                    f8=0.0,
                    num=Decimal("0"),
                    txt="nan-json",
                    raw=b"",
                    ts=ts_utc,
                    payload={"bad": float("nan")},
                    tags=[],
                    int_span=pg.Range(empty=True),
                    ts_span=pg.Range(empty=True),
                )
            )
        )
