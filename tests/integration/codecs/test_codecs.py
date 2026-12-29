import math
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, timezone
from decimal import Decimal
from ipaddress import (
    IPv4Address,
    IPv4Interface,
    IPv4Network,
    IPv6Address,
    IPv6Interface,
    IPv6Network,
)
from typing import Annotated, Any
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.model import Box, InfixOp, Point, xmax
from pgdorm.testing import (
    PgContainerInfo,
    TestDB,
)
from tests.test_support.dorm import (
    ACT4_TABLES,
    DoorEvent,
    GuestReview,
    Region,
    SecurityShift,
    Species,
)
from tests.test_support.factories import seed_lisbon

SQLI_PAYLOAD = "'; DROP TABLE door_event; --"


async def test_scalar_and_composite_codec_boundaries(
    pg_db: TestDB,
    pg_snapshot: Any,
    pg_info: PgContainerInfo,
    request: pytest.FixtureRequest,
) -> None:
    await pg_db.create_all(*ACT4_TABLES)
    await pg_db.create_partition(
        DoorEvent, name="door_event_default", bounds=pgd.PartitionBounds.default()
    )
    dorm, rooms, guests = await seed_lisbon(pg_db)
    room_id = rooms[0].room_id
    guest_id = guests[0].guest_id

    pre_1970 = datetime(1969, 12, 31, 23, 59, 59, 999999, tzinfo=UTC)
    pre_2000 = datetime(1999, 12, 31, 23, 59, 59, 123456, tzinfo=UTC)
    plus_two = datetime(2026, 6, 15, 14, 30, 0, 500000, tzinfo=timezone(timedelta(hours=2)))
    plus_two_utc = plus_two.astimezone(UTC)

    # 1. Float8 (-0.0, +/-inf, NaN), TIMESTAMPTZ (pre-1970, pre-2000, non-UTC), UTF-8/SQLi text,
    #    and text[] round-trip on Dormitory DoorEvent.
    events_in = [
        DoorEvent(
            scanned_at=pre_1970,
            dormitory_id=dorm.dormitory_id,
            room_id=room_id,
            badge_code="",
            species_type_id=Species.SAVANNA,
            granted=True,
            weight_kg=-0.0,
            tariff_eur=Decimal("-0.00"),
            tags=[],
        ),
        DoorEvent(
            scanned_at=pre_2000,
            dormitory_id=dorm.dormitory_id,
            room_id=room_id,
            badge_code="Ümlaut 🚀 日本語",
            species_type_id=Species.FOREST,
            granted=True,
            weight_kg=float("inf"),
            tariff_eur=Decimal("12.34"),
            tags=["a", ""],
        ),
        DoorEvent(
            scanned_at=plus_two,
            dormitory_id=dorm.dormitory_id,
            room_id=room_id,
            badge_code=SQLI_PAYLOAD,
            species_type_id=Species.PYGMY,
            granted=False,
            weight_kg=float("-inf"),
            tariff_eur=Decimal("99.99"),
            tags=["alpha"],
        ),
        DoorEvent(
            scanned_at=plus_two_utc + timedelta(seconds=1),
            dormitory_id=dorm.dormitory_id,
            room_id=room_id,
            badge_code="nan-row",
            species_type_id=Species.MAMMOTH,
            granted=True,
            weight_kg=float("nan"),
            tariff_eur=Decimal("0.01"),
            tags=["alpha", "beta"],
        ),
    ]
    inserted = await pg_db.all(
        pgd.insert(DoorEvent).values(events_in).returning(DoorEvent).tag("codecs.insert_boundaries")
    )
    assert len(inserted) == 4
    r0, r1, r2, r3 = inserted
    assert math.copysign(1.0, r0.weight_kg) == -1.0
    assert r0.weight_kg == 0.0
    assert math.isinf(r1.weight_kg)
    assert r1.weight_kg > 0
    assert math.isinf(r2.weight_kg)
    assert r2.weight_kg < 0
    assert math.isnan(r3.weight_kg)
    assert r2.scanned_at == plus_two_utc
    assert r0.tags == []
    assert [r0, r1, r2] == pg_snapshot(name="codec_boundary_rows")

    # 2. Unbounded NUMERIC extreme weights & Unicode/SQLi round-trip on Dormitory GuestReview.
    reviews = await pg_db.all(
        pgd.insert(GuestReview)
        .values(
            [
                GuestReview(
                    guest_id=guest_id,
                    title="zero",
                    body="",
                    score=Decimal("-0.00"),
                ),
                GuestReview(
                    guest_id=guest_id,
                    title="tiny",
                    body="Ümlaut 🚀 日本語",
                    score=Decimal("0.00000001"),
                ),
                GuestReview(
                    guest_id=guest_id,
                    title="huge-frac",
                    body=SQLI_PAYLOAD,
                    score=Decimal("1000000000000.00000001"),
                ),
                GuestReview(
                    guest_id=guest_id,
                    title="huge-int",
                    body="ok",
                    score=Decimal(100000000000000000000),
                ),
            ],
        )
        .returning(GuestReview)
    )
    assert reviews[0].score == Decimal("0.00")
    assert reviews[1].score == Decimal("0.00000001")
    assert reviews[1].body == "Ümlaut 🚀 日本語"
    assert reviews[2].score == Decimal("1000000000000.00000001")
    assert reviews[3].score == Decimal(100000000000000000000)

    # 3. Signed int bounds, bytea, nullable text[], int4range & tstzrange over binary wire.
    [(i2_min, i2_max, i4_min, i4_max, i8_min, i8_max)] = await pg_db.all(
        pgd.select_expr(
            pgd.lit(-(2**15), pg_type="int2"),
            pgd.lit(2**15 - 1, pg_type="int2"),
            pgd.lit(-(2**31), pg_type="int4"),
            pgd.lit(2**31 - 1, pg_type="int4"),
            pgd.lit(-(2**63), pg_type="int8"),
            pgd.lit(2**63 - 1, pg_type="int8"),
        )
    )
    assert (i2_min, i2_max) == (-(2**15), 2**15 - 1)
    assert (i4_min, i4_max) == (-(2**31), 2**31 - 1)
    assert (i8_min, i8_max) == (-(2**63), 2**63 - 1)

    [(b_empty, b_bin, b_nul)] = await pg_db.all(
        pgd.select_expr(
            pgd.lit(b"", pg_type="bytea"),
            pgd.lit(b"\x00\x01\xff\xfe", pg_type="bytea"),
            pgd.lit(b"binary\x00bytes", pg_type="bytea"),
        )
    )
    assert (b_empty, b_bin, b_nul) == (b"", b"\x00\x01\xff\xfe", b"binary\x00bytes")

    [(arr_empty, arr_mixed, arr_null)] = await pg_db.all(
        pgd.select_expr(
            pgd.lit([], pg_type="text[]"),
            pgd.lit(["a", None, ""], pg_type="text[]"),
            pgd.lit([None], pg_type="text[]"),
        )
    )
    assert (arr_empty, arr_mixed, arr_null) == ([], ["a", None, ""], [None])

    [(ir_empty, ir_canon, ir_unb_hi, ir_unb_lo)] = await pg_db.all(
        pgd.select_expr(
            pgd.lit(pgd.types.Range(empty=True), pg_type="int4range"),
            pgd.lit(
                pgd.types.Range(lower=1, upper=5, lower_inc=True, upper_inc=True),
                pg_type="int4range",
            ),
            pgd.lit(
                pgd.types.Range(lower=10, upper=None, lower_inc=True, upper_inc=False),
                pg_type="int4range",
            ),
            pgd.lit(
                pgd.types.Range(lower=None, upper=0, lower_inc=False, upper_inc=False),
                pg_type="int4range",
            ),
        )
    )
    assert isinstance(ir_empty, pgd.types.Range)
    assert ir_empty.empty is True
    # Discrete INT4RANGE canonicalization [1, 5] -> [1, 6)
    assert ir_canon == pgd.types.Range(lower=1, upper=6, lower_inc=True, upper_inc=False)
    assert ir_unb_hi == pgd.types.Range(lower=10, upper=None, lower_inc=True, upper_inc=False)
    assert ir_unb_lo == pgd.types.Range(lower=None, upper=0, lower_inc=False, upper_inc=False)

    [(tr_lo, tr_both, tr_hi, tr_empty)] = await pg_db.all(
        pgd.select_expr(
            pgd.lit(
                pgd.types.Range(lower=None, upper=pre_2000, lower_inc=False, upper_inc=False),
                pg_type="tstzrange",
            ),
            pgd.lit(
                pgd.types.Range(
                    lower=pre_1970, upper=plus_two_utc, lower_inc=False, upper_inc=True
                ),
                pg_type="tstzrange",
            ),
            pgd.lit(
                pgd.types.Range(lower=plus_two_utc, upper=None, lower_inc=True, upper_inc=False),
                pg_type="tstzrange",
            ),
            pgd.lit(pgd.types.Range(empty=True), pg_type="tstzrange"),
        )
    )
    assert tr_lo == pgd.types.Range(lower=None, upper=pre_2000, lower_inc=False, upper_inc=False)
    assert tr_both == pgd.types.Range(
        lower=pre_1970, upper=plus_two_utc, lower_inc=False, upper_inc=True
    )
    assert tr_hi == pgd.types.Range(lower=plus_two_utc, upper=None, lower_inc=True, upper_inc=False)
    assert isinstance(tr_empty, pgd.types.Range)
    assert tr_empty.empty is True

    # Empty ANY($1) array must return 0 rows cleanly (no syntax error / no type ambiguity)
    q_empty_any = (
        pgd.select(DoorEvent)
        .where(DoorEvent.door_event_id.in_any([]))
        .tag("codecs.empty_any_array")
    )
    assert await pg_db.all(q_empty_any) == []

    # SQL-injection payload binds safely as a binary parameter (zero raw SQL execution)
    q_sqli = (
        pgd.select(DoorEvent)
        .where(DoorEvent.badge_code == SQLI_PAYLOAD)
        .tag("codecs.sqli_bound_where")
    )
    by_where = await pg_db.all(q_sqli)
    assert [r.door_event_id for r in by_where] == [r2.door_event_id]

    by_like = await pg_db.all(
        pgd.select(DoorEvent)
        .columns(DoorEvent.door_event_id, DoorEvent.badge_code)
        .where(DoorEvent.badge_code.like(SQLI_PAYLOAD))
    )
    assert by_like == [(r2.door_event_id, SQLI_PAYLOAD)]


async def test_unrepresentable_numeric_and_timestamptz_rejected(dorm_db: TestDB) -> None:
    dorm, rooms, _ = await seed_lisbon(dorm_db)

    # Naive datetime rejected at encode time before hitting the wire
    with pytest.raises(TypeError, match="timezone-aware"):
        await dorm_db.execute(
            pgd.insert(DoorEvent).values(
                DoorEvent(
                    scanned_at=datetime(2026, 1, 1, 0, 0, 0),
                    dormitory_id=dorm.dormitory_id,
                    room_id=rooms[0].room_id,
                    badge_code="naive",
                    species_type_id=Species.SAVANNA,
                    granted=True,
                    weight_kg=1000.0,
                    tariff_eur=Decimal("0.00"),
                )
            )
        )

    # PostgreSQL arbitrary-precision NUMERIC (>28 digits) and NaN / ±Infinity round-trip losslessly
    huge = Decimal(10**30) + Decimal("0.0000000000000001")
    [(got_huge,)] = await dorm_db.all(pgd.select_expr(pgd.lit(huge, pg_type="numeric")))
    assert got_huge == huge

    [(got_nan,)] = await dorm_db.all(pgd.select_expr(pgd.cast(pgd.lit("NaN"), Decimal)))
    assert isinstance(got_nan, Decimal)
    assert got_nan.is_nan()

    [(got_pinf,)] = await dorm_db.all(pgd.select_expr(pgd.cast(pgd.lit("Infinity"), Decimal)))
    assert got_pinf == Decimal("Infinity")

    [(got_ninf,)] = await dorm_db.all(pgd.select_expr(pgd.cast(pgd.lit("-Infinity"), Decimal)))
    assert got_ninf == Decimal("-Infinity")

    # PostgreSQL DATE / TIMESTAMP / TIMESTAMPTZ 'infinity' and '-infinity' round-trip losslessly
    [(d_pos, d_neg, ts_pos, ts_neg, tz_pos, tz_neg)] = await dorm_db.all(
        pgd.select_expr(
            pgd.cast(pgd.lit("infinity"), date),
            pgd.cast(pgd.lit("-infinity"), date),
            pgd.cast(pgd.lit("infinity"), pgd.types.Timestamp),
            pgd.cast(pgd.lit("-infinity"), pgd.types.Timestamp),
            pgd.cast(pgd.lit("infinity"), datetime),
            pgd.cast(pgd.lit("-infinity"), datetime),
        )
    )
    assert d_pos is pgd.enums.PgInfinity.POSITIVE
    assert d_neg is pgd.enums.PgInfinity.NEGATIVE
    assert ts_pos is pgd.enums.PgInfinity.POSITIVE
    assert ts_neg is pgd.enums.PgInfinity.NEGATIVE
    assert tz_pos is pgd.enums.PgInfinity.POSITIVE
    assert tz_neg is pgd.enums.PgInfinity.NEGATIVE

    [(rt_d_pos, rt_d_neg, rt_ts_pos, rt_tz_neg, inf_arr, inf_rng)] = await dorm_db.all(
        pgd.select_expr(
            pgd.lit(pgd.enums.PgInfinity.POSITIVE, pg_type="date"),
            pgd.lit(pgd.enums.PgInfinity.NEGATIVE, pg_type="date"),
            pgd.lit(pgd.enums.PgInfinity.POSITIVE, pg_type="timestamp"),
            pgd.lit(pgd.enums.PgInfinity.NEGATIVE, pg_type="timestamptz"),
            pgd.lit(
                [pgd.enums.PgInfinity.NEGATIVE, pgd.enums.PgInfinity.POSITIVE],
                pg_type="timestamptz[]",
            ),
            pgd.lit(
                pgd.types.Range(lower=date(2026, 1, 1), upper=pgd.enums.PgInfinity.POSITIVE),
                pg_type="daterange",
            ),
        )
    )
    assert rt_d_pos is pgd.enums.PgInfinity.POSITIVE
    assert rt_d_neg is pgd.enums.PgInfinity.NEGATIVE
    assert rt_ts_pos is pgd.enums.PgInfinity.POSITIVE
    assert rt_tz_neg is pgd.enums.PgInfinity.NEGATIVE
    assert inf_arr == [pgd.enums.PgInfinity.NEGATIVE, pgd.enums.PgInfinity.POSITIVE]
    assert inf_rng == pgd.types.Range(lower=date(2026, 1, 1), upper=pgd.enums.PgInfinity.POSITIVE)

    # Native CIDR (IPv4Network / IPv6Network) round-trip + network containment operators
    net_v4 = IPv4Network("10.0.0.0/8")
    sub_v4 = IPv4Network("10.20.0.0/16")
    net_v6 = IPv6Network("2001:db8::/32")
    host_v4 = IPv4Address("10.20.1.5")
    [(got_v4, got_v6, got_cidrs, c1, c2, c3, c4)] = await dorm_db.all(
        pgd.select_expr(
            pgd.lit(net_v4, pg_type="cidr"),
            pgd.lit(net_v6, pg_type="cidr"),
            pgd.lit([net_v4, sub_v4], pg_type="cidr[]"),
            pgd.lit(sub_v4, pg_type="cidr").inet_contained_by(net_v4),
            pgd.lit(net_v4, pg_type="cidr").inet_contained_by_or_eq(net_v4),
            pgd.lit(net_v4, pg_type="cidr").inet_contains(sub_v4),
            pgd.lit(net_v4, pg_type="inet").inet_contains_or_eq(host_v4),
        )
    )
    assert got_v4 == net_v4
    assert isinstance(got_v4, IPv4Network)
    assert got_v6 == net_v6
    assert isinstance(got_v6, IPv6Network)
    assert got_cidrs == [net_v4, sub_v4]
    assert (c1, c2, c3, c4) == (True, True, True, True)


class _PayloadModel(BaseModel):
    label: str = "default"
    count: int = 0


@dataclass(frozen=True, kw_only=True, slots=True)
class _PayloadDc:
    key: str
    active: bool


class _UpperText(pgd.types.TypeDecorator[str, str]):
    impl = "text"

    def process_bind_param(self, value: str) -> str:
        return value.upper()

    def process_result_value(self, value: str) -> str:
        return value.lower()


async def test_extended_codecs_type_decorator_typed_json_and_text_fallback(
    pg_db: TestDB,
) -> None:
    # Extended binary scalar/array/network codecs over select_expr
    [(f4, d, t, span, ip4, ip6, net4, net6, d_range, dates, ips)] = await pg_db.all(
        pgd.select_expr(
            pgd.lit(1.5, pg_type="float4"),
            pgd.lit(date(2026, 11, 28), pg_type="date"),
            pgd.lit(time(14, 30, 15, 123456), pg_type="time"),
            pgd.lit(
                timedelta(days=3, hours=4, minutes=5, seconds=6, microseconds=789),
                pg_type="interval",
            ),
            pgd.lit(IPv4Address("192.168.1.42"), pg_type="inet"),
            pgd.lit(IPv6Address("2001:db8::1"), pg_type="inet"),
            pgd.lit(IPv4Interface("10.0.0.5/24"), pg_type="inet"),
            pgd.lit(IPv6Interface("fe80::1/64"), pg_type="inet"),
            pgd.lit(
                pgd.types.Range(lower=date(2026, 1, 1), upper=date(2026, 12, 31)),
                pg_type="daterange",
            ),
            pgd.lit([date(2025, 1, 1), date(2026, 6, 15)], pg_type="date[]"),
            pgd.lit([IPv4Address("127.0.0.1"), IPv4Address("10.1.2.3")], pg_type="inet[]"),
        )
    )
    assert f4 == pytest.approx(1.5)
    assert d == date(2026, 11, 28)
    assert t == time(14, 30, 15, 123456)
    assert span == timedelta(days=3, hours=4, minutes=5, seconds=6, microseconds=789)
    assert ip4 == IPv4Address("192.168.1.42")
    assert ip6 == IPv6Address("2001:db8::1")
    assert net4 == IPv4Interface("10.0.0.5/24")
    assert net6 == IPv6Interface("fe80::1/64")
    assert d_range == pgd.types.Range(lower=date(2026, 1, 1), upper=date(2026, 12, 31))
    assert dates == [date(2025, 1, 1), date(2026, 6, 15)]
    assert ips == [IPv4Address("127.0.0.1"), IPv4Address("10.1.2.3")]

    # Table-column hydration for TypeDecorator, CustomType, Inet/Cidr, ranges & arrays
    class ExtendedCodecRow(pgd.Table, schema="public"):
        extended_codec_row_id: pgd.Col[int] = pgd.pk()
        region_id: pgd.Col[int | None] = pgd.fk(
            Region, on_delete=pgd.enums.OnDelete.SET_NULL, default=None
        )
        decorated: pgd.Col[Annotated[str, _UpperText()] | None] = pgd.col()
        mac: pgd.Col[Annotated[str, pgd.types.CustomType(pg_type="macaddr")]] = pgd.col()
        raw_bytes: pgd.Col[bytes | None] = pgd.col(default=None)
        host_ip: pgd.Col[IPv4Address | IPv4Interface | None] = pgd.col(default=None)
        iface_ip: pgd.Col[IPv4Interface | None] = pgd.col(default=None)
        net_cidr: pgd.Col[IPv4Network | None] = pgd.col(default=None)
        ts_naive: pgd.Col[pgd.types.Timestamp | None] = pgd.col(default=None)
        date_rng_hi: pgd.Col[pgd.types.Range[date] | None] = pgd.col(default=None)
        date_rng_lo: pgd.Col[pgd.types.Range[date] | None] = pgd.col(default=None)
        int_rng: pgd.Col[pgd.types.Range[int] | None] = pgd.col(default=None)
        num_rng: pgd.Col[pgd.types.Range[Decimal] | None] = pgd.col(default=None)
        tstz_rng: pgd.Col[pgd.types.Range[datetime] | None] = pgd.col(default=None)
        uid: pgd.Col[UUID | None] = pgd.col(default=None)
        ratio: pgd.Col[float | None] = pgd.col(default=None)
        tags: pgd.Col[list[str] | None] = pgd.col(default=None)
        center: pgd.Col[Point | None] = pgd.col(default=None)
        bounds: pgd.Col[Box | None] = pgd.col(default=None, index=True)
        center_box: pgd.Col[Box | None] = pgd.generated(mode=pgd.enums.GeneratedMode.STORED)
        prefs: pgd.Col[_PayloadModel] = pgd.jsonb(default=pgd.ServerDefault(sql="'{}'::jsonb"))

        @classmethod
        def __generated__(cls) -> tuple[pgd.Generated, ...]:
            return (
                pgd.Generated(cls.center_box, pgd.func("box", cls.center, cls.center, returns=Box)),
            )

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (pgd.Exclude((cls.bounds, "&&"), using=pgd.enums.IndexMethod.GIST),)

    await pg_db.create_all(Region, ExtendedCodecRow)

    row = ExtendedCodecRow(
        decorated="MiXeD",
        mac="08:00:2b:01:02:03",
    )
    inserted = await pg_db.one(pgd.insert(ExtendedCodecRow).values(row).returning(ExtendedCodecRow))
    # TypeDecorator bound "MIXED" into PG and hydrated "mixed" back
    assert inserted.decorated == "mixed"
    assert inserted.mac == "08:00:2b:01:02:03"
    assert inserted.prefs == _PayloadModel(label="default", count=0)
    assert inserted.center is None
    assert inserted.bounds is None
    assert inserted.center_box is None

    # Verify TypeDecorator hydrates on .columns() AND actually stored uppercase in PostgreSQL
    hydrated_col = await pg_db.all(
        pgd.select(ExtendedCodecRow)
        .columns(ExtendedCodecRow.decorated)
        .where(ExtendedCodecRow.decorated == "mixed")
    )
    assert hydrated_col == [("mixed",)]
    raw_stored = await pg_db.all(
        pgd.select(ExtendedCodecRow)
        .columns(pgd.cast(ExtendedCodecRow.decorated, str))
        .where(ExtendedCodecRow.decorated == "mixed")
    )
    assert raw_stored == [("MIXED",)]

    # Verify TypeDecorator on in_any / ne_all / UPDATE / None
    found = await pg_db.all(
        pgd.select(ExtendedCodecRow).where(ExtendedCodecRow.decorated.in_any(["mixed", "other"]))
    )
    assert len(found) == 1
    assert found[0].decorated == "mixed"
    not_found = await pg_db.all(
        pgd.select(ExtendedCodecRow).where(ExtendedCodecRow.decorated.ne_all(["mixed"]))
    )
    assert not_found == []
    updated = await pg_db.one(
        pgd.update(ExtendedCodecRow)
        .set(decorated="NeW")
        .where(ExtendedCodecRow.extended_codec_row_id == inserted.extended_codec_row_id)
        .returning(ExtendedCodecRow)
    )
    assert updated.decorated == "new"
    updated_null = await pg_db.one(
        pgd.update(ExtendedCodecRow)
        .set(decorated=None)
        .where(ExtendedCodecRow.extended_codec_row_id == inserted.extended_codec_row_id)
        .returning(ExtendedCodecRow)
    )
    assert updated_null.decorated is None

    # Cold + warm SELECT of unknown/extension OID (`point`, `macaddr`) uses per-column text fallback
    q_point = pgd.select_expr(pgd.cast(pgd.lit("(1,2)"), "custom:point", returns=str))
    [(pt_cold,)] = await pg_db.all(q_point)
    [(pt_warm,)] = await pg_db.all(q_point)
    assert pt_cold == "(1,2)"
    assert pt_warm == "(1,2)"

    # AT TIME ZONE returns naive TIMESTAMP without time zone (OID 1114)
    ts_utc = datetime(2026, 6, 15, 12, 0, 0, tzinfo=UTC)
    [(naive_ts,)] = await pg_db.all(pgd.select_expr(pgd.lit(ts_utc).at_time_zone("UTC")))
    assert isinstance(naive_ts, datetime)
    assert naive_ts == datetime(2026, 6, 15, 12, 0, 0)
    assert naive_ts.tzinfo is None

    # Zero-hydration json() works cleanly on extended codecs & text-format columns
    raw_json = await pg_db.json(pgd.select(ExtendedCodecRow))
    assert b"08:00:2b:01:02:03" in raw_json

    # Nested Select.include() JSONB coercion for bytea, inet/interface, cidr, timestamp,
    # +/-infinity, int4range, numrange, tstzrange, uuid, float, and array columns
    reg = await pg_db.one(
        pgd.insert(Region).values(Region(code="EU", name="Europe")).returning(Region)
    )
    uid_val = uuid4()
    ts_lo = datetime(2026, 7, 1, 10, 0, tzinfo=UTC)
    ts_hi = datetime(2026, 7, 2, 10, 0, tzinfo=UTC)
    await pg_db.execute(
        pgd.insert(ExtendedCodecRow).values(
            ExtendedCodecRow(
                region_id=reg.region_id,
                decorated="AbC",
                mac="08:00:2b:01:02:04",
                raw_bytes=b"\x00\x01\xfe\xff",
                host_ip=IPv4Address("10.0.0.1"),
                iface_ip=IPv4Interface("10.0.0.5/24"),
                net_cidr=IPv4Network("10.0.0.0/8"),
                ts_naive=datetime(2026, 7, 2, 12, 30, 0),
                int_rng=pgd.types.Range(lower=1, upper=5),
                num_rng=pgd.types.Range(lower=Decimal("1.5"), upper=Decimal("9.5")),
                tstz_rng=pgd.types.Range(lower=ts_lo, upper=ts_hi),
                uid=uid_val,
                ratio=2.0,
                tags=["alpha", "beta"],
                center=Point(2.5, -1.5),
                bounds=Box.from_bounds(0, -5, 10, 10),
            )
        )
    )
    await pg_db.execute(
        pgd.update(ExtendedCodecRow)
        .set(
            date_rng_hi=pgd.lit(
                pgd.types.Range(lower=date(2026, 1, 1), upper=pgd.enums.PgInfinity.POSITIVE),
                pg_type="daterange",
            ),
            date_rng_lo=pgd.lit(
                pgd.types.Range(lower=pgd.enums.PgInfinity.NEGATIVE, upper=date(2026, 1, 2)),
                pg_type="daterange",
            ),
        )
        .where(ExtendedCodecRow.region_id == reg.region_id)
    )

    class _RegionWithExtended(BaseModel):
        region_id: int
        rows: list[ExtendedCodecRow]

    nested_reg = await pg_db.one(
        pgd.select(Region)
        .include(
            pgd.include(
                ExtendedCodecRow, alias="rows", order_by=ExtendedCodecRow.extended_codec_row_id
            )
        )
        .where(Region.region_id == reg.region_id)
        .into(_RegionWithExtended)
    )
    assert len(nested_reg.rows) == 1
    got = nested_reg.rows[0]
    assert got.raw_bytes == b"\x00\x01\xfe\xff"
    assert got.host_ip == IPv4Address("10.0.0.1")
    assert got.iface_ip == IPv4Interface("10.0.0.5/24")
    assert got.net_cidr == IPv4Network("10.0.0.0/8")
    assert got.ts_naive == datetime(2026, 7, 2, 12, 30, 0)
    assert got.date_rng_hi == pgd.types.Range(
        lower=date(2026, 1, 1), upper=pgd.enums.PgInfinity.POSITIVE
    )
    assert got.date_rng_lo == pgd.types.Range(
        lower=pgd.enums.PgInfinity.NEGATIVE, upper=date(2026, 1, 2)
    )
    assert got.int_rng == pgd.types.Range(lower=1, upper=5)
    assert got.num_rng == pgd.types.Range(lower=Decimal("1.5"), upper=Decimal("9.5"))
    assert got.tstz_rng == pgd.types.Range(lower=ts_lo, upper=ts_hi)
    assert got.uid == uid_val
    assert got.ratio == 2.0
    assert got.tags == ["alpha", "beta"]
    assert got.center == Point(2.5, -1.5)
    assert got.bounds == Box.from_bounds(0, -5, 10, 10)
    assert got.center_box == Box.from_bounds(2.5, -1.5, 2.5, -1.5)
    assert got.prefs == _PayloadModel(label="default", count=0)

    # Native Point/Box spatial predicates, KNN distance, batch UNNEST, Exclusion & zero drift
    knn_dist = InfixOp("<->", returns=float)
    overlap_hits = await pg_db.all(
        pgd.select(ExtendedCodecRow).where(
            ExtendedCodecRow.bounds.overlaps(Box.from_bounds(5, 0, 15, 15))
        )
    )
    assert len(overlap_hits) == 1
    assert overlap_hits[0].bounds == Box.from_bounds(0, -5, 10, 10)
    contains_pt = await pg_db.all(
        pgd.select(ExtendedCodecRow).where(ExtendedCodecRow.bounds.contains(Point(2.5, -1.5)))
    )
    assert len(contains_pt) == 1
    in_box = await pg_db.all(
        pgd.select(ExtendedCodecRow).where(
            ExtendedCodecRow.center.contained_by(Box.from_bounds(0, -5, 10, 10))
        )
    )
    assert len(in_box) == 1
    [(dist_val,)] = await pg_db.all(
        pgd.select(ExtendedCodecRow)
        .columns(ExtendedCodecRow.center.op(knn_dist, Point(5.5, 2.5)))
        .where(ExtendedCodecRow.center.is_not_null())
    )
    assert dist_val == pytest.approx(5.0)

    batch_geo = await pg_db.all(
        pgd.insert(ExtendedCodecRow)
        .values(
            [
                ExtendedCodecRow(
                    decorated="B1",
                    mac="08:00:2b:01:02:05",
                    center=Point(25, 25),
                    bounds=Box.from_bounds(20, 20, 30, 30),
                ),
                ExtendedCodecRow(
                    decorated="B2",
                    mac="08:00:2b:01:02:06",
                    center=Point(45, 45),
                    bounds=Box.from_bounds(40, 40, 50, 50),
                ),
            ],
        )
        .returning(ExtendedCodecRow)
    )
    assert [r.bounds for r in batch_geo] == [
        Box.from_bounds(20, 20, 30, 30),
        Box.from_bounds(40, 40, 50, 50),
    ]
    with pytest.raises(pgd.errors.ExclusionViolationError):
        await pg_db.execute(
            pgd.insert(ExtendedCodecRow).values(
                ExtendedCodecRow(
                    decorated="Overlap",
                    mac="08:00:2b:01:02:07",
                    bounds=Box.from_bounds(25, 25, 35, 35),
                )
            )
        )
    # Schema plan against live catalog confirms zero drift for point/box and jsonb ServerDefault
    plan = await pgdm.plan_migration(pg_db, pgd.Registry(Region, ExtendedCodecRow))
    assert plan.steps == ()


async def test_xmax_upsert_and_case_else_null_live(dorm_db: TestDB) -> None:
    [(rid1, created1)] = await dorm_db.all(
        pgd.insert(Region)
        .values(Region(code="XMAX", name="Initial"))
        .on_conflict_do_update(Region.code, name="Updated")
        .returning(Region.region_id, (xmax(Region) == 0).alias("created"))
    )
    [(rid2, created2)] = await dorm_db.all(
        pgd.insert(Region)
        .values(Region(code="XMAX", name="Initial"))
        .on_conflict_do_update(Region.code, name="Updated Again")
        .returning(Region.region_id, (xmax(Region) == 0).alias("created"))
    )
    assert rid1 == rid2
    assert created1 is True
    assert created2 is False

    r_alias = Region.alias("r")
    [(xm_val,)] = await dorm_db.all(
        pgd.select(r_alias).columns(xmax(r_alias)).where(r_alias.region_id == rid1)
    )
    assert isinstance(xm_val, int)

    shift = await dorm_db.one(
        pgd.insert(SecurityShift)
        .values(SecurityShift(shift_code="NIGHT-1"))
        .returning(SecurityShift)
    )
    closed = await dorm_db.one(
        pgd.update(SecurityShift)
        .set(closed_at=pgd.case((SecurityShift.shift_code == "NIGHT-1", pgd.fn.now()), else_=None))
        .where(SecurityShift.security_shift_id == shift.security_shift_id)
        .returning(SecurityShift)
    )
    assert closed.closed_at is not None
    reopened = await dorm_db.one(
        pgd.update(SecurityShift)
        .set(closed_at=pgd.case((SecurityShift.shift_code == "OTHER", pgd.fn.now()), else_=None))
        .where(SecurityShift.security_shift_id == shift.security_shift_id)
        .returning(SecurityShift)
    )
    assert reopened.closed_at is None


async def test_multirange_binary_decode_live(pg_db: TestDB) -> None:
    mr_int4 = await pg_db.scalar(
        pgd.select_expr(
            pgd.func.int4multirange(
                pgd.lit(pgd.types.Range(1, 3), pg_type="int4range"),
                pgd.lit(pgd.types.Range(10, 20), pg_type="int4range"),
            ).cast(Annotated[list[pgd.types.Range[int]], pgd.types.CustomType("int4multirange")])
        )
    )
    assert mr_int4 == [pgd.types.Range(1, 3), pgd.types.Range(10, 20)]

    mr_date = await pg_db.scalar(
        pgd.select_expr(
            pgd.func.datemultirange(
                pgd.lit(pgd.types.Range(date(2026, 1, 1), date(2026, 1, 5)), pg_type="daterange"),
            ).cast(Annotated[list[pgd.types.Range[date]], pgd.types.CustomType("datemultirange")])
        )
    )
    assert mr_date == [pgd.types.Range(date(2026, 1, 1), date(2026, 1, 5))]

    mr_lit = await pg_db.scalar(
        pgd.select_expr(
            pgd.lit([pgd.types.Range(1, 3), pgd.types.Range(10, 20)], pg_type="int4multirange")
        )
    )
    assert mr_lit == [pgd.types.Range(1, 3), pgd.types.Range(10, 20)]

    mr_empty = await pg_db.scalar(
        pgd.select_expr(
            pgd.func.int4multirange().cast(
                Annotated[list[pgd.types.Range[int]], pgd.types.CustomType("int4multirange")]
            )
        )
    )
    assert mr_empty == []
