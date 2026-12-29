"""Unit tests for release-build guard and direct scalar/IR validator constructors."""

import os
import uuid

import pytest

import pgdorm as pgd
from bench.metrics import ensure_release_pgdorm
from pgdorm.model import PgType
from tests.test_support.dorm import Region


@pytest.mark.unit
def test_ensure_release_guard_respects_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PGDORM_BENCH_ALLOW_DEBUG", raising=False)
    ensure_release_pgdorm(allow_debug=True)
    assert os.environ.get("PGDORM_BENCH_ALLOW_DEBUG") == "1"


@pytest.mark.unit
def test_new_uuidv7_stdlib_monotonic() -> None:
    generated = [pgd.new_uuidv7() for _ in range(32)]
    for u in generated:
        assert isinstance(u, uuid.UUID)
        assert u.version == 7
        assert u.is_safe is uuid.SafeUUID.unknown
        assert uuid.UUID(bytes=u.bytes) == u
        assert uuid.UUID(int=u.int) == u
    assert generated == sorted(generated)
    assert pgd.uuidv7(client_generated=True).client_factory is uuid.uuid7


@pytest.mark.unit
def test_ir_validator_exports_and_temporal_type_aliases() -> None:
    assert pgd.InfixOp("=", returns=bool).symbol == "="
    with pytest.raises(pgd.errors.SchemaLintError, match="operator"):
        pgd.InfixOp("invalid op", returns=bool)

    idx_ok = pgd.Index(Region.code, with_={"fillfactor": 80, "fastupdate": True, "mode": "fast"})
    assert dict(idx_ok.storage_params) == {
        "fillfactor": "80",
        "fastupdate": "true",
        "mode": "'fast'",
    }
    with pytest.raises(pgd.errors.SchemaLintError, match="storage parameter"):
        pgd.Index(Region.code, with_={"Bad-Key": "1"})

    assert pgd.types.CustomType("vector(1536)").pg_type == "vector(1536)"
    with pytest.raises(pgd.errors.SchemaLintError, match="type"):
        pgd.types.CustomType("not;valid")

    assert PgType.parse("time without time zone").canonical == "time"
    assert PgType.parse("timestamp without time zone").canonical == "timestamp"
    assert PgType.parse("timestamp with time zone").canonical == "timestamptz"


@pytest.mark.unit
def test_pg_codecs_normalization_validation_and_copy_fastpaths() -> None:
    import importlib
    from datetime import UTC, date, datetime, time
    from decimal import Decimal
    from enum import Enum, IntEnum, StrEnum
    from ipaddress import (
        IPv4Address,
        IPv4Interface,
        IPv4Network,
        IPv6Address,
        IPv6Interface,
        IPv6Network,
    )
    from uuid import UUID

    from pgdorm.enums import PgInfinity
    from pgdorm.model import Box, Interval, Point, Range

    pc = importlib.import_module("pgdorm.runtime._primitives._pg_codecs")
    oids = importlib.import_module("pgdorm.runtime._primitives._codecs_oids")

    class _Color(Enum):
        RED = "red"

    class _Num(IntEnum):
        ONE = 1

    class _Txt(StrEnum):
        HI = "hi"

    # Scalar happy paths + enum/string/bytes conversions
    assert pc.normalize_param(None, oids.OID_TEXT) is pc._NULL_SINGLETONS[oids.OID_TEXT]
    assert pc.normalize_param(None, 0) is None
    assert pc.normalize_param(_Num.ONE, oids.OID_INT4) == 1
    hi_txt = pc.normalize_param(_Txt.HI, oids.OID_TEXT)
    assert isinstance(hi_txt, pc._TypedText)
    assert hi_txt.value == "hi"
    assert pc.normalize_param(bytearray(b"ab"), oids.OID_BYTEA) == b"ab"
    assert pc.normalize_param(Decimal("1.5"), oids.OID_NUMERIC) == Decimal("1.5")
    assert pc.normalize_param(3, oids.OID_NUMERIC) == Decimal(3)
    assert pc.normalize_param(42, oids.OID_OID) == 42
    for u_oid in (oids.OID_XID, oids.OID_XID8, oids.OID_OID8):
        u_wrap = pc.normalize_param(42, u_oid)
        assert isinstance(u_wrap, pc._PgU64)
        assert u_wrap.value == 42
    u = UUID("0190a1b2-c3d4-7e5f-8901-23456789abcd")
    assert pc.normalize_param(str(u), oids.OID_UUID) == u
    for inf_oid in (oids.OID_DATE, oids.OID_TIMESTAMP, oids.OID_TIMESTAMPTZ, oids.OID_INTERVAL):
        pos_w = pc.normalize_param(PgInfinity.POSITIVE, inf_oid)
        neg_w = pc.normalize_param(PgInfinity.NEGATIVE, inf_oid)
        assert isinstance(pos_w, pc._InfBase)
        assert pos_w.positive is True
        assert isinstance(neg_w, pc._InfBase)
        assert neg_w.positive is False
    naive_ts = pc.normalize_param(datetime(2026, 1, 1, tzinfo=UTC), oids.OID_TIMESTAMP)
    assert isinstance(naive_ts, datetime)
    assert naive_ts.tzinfo is None
    assert pc.normalize_param(
        Interval(months=1, days=2, microseconds=3), oids.OID_INTERVAL
    ) == Interval(months=1, days=2, microseconds=3)
    assert pc.normalize_param("10.0.0.1", oids.OID_INET) == IPv4Address("10.0.0.1")
    assert pc.normalize_param("2001:db8::1", oids.OID_INET) == IPv6Address("2001:db8::1")
    assert pc.normalize_param("10.0.0.1/24", oids.OID_INET) == IPv4Interface("10.0.0.1/24")
    assert pc.normalize_param("2001:db8::1/64", oids.OID_INET) == IPv6Interface("2001:db8::1/64")
    assert pc.normalize_param("10.0.0.0/8", oids.OID_CIDR) == IPv4Network("10.0.0.0/8")
    assert pc.normalize_param("2001:db8::/32", oids.OID_CIDR) == IPv6Network("2001:db8::/32")
    lsn_i = pc.normalize_param(0x1600000001, oids.OID_PG_LSN)
    lsn_s = pc.normalize_param("16/1", oids.OID_PG_LSN)
    assert isinstance(lsn_i, pc._PgLsn)
    assert lsn_i.value == 0x1600000001
    assert isinstance(lsn_s, pc._PgLsn)
    assert lsn_s.value == 0x1600000001
    assert pc.normalize_param("(1.5, 2.5)", oids.OID_POINT) == Point(1.5, 2.5)
    assert pc.normalize_param("((3,4),(1,2))", oids.OID_BOX) == Box(
        Point(3.0, 4.0), Point(1.0, 2.0)
    )
    assert isinstance(pc.normalize_param(b'{"a":1}', oids.OID_JSON), pc._RawJsonBytes)
    assert isinstance(pc.normalize_param(b'{"a":1}', oids.OID_JSONB), pc._RawJsonbBytes)
    mr = pc.normalize_param([Range(1, 5), Range(empty=True)], oids.OID_INT4MULTIRANGE)
    assert isinstance(mr, pc._MULTIRANGE_WRAPPERS[oids.OID_INT4MULTIRANGE])
    assert len(mr.items) == 2

    # Arrays: empty, all-None, nested uniform, nested mixed (leaf type mismatch)
    assert isinstance(pc.normalize_param([], oids.OID_INT4_ARRAY), pc._TypedArray)
    assert isinstance(pc.normalize_param([None, None], oids.OID_INT4_ARRAY), pc._TypedArray)
    assert isinstance(
        pc.normalize_param([date(2026, 1, 1), PgInfinity.POSITIVE], oids.OID_DATE_ARRAY),
        pc._TypedArray,
    )
    assert isinstance(
        pc.normalize_param([[date(2026, 1, 1)], [PgInfinity.POSITIVE]], oids.OID_DATE_ARRAY),
        pc._TypedArray,
    )
    int_2d = pc.normalize_param([[1, None], [2, 3]], oids.OID_INT4_ARRAY)
    assert isinstance(int_2d, pc._TypedArray)
    assert int_2d.items == [[1, None], [2, 3]]
    tid_arr = pc.normalize_param([(1, 2)], oids.OID_TID_ARRAY)
    assert isinstance(tid_arr, pc._TypedArray)
    assert isinstance(tid_arr.items[0], pc._PgTid)
    assert tid_arr.items[0].block == 1

    # Unknown OID formatting (Enum, nested list w/ None & Enum, dict, passthrough)
    assert pc.normalize_param(_Color.RED, 0) == "red"
    assert pc.normalize_param([_Color.RED, None, ['a"b\\c']], 0) == '{"red",NULL,{"a\\"b\\\\c"}}'
    assert pc.normalize_param({"k": 1}, 0) == '{"k":1}'
    assert pc.normalize_param(123, 0) == 123
    assert pc.normalize_params((), ()) is None
    assert pc.normalize_params((1, "x"), (oids.OID_INT4,)) == (1, "x")
    assert oids.oid_for_pg_type_name("int4[]") == oids.OID_INT4_ARRAY
    assert oids.oid_for_pg_type_name("text[][]") == oids.OID_TEXT_ARRAY
    assert oids.oid_for_pg_type_name("unknown_custom[]") == 0

    # Exhaustive validation errors across scalar, compound, and array normalizers
    bad_cases: list[tuple[object, int, type[Exception]]] = [
        (True, oids.OID_INT2, TypeError),
        (-32769, oids.OID_INT2, OverflowError),
        (32768, oids.OID_INT2, OverflowError),
        (True, oids.OID_INT4, TypeError),
        ("x", oids.OID_INT4, TypeError),
        (-(1 << 31) - 1, oids.OID_INT4, OverflowError),
        (1 << 31, oids.OID_INT4, OverflowError),
        (True, oids.OID_INT8, TypeError),
        (-(1 << 63) - 1, oids.OID_INT8, OverflowError),
        (1 << 63, oids.OID_INT8, OverflowError),
        (1, oids.OID_BOOL, TypeError),
        (123, oids.OID_TEXT, TypeError),
        ("not-bytes", oids.OID_BYTEA, TypeError),
        (True, oids.OID_FLOAT4, TypeError),
        ("x", oids.OID_FLOAT4, TypeError),
        (True, oids.OID_FLOAT8, TypeError),
        ("x", oids.OID_FLOAT8, TypeError),
        (True, oids.OID_NUMERIC, TypeError),
        ("x", oids.OID_NUMERIC, TypeError),
        (-1, oids.OID_OID, OverflowError),
        (1 << 32, oids.OID_OID, OverflowError),
        (-1, oids.OID_XID, ValueError),
        (1 << 32, oids.OID_XID, ValueError),
        (-1, oids.OID_XID8, OverflowError),
        (1 << 64, oids.OID_XID8, OverflowError),
        (-1, oids.OID_OID8, OverflowError),
        (1 << 64, oids.OID_OID8, OverflowError),
        ("bad-uuid", oids.OID_UUID, ValueError),
        (123, oids.OID_UUID, TypeError),
        (datetime(2026, 1, 1), oids.OID_DATE, TypeError),
        ("2026-01-01", oids.OID_DATE, TypeError),
        ("12:00", oids.OID_TIME, TypeError),
        (time(12, 0, tzinfo=UTC), oids.OID_TIME, TypeError),
        ("2026-01-01", oids.OID_TIMESTAMP, TypeError),
        ("2026-01-01", oids.OID_TIMESTAMPTZ, TypeError),
        (datetime(2026, 1, 1), oids.OID_TIMESTAMPTZ, TypeError),
        ("1 day", oids.OID_INTERVAL, TypeError),
        (123, oids.OID_INET, TypeError),
        ("ZZ/1", oids.OID_PG_LSN, ValueError),
        ("FFFFFFFFF/0", oids.OID_PG_LSN, ValueError),
        (True, oids.OID_PG_LSN, ValueError),
        (-1, oids.OID_PG_LSN, OverflowError),
        (1 << 64, oids.OID_PG_LSN, OverflowError),
        ([1, 2], oids.OID_TID, TypeError),
        ((1,), oids.OID_TID, ValueError),
        ((-1, 0), oids.OID_TID, OverflowError),
        ((1 << 32, 0), oids.OID_TID, OverflowError),
        ((0, -1), oids.OID_TID, OverflowError),
        ((0, 1 << 16), oids.OID_TID, OverflowError),
        ("bad", oids.OID_POINT, TypeError),
        (123, oids.OID_POINT, TypeError),
        ("bad", oids.OID_BOX, TypeError),
        (123, oids.OID_BOX, TypeError),
        ("not-range", oids.OID_INT4RANGE, TypeError),
        ("not-seq", oids.OID_INT4MULTIRANGE, TypeError),
        ("not-seq", oids.OID_INT4_ARRAY, TypeError),
    ]
    for bad_val, bad_oid, exc_cls in bad_cases:
        with pytest.raises(exc_cls):
            pc.normalize_param(bad_val, bad_oid)

    # prepare_copy_rows & prepare_copy_columns fast paths (native, tz, scalar, array, range)
    dt_utc = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    copy_cols = (
        oids.OID_BOOL,
        oids.OID_FLOAT8,
        oids.OID_INT2,
        oids.OID_INT4,
        oids.OID_INT8,
        oids.OID_TEXT,
        oids.OID_TEXT_ARRAY,
        oids.OID_DATE,
        oids.OID_TIMESTAMPTZ,
        oids.OID_NUMERIC,
        oids.OID_INT4RANGE,
    )
    rows = pc.prepare_copy_rows(
        [
            (
                True,
                1.5,
                1,
                2,
                3,
                "a",
                ["x"],
                date(2026, 1, 1),
                dt_utc,
                Decimal("1.5"),
                Range(1, 5),
            ),
            (
                None,
                2,
                _Num.ONE,
                _Num.ONE,
                _Num.ONE,
                _Txt.HI,
                [],
                PgInfinity.POSITIVE,
                PgInfinity.POSITIVE,
                3,
                None,
            ),
        ],
        copy_cols,
    )
    assert len(rows) == 2
    assert rows[1][0] is None
    assert rows[1][1] == 2.0
    assert rows[1][5] == "hi"
    assert isinstance(rows[1][7], pc._InfDate)
    assert isinstance(rows[1][8], pc._InfTimestamptz)
    assert rows[1][9] == Decimal(3)
    assert isinstance(rows[0][10], pc._RANGE_WRAPPERS[oids.OID_INT4RANGE])
    with pytest.raises(TypeError):
        pc.prepare_copy_rows([(1,)], (oids.OID_BOOL,))

    # prepare_copy_columns direct single-transpose path
    assert pc.prepare_copy_columns([], ()) == []
    assert pc.prepare_copy_columns([[]], (oids.OID_INT4,)) == []
    with pytest.raises(ValueError, match="Expected 1 columns per COPY batch"):
        pc.prepare_copy_columns([[1], [2]], (oids.OID_INT4,))
    col_out = pc.prepare_copy_columns(
        [
            [dt_utc, dt_utc],
            [Decimal("1.25"), Decimal("2.50")],
            [1, 2],
            [b'{"a":1}', b'{"b":2}'],
            [["alpha", "beta"], ["gamma", None]],
            [[10, 20], [30]],
        ],
        (
            oids.OID_TIMESTAMPTZ,
            oids.OID_NUMERIC,
            oids.OID_INT4,
            oids.OID_JSONB,
            oids.OID_TEXT_ARRAY,
            oids.OID_INT4_ARRAY,
        ),
    )
    assert len(col_out) == 2
    assert col_out[0][0] == dt_utc
    assert col_out[1][1] == Decimal("2.50")
    assert isinstance(col_out[0][3], pc._RawJsonbBytes)
    assert isinstance(col_out[0][4], pc._TypedArray)
    assert isinstance(col_out[1][4], pc._TypedArray)
    assert isinstance(col_out[0][5], pc._TypedArray)


@pytest.mark.unit
def test_pg_dumpers_and_loaders_text_and_binary_roundtrip() -> None:
    import importlib
    import struct
    from datetime import UTC, date, datetime, time, timedelta
    from decimal import Decimal

    from psycopg import pq
    from psycopg.adapt import AdaptersMap, PyFormat, Transformer

    from pgdorm.enums import PgInfinity
    from pgdorm.model import Box, Interval, Point, Range

    dc = importlib.import_module("pgdorm.runtime._primitives._driver_conn")
    pc = importlib.import_module("pgdorm.runtime._primitives._pg_codecs")
    pd_mod = importlib.import_module("pgdorm.runtime._primitives._pg_dumpers")
    pl = importlib.import_module("pgdorm.runtime._primitives._pg_loaders")
    oids = importlib.import_module("pgdorm.runtime._primitives._codecs_oids")

    amap = dc._template_adapters()
    assert isinstance(amap, AdaptersMap)
    tx = Transformer(amap)
    t_fmt, b_fmt = PyFormat.TEXT, PyFormat.BINARY
    pq_t, pq_b = pq.Format.TEXT, pq.Format.BINARY

    # Dumpers: TEXT + BINARY for every registered custom type
    samples: list[tuple[object, bytes | None]] = [
        (pc._InfDate(positive=True), b"infinity"),
        (pc._InfDate(positive=False), b"-infinity"),
        (pc._InfTimestamp(positive=True), b"infinity"),
        (pc._InfTimestamp(positive=False), b"-infinity"),
        (pc._InfTimestamptz(positive=True), b"infinity"),
        (pc._InfTimestamptz(positive=False), b"-infinity"),
        (pc._InfInterval(positive=True), b"infinity"),
        (pc._InfInterval(positive=False), b"-infinity"),
        (Interval(months=2, days=3, microseconds=4), b"2 mon 3 day 4 us"),
        (Interval(months=0, days=0, microseconds=0), b"0 us"),
        (Interval(months=1, days=0, microseconds=0), b"1 mon"),
        (Point(1.5, 2.5), b"(1.5,2.5)"),
        (Box(Point(3.0, 4.0), Point(1.0, 2.0)), b"((3.0,4.0),(1.0,2.0))"),
        (pc._PgTid(10, 2), b"(10,2)"),
        (pc._PgLsn(0x1600000001), b"16/1"),
        (pc._PgXid(42), b"42"),
        (pc._PgXid8(99), b"99"),
        (pc._PgOid8(77), b"77"),
        (pc._RawJsonBytes(b'{"a":1}'), b'{"a":1}'),
        (pc._RawJsonbBytes(b'{"a":1}'), b'{"a":1}'),
        (pc._TEXT_WRAPPERS[oids.OID_TEXT]("hello"), b"hello"),
        (pc._NULL_SINGLETONS[oids.OID_INT4], None),
    ]
    for obj, expected_txt in samples:
        assert tx.get_dumper(obj, t_fmt).dump(obj) == expected_txt
        bin_out = tx.get_dumper(obj, b_fmt).dump(obj)
        assert (bin_out is None) == (expected_txt is None)

    # Range & Multirange TEXT + BINARY dumpers (empty, unbounded, quoted elem, full)
    for r_val in (
        pc.normalize_param(Range(empty=True, lower_inc=False, upper_inc=False), oids.OID_INT4RANGE),
        pc.normalize_param(Range(None, 5, lower_inc=False, upper_inc=True), oids.OID_INT4RANGE),
        pc.normalize_param(Range(1, None, lower_inc=True, upper_inc=False), oids.OID_INT4RANGE),
        pc.normalize_param(
            Range(datetime(2026, 1, 1, 12, 0), datetime(2026, 1, 2, 12, 0)),
            oids.OID_TSRANGE,
        ),
    ):
        r_txt = tx.get_dumper(r_val, t_fmt).dump(r_val)
        r_bin = tx.get_dumper(r_val, b_fmt).dump(r_val)
        assert r_txt is not None
        assert r_bin is not None
        assert (
            tx.get_loader(
                oids.OID_INT4RANGE
                if isinstance(r_val, pc._RANGE_WRAPPERS[oids.OID_INT4RANGE])
                else oids.OID_TSRANGE,
                pq_b,
            ).load(r_bin)
            is not None
        )

    mr_val = pc.normalize_param([Range(1, 3), Range(5, 7)], oids.OID_INT4MULTIRANGE)
    mr_txt = tx.get_dumper(mr_val, t_fmt).dump(mr_val)
    mr_bin = tx.get_dumper(mr_val, b_fmt).dump(mr_val)
    assert mr_txt == b"{[1,3),[5,7)}"
    assert mr_bin is not None
    assert tx.get_loader(oids.OID_INT4MULTIRANGE, pq_b).load(mr_bin) == [Range(1, 3), Range(5, 7)]

    # Array TEXT + BINARY dumpers (empty, [[]], 2D, NULL/quoting, box[] ';' sep, ragged errors)
    txt_arr = pc._ARRAY_WRAPPERS[oids.OID_TEXT_ARRAY](
        [None, "plain", "NULL", "", 'a,"b"\\c', ["nested"]]
    )
    assert tx.get_dumper(txt_arr, t_fmt).dump(txt_arr) == (
        b'{NULL,plain,"NULL","","a,\\"b\\"\\\\c",{nested}}'
    )
    box_arr = pc._ARRAY_WRAPPERS[oids.OID_BOX_ARRAY](
        [Box(Point(1.0, 2.0), Point(0.0, 0.0)), Box(Point(3.0, 4.0), Point(2.0, 2.0))]
    )
    assert b";" in bytes(tx.get_dumper(box_arr, t_fmt).dump(box_arr) or b"")
    arr_2d = pc._ARRAY_WRAPPERS[oids.OID_INT4_ARRAY](
        [
            [pc.normalize_param(1, oids.OID_INT4), None],
            [pc.normalize_param(2, oids.OID_INT4), pc.normalize_param(3, oids.OID_INT4)],
        ]
    )
    assert tx.get_dumper(arr_2d, b_fmt).dump(arr_2d) is not None
    empty_2d = pc._ARRAY_WRAPPERS[oids.OID_INT4_ARRAY]([[]])
    assert tx.get_dumper(empty_2d, b_fmt).dump(empty_2d) == struct.pack("!iiI", 0, 0, oids.OID_INT4)
    assert pd_mod._array_dims_and_leaves([[[]], [[]]]) == ([], [])
    with pytest.raises(ValueError, match="Ragged"):
        pd_mod._array_dims_and_leaves([[1, 2], [3]])
    with pytest.raises(TypeError, match="Ragged"):
        pd_mod._array_dims_and_leaves([[1, 2], 3])
    with pytest.raises(ValueError, match="Ragged"):
        pd_mod._array_dims_and_leaves([[], [1, 2]])
    with pytest.raises(TypeError, match="Ragged"):
        pd_mod._array_dims_and_leaves([[], 1])
    with pytest.raises(ValueError, match="Ragged"):
        pd_mod._array_dims_and_leaves([[[]], [[1]]])

    # Loaders: date/time ISO formatters, tsvector npos==0, text loaders, range text, record bin
    assert pl.format_pg_date_days_iso(pl._PG_DATE_POS_INF) == "infinity"
    assert pl.format_pg_date_days_iso(pl._PG_DATE_NEG_INF) == "-infinity"
    assert pl.format_pg_date_days_iso(0) == "2000-01-01"
    assert pl.format_pg_date_days_iso(-730485).endswith("BC")
    assert pl.format_pg_time_us_iso(86_400_000_000) == "24:00:00.000000"
    assert pl.format_pg_time_us_iso(3_661_000_000) == "01:01:01"
    assert pl.format_pg_time_us_iso(3_661_500_000) == "01:01:01.5"

    # tsvector binary with npos == 0 and weighted pos
    tsv_raw = (
        struct.pack("!I", 2)
        + b"bare\x00"
        + struct.pack("!H", 0)
        + b"cat\x00"
        + struct.pack("!HH", 1, (3 << 14) | 2)
    )
    assert pl.decode_pg_tsvector_bin(tsv_raw) == "'bare' 'cat':2A"

    # Text loaders for date, time, timestamp, timestamptz, xid, point[], box[], range
    assert tx.get_loader(oids.OID_DATE, pq_t).load(b"infinity") is PgInfinity.POSITIVE
    assert tx.get_loader(oids.OID_DATE, pq_t).load(b"-infinity") is PgInfinity.NEGATIVE
    assert tx.get_loader(oids.OID_DATE, pq_t).load(b"2026-01-02") == date(2026, 1, 2)
    with pytest.raises(ValueError, match="out of Python date range"):
        tx.get_loader(oids.OID_DATE, pq_t).load(b"0044-03-15 BC")
    assert tx.get_loader(oids.OID_TIME, pq_t).load(b"12:34:56") == time(12, 34, 56)
    with pytest.raises(ValueError, match="out of Python time range"):
        tx.get_loader(oids.OID_TIME, pq_t).load(b"24:00:00")
    assert tx.get_loader(oids.OID_TIMESTAMP, pq_t).load(b"infinity") is PgInfinity.POSITIVE
    assert tx.get_loader(oids.OID_TIMESTAMP, pq_t).load(b"2026-01-02 03:04:05") == datetime(
        2026, 1, 2, 3, 4, 5
    )
    assert tx.get_loader(oids.OID_XID, pq_t).load(b"42") == 42
    assert tx.get_loader(oids.OID_POINT_ARRAY, pq_t).load(b"{(1,2)}") == "{(1,2)}"
    assert tx.get_loader(oids.OID_INT4RANGE, pq_t).load(b"empty") == Range(
        empty=True, lower_inc=False, upper_inc=False
    )
    assert tx.get_loader(oids.OID_INT4RANGE, pq_t).load(b"[1,5)") == Range(1, 5)
    assert tx.get_loader(oids.OID_NUMRANGE, pq_t).load(b'["1.5",)') == Range(Decimal("1.5"), None)
    assert tx.get_loader(oids.OID_DATERANGE, pq_t).load(b"(,2026-01-02]") == Range(
        None, date(2026, 1, 2), lower_inc=False, upper_inc=True
    )
    assert tx.get_loader(oids.OID_TSRANGE, pq_t).load(b'["2026-01-01 00:00:00",infinity)') == Range(
        datetime(2026, 1, 1, 0, 0), PgInfinity.POSITIVE
    )
    tp = importlib.import_module("pgdorm.runtime._primitives._pg_text_parse")
    assert tp.split_pg_range_bounds("nocomma") == ("nocomma", "")
    assert tp.split_pg_range_bounds(r'"a\",b","c""d"') == (r'"a\",b"', '"c""d"')
    assert tp.unquote_pg_range_bound(r'"a\"b\\c""d"') == 'a"b\\c"d'
    assert tp.unquote_pg_range_bound(r'"plain"') == "plain"
    assert tp.unquote_pg_range_bound('"a"b"') == 'a"b'
    with pytest.raises(ValueError, match="out of Python datetime range"):
        tp.parse_pg_timestamp_text("0044-03-15 00:00:00 BC")
    with pytest.raises(ValueError, match="out of Python date range"):
        tp.parse_pg_date_text("12000-01-01")
    with pytest.raises(ValueError, match="Invalid PostgreSQL range literal"):
        tp.decode_pg_range_text("not_a_range", oids.OID_INT4)
    assert tp.parse_pg_range_text("[-infinity,infinity]", Decimal) == Range(
        Decimal("-Infinity"), Decimal("Infinity"), lower_inc=True, upper_inc=True
    )

    # Record binary loader (NULL col, OID_UNKNOWN col, repeated typed int4 cols)
    rec_raw = (
        struct.pack("!i", 4)
        + struct.pack("!Ii", oids.OID_INT4, -1)
        + struct.pack("!Ii", oids.OID_UNKNOWN, 2)
        + b"hi"
        + struct.pack("!Iii", oids.OID_INT4, 4, 99)
        + struct.pack("!Iii", oids.OID_INT4, 4, 100)
    )
    assert tx.get_loader(oids.OID_RECORD, pq_b).load(rec_raw) == (None, "hi", 99, 100)
    assert (
        tx.get_loader(oids.OID_TIMESTAMPTZ, pq_b).load(struct.pack("!q", 0x7FFFFFFFFFFFFFFF))
        is PgInfinity.POSITIVE
    )

    # Interval binary loader edge cases (infinity, months==0, months!=0) & macaddr
    assert tx.get_loader(oids.OID_MACADDR, pq_b).load(b"\xaa\xbb\xcc\xdd\xee\xff") == (
        "aa:bb:cc:dd:ee:ff"
    )
    assert pl.decode_pg_interval_bin(pd_mod._PG_IV_POS_INF) is PgInfinity.POSITIVE
    assert pl.decode_pg_interval_bin(pd_mod._PG_IV_NEG_INF) is PgInfinity.NEGATIVE
    assert pl.decode_pg_interval_bin(struct.pack("!qii", 100, 1, 0)) == timedelta(
        days=1, microseconds=100
    )
    assert pl.decode_pg_interval_bin(struct.pack("!qii", 100, 1, 2)) == Interval(
        months=2, days=1, microseconds=100
    )
    assert pl.decode_pg_timestamp_bin(struct.pack("!q", 0), utc=True) == datetime(
        2000, 1, 1, tzinfo=UTC
    )
    assert pl.decode_pg_time_bin(struct.pack("!q", 3_661_000_000)) == time(1, 1, 1)
    # Open-lower range binary dump exercises lower_inc=False branch
    open_rng = pc.normalize_param(Range(1, 5, lower_inc=False, upper_inc=True), oids.OID_INT4RANGE)
    open_rng_bin = tx.get_dumper(open_rng, b_fmt).dump(open_rng)
    assert open_rng_bin is not None
    assert bytes(open_rng_bin)[0] == 0x04
