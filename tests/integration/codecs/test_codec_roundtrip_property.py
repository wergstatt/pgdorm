"""Live-PG 18/19 Hypothesis property test for binary wire codec round-trip invariants."""

import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, timezone
from decimal import Decimal
from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network
from uuid import UUID

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

import pgdorm as pgd
from pgdorm.enums import PgInfinity
from pgdorm.model import Box, Point
from pgdorm.testing import TestDB

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]

_SAFE_TEXT_ST = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters=("\x00",)),
    max_size=48,
)

_HIGH_PREC_DECIMALS = st.builds(
    lambda sign, whole, frac: Decimal(f"{'-' if sign else ''}{whole}.{frac}"),
    sign=st.booleans(),
    whole=st.integers(min_value=0, max_value=10**45),
    frac=st.text(alphabet="0123456789", min_size=1, max_size=24),
)

_DECIMAL_ST = st.one_of(
    st.decimals(
        min_value=Decimal("-1e30"),
        max_value=Decimal("1e30"),
        allow_nan=False,
        allow_infinity=False,
    ),
    _HIGH_PREC_DECIMALS,
    st.sampled_from(
        [
            Decimal(0),
            Decimal("-0.00"),
            Decimal("0E-5"),
            Decimal("0E+5"),
            Decimal("-0E-3"),
            Decimal("1E+20"),
            Decimal("1E-12"),
            Decimal("0.00000001"),
            Decimal(10000),
            Decimal("10000.00"),
            Decimal("9" * 70 + "." + "1" * 20),
            Decimal("-" + "9" * 70 + "." + "9" * 20),
            Decimal("0." + "0" * 30 + "1"),
            Decimal("NaN"),
            Decimal("Infinity"),
            Decimal("-Infinity"),
        ]
    ),
)

_FINITE_DECIMAL_ST = st.decimals(
    min_value=Decimal("-1e18"),
    max_value=Decimal("1e18"),
    places=6,
    allow_nan=False,
    allow_infinity=False,
)

_JSON_SCALAR_ST = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-(2**53), max_value=2**53),
    st.floats(min_value=-1e12, max_value=1e12, allow_nan=False, allow_infinity=False),
    _SAFE_TEXT_ST,
)

_JSONB_ST: st.SearchStrategy[object] = st.recursive(
    _JSON_SCALAR_ST,
    lambda children: st.one_of(
        st.lists(children, max_size=4),
        st.dictionaries(_SAFE_TEXT_ST, children, max_size=4),
    ),
    max_leaves=12,
)

_TZ_OFFSETS = st.sampled_from(
    [
        UTC,
        timezone(timedelta(hours=-8)),
        timezone(timedelta(hours=-3, minutes=-30)),
        timezone(timedelta(hours=2)),
        timezone(timedelta(hours=5, minutes=30)),
        timezone(timedelta(hours=14)),
    ]
)

_DATE_ST = st.dates(min_value=date(1, 1, 1), max_value=date(9999, 12, 31))
_NAIVE_DT_ST = st.datetimes(min_value=datetime(1, 1, 1), max_value=datetime(9999, 12, 31))
_AWARE_DT_ST = st.builds(
    lambda dt, tz: dt.replace(tzinfo=tz),
    dt=st.datetimes(min_value=datetime(1900, 1, 1), max_value=datetime(2100, 12, 31)),
    tz=_TZ_OFFSETS,
)
_INF_ST = st.sampled_from([PgInfinity.POSITIVE, PgInfinity.NEGATIVE])


@dataclass(frozen=True, kw_only=True, slots=True)
class ScalarCase:
    i2: int
    i4: int
    i8: int
    flag: bool
    f8: float
    txt: str
    raw: bytes
    uid: UUID
    dec: Decimal
    jsb: object
    ip: IPv4Address | IPv6Address
    net: IPv4Network | IPv6Network
    pt: Point
    bx: Box
    xid: int
    tid: tuple[int, int]
    lsn: str


@dataclass(frozen=True, kw_only=True, slots=True)
class TemporalCase:
    dt: date | PgInfinity
    tm: time
    ts: datetime | PgInfinity
    tstz: datetime | PgInfinity
    iv: pgd.types.Interval | PgInfinity


@dataclass(frozen=True, kw_only=True, slots=True)
class CompoundCase:
    int4_r: pgd.types.Range[int]
    int8_r: pgd.types.Range[int]
    date_r: pgd.types.Range[date]
    num_r: pgd.types.Range[Decimal]
    tstz_r: pgd.types.Range[datetime]
    i4_arr: list[int | None]
    txt_arr: list[str | None]
    uid_arr: list[UUID | None]
    dec_arr: list[Decimal | None]
    bool_arr: list[bool | None]
    bytea_arr: list[bytes | None]
    date_arr: list[date | PgInfinity | None]


def _build_range[T: (int, date, Decimal, datetime)](
    elem_st: st.SearchStrategy[T],
    *,
    normalize_cmp: Callable[[T], T] | None = None,
) -> st.SearchStrategy[pgd.types.Range[T]]:
    def _make(
        is_empty: bool,
        has_lo: bool,
        has_hi: bool,
        a: T,
        b: T,
        lo_inc: bool,
        hi_inc: bool,
    ) -> pgd.types.Range[T]:
        if is_empty:
            return pgd.types.Range(empty=True, lower_inc=False, upper_inc=False)
        lo_val: T | None = None
        hi_val: T | None = None
        if has_lo and has_hi:
            ka = normalize_cmp(a) if normalize_cmp is not None else a
            kb = normalize_cmp(b) if normalize_cmp is not None else b
            lo_val, hi_val = (a, b) if ka <= kb else (b, a)
        elif has_lo:
            lo_val = a
        elif has_hi:
            hi_val = b
        return pgd.types.Range(
            lower=lo_val,
            upper=hi_val,
            lower_inc=lo_inc if lo_val is not None else False,
            upper_inc=hi_inc if hi_val is not None else False,
        )

    return st.builds(
        _make,
        is_empty=st.sampled_from([True, False, False, False]),
        has_lo=st.booleans(),
        has_hi=st.booleans(),
        a=elem_st,
        b=elem_st,
        lo_inc=st.booleans(),
        hi_inc=st.booleans(),
    )


def _canon_discrete_int_range(rng: pgd.types.Range[int]) -> pgd.types.Range[int]:
    if rng.empty:
        return pgd.types.Range(empty=True, lower_inc=False, upper_inc=False)
    lo = None if rng.lower is None else (rng.lower if rng.lower_inc else rng.lower + 1)
    hi = None if rng.upper is None else (rng.upper + 1 if rng.upper_inc else rng.upper)
    if lo is not None and hi is not None and lo >= hi:
        return pgd.types.Range(empty=True, lower_inc=False, upper_inc=False)
    return pgd.types.Range(lower=lo, upper=hi, lower_inc=lo is not None, upper_inc=False)


def _canon_discrete_date_range(rng: pgd.types.Range[date]) -> pgd.types.Range[date]:
    if rng.empty:
        return pgd.types.Range(empty=True, lower_inc=False, upper_inc=False)
    lo = (
        None
        if rng.lower is None
        else (rng.lower if rng.lower_inc else rng.lower + timedelta(days=1))
    )
    hi = (
        None
        if rng.upper is None
        else (rng.upper + timedelta(days=1) if rng.upper_inc else rng.upper)
    )
    if lo is not None and hi is not None and lo >= hi:
        return pgd.types.Range(empty=True, lower_inc=False, upper_inc=False)
    return pgd.types.Range(lower=lo, upper=hi, lower_inc=lo is not None, upper_inc=False)


def _canon_continuous_range[T](
    rng: pgd.types.Range[T], *, normalize: Callable[[T], T] | None = None
) -> pgd.types.Range[T]:
    if rng.empty:
        return pgd.types.Range(empty=True, lower_inc=False, upper_inc=False)
    lo = normalize(rng.lower) if normalize is not None and rng.lower is not None else rng.lower
    hi = normalize(rng.upper) if normalize is not None and rng.upper is not None else rng.upper
    if lo is not None and hi is not None and lo == hi and not (rng.lower_inc and rng.upper_inc):
        return pgd.types.Range(empty=True, lower_inc=False, upper_inc=False)
    return pgd.types.Range(
        lower=lo,
        upper=hi,
        lower_inc=rng.lower_inc if lo is not None else False,
        upper_inc=rng.upper_inc if hi is not None else False,
    )


def _assert_decimal_eq(actual: object, expected: Decimal) -> None:
    assert isinstance(actual, Decimal)
    if expected.is_nan():
        assert actual.is_nan()
    elif expected.is_infinite():
        assert actual == expected
    else:
        assert actual == expected


def _assert_float_eq(actual: object, expected: float) -> None:
    assert isinstance(actual, float)
    if math.isnan(expected):
        assert math.isnan(actual)
    elif expected == 0.0:
        assert actual == 0.0
        assert math.copysign(1.0, actual) == math.copysign(1.0, expected)
    else:
        assert actual == expected


def _assert_jsonb_eq(actual: object, expected: object) -> None:
    if isinstance(expected, bool) or isinstance(actual, bool):
        assert actual is expected
    elif isinstance(expected, float) and isinstance(actual, (int, float)):
        assert math.isclose(float(actual), expected, rel_tol=1e-12, abs_tol=1e-12)
    elif isinstance(expected, list):
        assert isinstance(actual, list)
        assert len(actual) == len(expected)
        for a, e in zip(actual, expected, strict=True):
            _assert_jsonb_eq(a, e)
    elif isinstance(expected, dict):
        assert isinstance(actual, dict)
        assert set(actual.keys()) == set(expected.keys())
        for k, v in expected.items():
            _assert_jsonb_eq(actual[k], v)
    else:
        assert actual == expected


_FINITE_COORD_ST = st.floats(
    min_value=-1e6, max_value=1e6, allow_nan=False, allow_infinity=False
).map(lambda v: 0.0 if v == 0.0 else v)

_SCALAR_CASE_ST = st.builds(
    ScalarCase,
    i2=st.integers(min_value=-(2**15), max_value=2**15 - 1),
    i4=st.integers(min_value=-(2**31), max_value=2**31 - 1),
    i8=st.integers(min_value=-(2**63), max_value=2**63 - 1),
    flag=st.booleans(),
    f8=st.floats(allow_nan=True, allow_infinity=True),
    txt=_SAFE_TEXT_ST,
    raw=st.binary(max_size=48),
    uid=st.uuids(),
    dec=_DECIMAL_ST,
    jsb=_JSONB_ST,
    ip=st.one_of(st.ip_addresses(v=4), st.ip_addresses(v=6)),
    net=st.one_of(
        st.builds(
            lambda ip, pfx: IPv4Network((ip, pfx), strict=False),
            ip=st.ip_addresses(v=4),
            pfx=st.integers(0, 32),
        ),
        st.builds(
            lambda ip, pfx: IPv6Network((ip, pfx), strict=False),
            ip=st.ip_addresses(v=6),
            pfx=st.integers(0, 128),
        ),
    ),
    pt=st.builds(Point, _FINITE_COORD_ST, _FINITE_COORD_ST),
    bx=st.builds(
        lambda x1, y1, x2, y2: Box(
            Point(max(x1, x2), max(y1, y2)), Point(min(x1, x2), min(y1, y2))
        ),
        _FINITE_COORD_ST,
        _FINITE_COORD_ST,
        _FINITE_COORD_ST,
        _FINITE_COORD_ST,
    ),
    xid=st.integers(min_value=0, max_value=(1 << 64) - 1),
    tid=st.tuples(st.integers(0, (1 << 32) - 1), st.integers(0, (1 << 16) - 1)),
    lsn=st.builds(
        lambda hi, lo: f"{hi:X}/{lo:X}",
        st.integers(0, 0xFFFFFFFF),
        st.integers(0, 0xFFFFFFFF),
    ),
)

_TEMPORAL_CASE_ST = st.builds(
    TemporalCase,
    dt=st.one_of(_DATE_ST, _INF_ST),
    tm=st.times(),
    ts=st.one_of(_NAIVE_DT_ST, _INF_ST),
    tstz=st.one_of(_AWARE_DT_ST, _INF_ST),
    iv=st.one_of(
        st.builds(
            pgd.types.Interval,
            months=st.integers(min_value=-1200, max_value=1200),
            days=st.integers(min_value=-36_500, max_value=36_500),
            microseconds=st.integers(min_value=-86_400_000_000, max_value=86_400_000_000),
        ),
        _INF_ST,
    ),
)

_SAFE_INT4_BOUND = st.integers(min_value=-(2**31) + 2, max_value=2**31 - 3)
_SAFE_INT8_BOUND = st.integers(min_value=-(2**63) + 2, max_value=2**63 - 3)
_SAFE_DATE_BOUND = st.dates(min_value=date(2, 1, 1), max_value=date(9998, 12, 30))

_COMPOUND_CASE_ST = st.builds(
    CompoundCase,
    int4_r=_build_range(_SAFE_INT4_BOUND),
    int8_r=_build_range(_SAFE_INT8_BOUND),
    date_r=_build_range(_SAFE_DATE_BOUND),
    num_r=_build_range(_FINITE_DECIMAL_ST),
    tstz_r=_build_range(_AWARE_DT_ST, normalize_cmp=lambda d: d.astimezone(UTC)),
    i4_arr=st.lists(st.one_of(st.none(), st.integers(-(2**31), 2**31 - 1)), max_size=6),
    txt_arr=st.lists(st.one_of(st.none(), _SAFE_TEXT_ST), max_size=6),
    uid_arr=st.lists(st.one_of(st.none(), st.uuids()), max_size=5),
    dec_arr=st.lists(st.one_of(st.none(), _FINITE_DECIMAL_ST), max_size=5),
    bool_arr=st.lists(st.one_of(st.none(), st.booleans()), max_size=6),
    bytea_arr=st.lists(st.one_of(st.none(), st.binary(max_size=16)), max_size=5),
    date_arr=st.lists(st.one_of(st.none(), _DATE_ST, _INF_ST), max_size=5),
)


@settings(
    max_examples=30,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(case=_SCALAR_CASE_ST)
async def test_scalar_and_jsonb_binary_roundtrip_property(
    dorm_db: TestDB,
    case: ScalarCase,
) -> None:
    row = await dorm_db.one(
        pgd.select_expr(
            pgd.lit(case.i2, pg_type="int2"),
            pgd.lit(case.i4, pg_type="int4"),
            pgd.lit(case.i8, pg_type="int8"),
            pgd.lit(case.flag, pg_type="bool"),
            pgd.lit(case.f8, pg_type="float8"),
            pgd.lit(case.txt, pg_type="text"),
            pgd.lit(case.raw, pg_type="bytea"),
            pgd.lit(case.uid, pg_type="uuid"),
            pgd.lit(case.dec, pg_type="numeric"),
            pgd.lit(case.jsb, pg_type="jsonb"),
            pgd.lit(case.ip, pg_type="inet"),
            pgd.lit(case.net, pg_type="cidr"),
            pgd.lit(case.pt, pg_type="point"),
            pgd.lit(case.bx, pg_type="box"),
            pgd.lit(case.xid, pg_type="xid8"),
            pgd.lit(case.tid, pg_type="tid"),
            pgd.lit(case.lsn, pg_type="pg_lsn"),
            pgd.lit(None, pg_type="int4"),
            pgd.lit(None, pg_type="text"),
            pgd.lit(None, pg_type="jsonb"),
        )
    )
    assert row[0] == case.i2
    assert row[1] == case.i4
    assert row[2] == case.i8
    assert row[3] is case.flag
    _assert_float_eq(row[4], case.f8)
    assert row[5] == case.txt
    assert row[6] == case.raw
    assert row[7] == case.uid
    _assert_decimal_eq(row[8], case.dec)
    _assert_jsonb_eq(row[9], case.jsb)
    assert row[10] == case.ip
    assert row[11] == case.net
    assert row[12] == case.pt
    assert row[13] == case.bx
    assert row[14] == case.xid
    assert row[15] == case.tid
    assert row[16] == case.lsn
    assert row[17] is None
    assert row[18] is None
    assert row[19] is None


@settings(
    max_examples=30,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(case=_TEMPORAL_CASE_ST)
async def test_temporal_and_infinity_binary_roundtrip_property(
    dorm_db: TestDB,
    case: TemporalCase,
) -> None:
    dt, tm, ts, tstz, iv, null_ts = await dorm_db.one(
        pgd.select_expr(
            pgd.lit(case.dt, pg_type="date"),
            pgd.lit(case.tm, pg_type="time"),
            pgd.lit(case.ts, pg_type="timestamp"),
            pgd.lit(case.tstz, pg_type="timestamptz"),
            pgd.lit(case.iv, pg_type="interval"),
            pgd.lit(None, pg_type="timestamptz"),
        )
    )
    assert dt == case.dt
    assert tm == case.tm
    assert ts == case.ts
    expected_tstz = case.tstz.astimezone(UTC) if isinstance(case.tstz, datetime) else case.tstz
    assert tstz == expected_tstz
    if isinstance(case.iv, PgInfinity):
        assert iv is case.iv
    elif case.iv.months == 0:
        expected_td = timedelta(days=case.iv.days, microseconds=case.iv.microseconds)
        if isinstance(iv, timedelta):
            assert iv == expected_td
        else:
            assert isinstance(iv, pgd.types.Interval)
            assert iv.months == 0
            assert timedelta(days=iv.days, microseconds=iv.microseconds) == expected_td
    else:
        assert iv == case.iv
    assert null_ts is None


@settings(
    max_examples=25,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(case=_COMPOUND_CASE_ST)
async def test_ranges_and_arrays_binary_roundtrip_property(
    dorm_db: TestDB,
    case: CompoundCase,
) -> None:
    row = await dorm_db.one(
        pgd.select_expr(
            pgd.lit(case.int4_r, pg_type="int4range"),
            pgd.lit(case.int8_r, pg_type="int8range"),
            pgd.lit(case.date_r, pg_type="daterange"),
            pgd.lit(case.num_r, pg_type="numrange"),
            pgd.lit(case.tstz_r, pg_type="tstzrange"),
            pgd.lit(case.i4_arr, pg_type="int4[]"),
            pgd.lit(case.txt_arr, pg_type="text[]"),
            pgd.lit(case.uid_arr, pg_type="uuid[]"),
            pgd.lit(case.dec_arr, pg_type="numeric[]"),
            pgd.lit(case.bool_arr, pg_type="bool[]"),
            pgd.lit(case.bytea_arr, pg_type="bytea[]"),
            pgd.lit(case.date_arr, pg_type="date[]"),
            pgd.lit(None, pg_type="int4[]"),
            pgd.lit(None, pg_type="int4range"),
        )
    )
    assert row[0] == _canon_discrete_int_range(case.int4_r)
    assert row[1] == _canon_discrete_int_range(case.int8_r)
    assert row[2] == _canon_discrete_date_range(case.date_r)
    assert row[3] == _canon_continuous_range(case.num_r)
    assert row[4] == _canon_continuous_range(case.tstz_r, normalize=lambda d: d.astimezone(UTC))
    assert row[5] == case.i4_arr
    assert row[6] == case.txt_arr
    assert row[7] == case.uid_arr
    assert row[8] == case.dec_arr
    assert row[9] == case.bool_arr
    assert row[10] == case.bytea_arr
    assert row[11] == case.date_arr
    assert row[12] is None
    assert row[13] is None
