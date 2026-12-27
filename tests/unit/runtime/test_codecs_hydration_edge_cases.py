"""Unit tests covering PostgreSQL wire codec edge cases (copy, OIDs, text/binary dec/enc)."""

import importlib
import struct
from datetime import UTC, datetime, time, timedelta, timezone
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
from types import SimpleNamespace
from uuid import UUID

import pytest

from pgdorm.enums import PgInfinity
from pgdorm.model import Box, Interval, Point, Range

_copy = importlib.import_module("pgdorm.runtime._primitives._codecs_copy")
_dec = importlib.import_module("pgdorm.runtime._primitives._codecs_dec")
_dec_text = importlib.import_module("pgdorm.runtime._primitives._codecs_dec_text")
_enc = importlib.import_module("pgdorm.runtime._primitives._codecs_enc")
_enc_compound = importlib.import_module("pgdorm.runtime._primitives._codecs_enc_compound")
_oids = importlib.import_module("pgdorm.runtime._primitives._codecs_oids")

_I16 = struct.Struct("!h")
_I32 = struct.Struct("!i")
_U32 = struct.Struct("!I")
_I64 = struct.Struct("!q")
_U64 = struct.Struct("!Q")
_POINT = struct.Struct("!dd")
_BOX = struct.Struct("!dddd")
_INTERVAL = struct.Struct("!qii")


class _Priority(IntEnum):
    LOW = 1
    HIGH = 9


class _Label(StrEnum):
    ALPHA = "alpha"


class _Mode(Enum):
    FAST = "fast"


def _pack_data_row(fields: list[bytes | None]) -> bytes:
    buf = bytearray(_I16.pack(len(fields)))
    for f in fields:
        if f is None:
            buf.extend(_I32.pack(-1))
        else:
            buf.extend(_I32.pack(len(f)))
            buf.extend(f)
    return bytes(buf)


# ---------------------------------------------------------------------------
# _codecs_copy & _codecs_oids
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_copy_binary_and_text_chunking_and_escaping() -> None:
    bin_chunks = _copy.encode_copy_binary_chunks(
        [(1, None), (2, "hi"), (3, "bye")],
        (_oids.OID_INT4, _oids.OID_TEXT),
        chunk_bytes=20,
    )
    assert len(bin_chunks) >= 2
    assert bin_chunks[0].startswith(b"PGCOPY\n\xff\r\n\x00")
    assert bin_chunks[-1].endswith(b"\xff\xff")

    assert _copy.encode_copy_text_chunks([]) == []

    rows: list[tuple[object, ...]] = [
        (None, True, False, b"\xde\xad", "a\\b\tc\nd\re"),
        (42, "plain", None, b"", "ok"),
    ]
    single_chunk = _copy.encode_copy_text_chunks(rows, chunk_bytes=4096)
    assert len(single_chunk) == 1
    text_out = single_chunk[0].decode("utf-8")
    assert "\\N\tt\tf\t\\\\xdead\ta\\\\b\\tc\\nd\\re\n" in text_out

    split_chunks = _copy.encode_copy_text_chunks(rows, chunk_bytes=1)
    assert len(split_chunks) == 2
    assert b"".join(split_chunks).decode("utf-8") == text_out


@pytest.mark.unit
def test_oid_for_pg_type_name_multidim_and_fallbacks() -> None:
    assert _oids.oid_for_pg_type_name("int4[]") == _oids.OID_INT4_ARRAY
    assert _oids.oid_for_pg_type_name("int4[][]") == _oids.OID_INT4_ARRAY
    assert _oids.oid_for_pg_type_name("custom:varchar(32)") == _oids.OID_VARCHAR
    assert _oids.oid_for_pg_type_name("nonexistent_type[]") == 0
    assert _oids.oid_for_pg_type_name("nonexistent_type") == 0


# ---------------------------------------------------------------------------
# _codecs_dec_text
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_decode_text_arrays_quoted_escaped_null_and_malformed() -> None:
    def _dec_t(text: str, oid: int) -> object:
        raw = text.encode("utf-8")
        return _dec_text.decode_text_value(memoryview(raw), 0, len(raw), oid)

    assert _dec_t("not_braced", _oids.OID_TEXT_ARRAY) == []
    assert _dec_t("{}", _oids.OID_TEXT_ARRAY) == []
    assert _dec_t('{"a\\"b\\\\c","d",NULL,plain}', _oids.OID_TEXT_ARRAY) == [
        'a"b\\c',
        "d",
        None,
        "plain",
    ]
    assert _dec_t('{"only"}', _oids.OID_TEXT_ARRAY) == ["only"]
    assert _dec_t('{"unterminated}', _oids.OID_TEXT_ARRAY) == ["unterminated"]
    assert _dec_t("{1,NULL,3}", _oids.OID_INT4_ARRAY) == [1, None, 3]
    assert _dec_t("{(1,2)}", _oids.OID_POINT_ARRAY) == "{(1,2)}"
    assert _dec_t("t", _oids.OID_BOOL) is True
    assert _dec_t("f", _oids.OID_BOOL) is False
    assert _dec_t("1.5", _oids.OID_FLOAT4) == 1.5
    assert _dec_t("12.34", _oids.OID_NUMERIC) == Decimal("12.34")
    assert _dec_t('{"k":1}', _oids.OID_JSONB) == {"k": 1}


# ---------------------------------------------------------------------------
# _codecs_dec
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_format_pg_date_and_time_iso_helpers() -> None:
    assert _dec.format_pg_date_days_iso(0x7FFFFFFF) == "infinity"
    assert _dec.format_pg_date_days_iso(-0x80000000) == "-infinity"
    assert _dec.format_pg_date_days_iso(0) == "2000-01-01"
    assert _dec.format_pg_date_days_iso(100) == "2000-04-10"
    assert _dec.format_pg_date_days_iso(-730486).endswith(" BC")

    assert _dec.format_pg_time_us_iso(86_400_000_000) == "24:00:00.000000"
    assert _dec.format_pg_time_us_iso(0) == "00:00:00"
    assert _dec.format_pg_time_us_iso(3_661_500_000) == "01:01:01.5"


@pytest.mark.unit
def test_decode_macaddr_tsvector_multirange_record_and_2d_array() -> None:
    mac_buf = bytes([0xAA, 0xBB, 0xCC, 0xDD, 0xEE, 0xFF])
    assert _dec.decode_binary_value(memoryview(mac_buf), 0, 6, _oids.OID_MACADDR) == (
        "aa:bb:cc:dd:ee:ff"
    )

    # tsvector: 2 lexemes — one with 0 positions, one with weighted + unweighted positions
    tsv = (
        _U32.pack(2)
        + b"bare\x00"
        + struct.pack("!H", 0)
        + b"o'reilly\x00"
        + struct.pack("!HHH", 2, (3 << 14) | 1, 2)
    )
    assert _dec.decode_binary_value(memoryview(tsv), 0, len(tsv), _oids.OID_TSVECTOR) == (
        "'bare' 'o''reilly':1A,2"
    )

    # Multirange decoding for empty and populated payloads.
    mr_empty = _enc.encode_binary_param([], _oids.OID_INT4MULTIRANGE)
    assert mr_empty is not None
    assert (
        _dec.decode_binary_value(memoryview(mr_empty), 0, len(mr_empty), _oids.OID_INT4MULTIRANGE)
        == []
    )
    mr_non_empty = _enc.encode_binary_param(
        [Range(1, 5), Range(10, 20, upper_inc=True)], _oids.OID_INT4MULTIRANGE
    )
    assert mr_non_empty is not None
    decoded_mr = _dec.decode_binary_value(
        memoryview(mr_non_empty), 0, len(mr_non_empty), _oids.OID_INT4MULTIRANGE
    )
    assert isinstance(decoded_mr, list)
    assert len(decoded_mr) == 2

    # 2D binary array -> exercises _nest_array recursion
    arr_2d = _enc.encode_binary_param([[1, 2], [3, None]], _oids.OID_INT4_ARRAY)
    assert arr_2d is not None
    assert _dec.decode_binary_value(memoryview(arr_2d), 0, len(arr_2d), _oids.OID_INT4_ARRAY) == [
        [1, 2],
        [3, None],
    ]

    # record: empty and mixed NULL/non-NULL
    rec_empty = _I32.pack(0)
    assert (
        _dec.decode_binary_value(memoryview(rec_empty), 0, len(rec_empty), _oids.OID_RECORD) == ()
    )
    rec_mixed = (
        _I32.pack(2)
        + _U32.pack(_oids.OID_INT4)
        + _I32.pack(-1)
        + _U32.pack(_oids.OID_INT4)
        + _I32.pack(4)
        + _I32.pack(99)
    )
    assert _dec.decode_binary_value(memoryview(rec_mixed), 0, len(rec_mixed), _oids.OID_RECORD) == (
        None,
        99,
    )


@pytest.mark.unit
def test_decode_ctors_registered_and_unregistered_fallbacks() -> None:
    saved = (
        _dec._CTORS.range,
        _dec._CTORS.interval,
        _dec._CTORS.point,
        _dec._CTORS.box,
    )
    pt_buf = _POINT.pack(1.5, 2.5)
    box_buf = _BOX.pack(3.0, 4.0, 1.0, 2.0)
    iv_buf = _INTERVAL.pack(500, 2, 3)
    rng_buf = _enc.encode_binary_param(Range(1, 5), _oids.OID_INT4RANGE)
    empty_rng_buf = _enc.encode_binary_param(Range(empty=True), _oids.OID_INT4RANGE)
    assert rng_buf is not None
    assert empty_rng_buf is not None
    try:
        _dec.register_model_value_ctors(
            range_ctor=Range, interval_ctor=Interval, point_ctor=Point, box_ctor=Box
        )
        assert _dec.decode_binary_value(memoryview(pt_buf), 0, 16, _oids.OID_POINT) == Point(
            1.5, 2.5
        )
        assert _dec.decode_binary_value(memoryview(box_buf), 0, 32, _oids.OID_BOX) == Box(
            Point(3.0, 4.0), Point(1.0, 2.0)
        )
        assert _dec.decode_binary_value(memoryview(iv_buf), 0, 16, _oids.OID_INTERVAL) == Interval(
            months=3, days=2, microseconds=500
        )

        _dec._CTORS.range = None
        _dec._CTORS.interval = None
        _dec._CTORS.point = None
        _dec._CTORS.box = None

        assert _dec.decode_binary_value(memoryview(pt_buf), 0, 16, _oids.OID_POINT) == (1.5, 2.5)
        assert _dec.decode_binary_value(memoryview(box_buf), 0, 32, _oids.OID_BOX) == (
            (3.0, 4.0),
            (1.0, 2.0),
        )
        assert _dec.decode_binary_value(memoryview(iv_buf), 0, 16, _oids.OID_INTERVAL) == timedelta(
            days=92, microseconds=500
        )
        assert _dec.decode_binary_value(
            memoryview(rng_buf), 0, len(rng_buf), _oids.OID_INT4RANGE
        ) == (1, 5, True, False, False)
        assert _dec.decode_binary_value(
            memoryview(empty_rng_buf), 0, len(empty_rng_buf), _oids.OID_INT4RANGE
        ) == (None, None, True)
    finally:
        _dec._CTORS.range, _dec._CTORS.interval, _dec._CTORS.point, _dec._CTORS.box = saved


@pytest.mark.unit
def test_decode_data_row_null_binary_and_text_fields() -> None:
    raw = _pack_data_row([None, _I32.pack(7), b"42"])
    out = _dec.decode_data_row(raw, (_oids.OID_TEXT, _oids.OID_INT4, _oids.OID_INT4), (1, 1, 0))
    assert out == (None, 7, 42)


# ---------------------------------------------------------------------------
# _codecs_enc_compound
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_compound_encoders_errors_multirange_and_nd_arrays() -> None:
    with pytest.raises(TypeError, match="multirange"):
        _enc_compound.encode_multirange(123, _oids.OID_INT4RANGE, _enc.encode_binary_param)

    with pytest.raises(TypeError, match="array"):
        _enc_compound.encode_array("not_a_list", _oids.OID_INT4, _enc.encode_binary_param)

    with pytest.raises(ValueError, match="Ragged"):
        _enc_compound.encode_array([[1, 2], [3]], _oids.OID_INT4, _enc.encode_binary_param)

    with pytest.raises(ValueError, match="Ragged"):
        _enc_compound.encode_array([[1, 2], 3], _oids.OID_INT4, _enc.encode_binary_param)

    tid_2d = _enc_compound.encode_array(
        [[(1, 2)], [(3, 4)]], _oids.OID_TID, _enc.encode_binary_param
    )
    assert _dec.decode_binary_value(memoryview(tid_2d), 0, len(tid_2d), _oids.OID_TID_ARRAY) == [
        [(1, 2)],
        [(3, 4)],
    ]


# ---------------------------------------------------------------------------
# _codecs_enc: scalar type validation, special values, and text/binary fallbacks
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize(
    ("oid", "bad_val", "exc_cls"),
    [
        (_oids.OID_INT4, True, TypeError),
        (_oids.OID_INT4, "not_int", TypeError),
        (_oids.OID_BOOL, 1, TypeError),
        (_oids.OID_TEXT, 123, TypeError),
        (_oids.OID_BYTEA, "not_bytes", TypeError),
        (_oids.OID_FLOAT4, True, TypeError),
        (_oids.OID_FLOAT4, "x", TypeError),
        (_oids.OID_FLOAT8, False, TypeError),
        (_oids.OID_FLOAT8, "x", TypeError),
        (_oids.OID_NUMERIC, True, TypeError),
        (_oids.OID_NUMERIC, "1.2", TypeError),
        (_oids.OID_DATE, datetime(2026, 1, 1), TypeError),
        (_oids.OID_DATE, "2026-01-01", TypeError),
        (_oids.OID_TIME, "12:00:00", TypeError),
        (_oids.OID_TIME, time(12, 0, tzinfo=UTC), TypeError),
        (_oids.OID_TIMESTAMP, "2026-01-01", TypeError),
        (_oids.OID_TIMESTAMPTZ, "2026-01-01", TypeError),
        (_oids.OID_TIMESTAMPTZ, datetime(2026, 1, 1), TypeError),
        (_oids.OID_INTERVAL, "1 day", TypeError),
        (_oids.OID_UUID, "not-a-uuid", ValueError),
        (_oids.OID_UUID, 123, TypeError),
        (_oids.OID_INET, 123, TypeError),
        (_oids.OID_PG_LSN, "no_slash", ValueError),
        (_oids.OID_PG_LSN, "ZZ/0", ValueError),
        (_oids.OID_PG_LSN, "100000000/0", ValueError),
        (_oids.OID_PG_LSN, True, ValueError),
        (_oids.OID_TID, [1, 2], TypeError),
        (_oids.OID_TID, (1,), ValueError),
        (_oids.OID_POINT, "(1.0)", TypeError),
        (_oids.OID_POINT, 123, TypeError),
        (_oids.OID_BOX, "(1,2)", TypeError),
        (_oids.OID_BOX, 123, TypeError),
        (_oids.OID_OID, -1, OverflowError),
        (_oids.OID_OID, 1 << 32, OverflowError),
        (_oids.OID_XID8, -1, OverflowError),
        (_oids.OID_XID8, 1 << 64, OverflowError),
    ],
)
def test_encode_binary_param_validation_errors(
    oid: int, bad_val: object, exc_cls: type[Exception]
) -> None:
    with pytest.raises(exc_cls):
        _enc.encode_binary_param(bad_val, oid)


@pytest.mark.unit
def test_encode_binary_param_special_scalars_and_fallbacks() -> None:
    assert _enc.encode_binary_param(None, _oids.OID_INT4) is None
    assert _enc.encode_binary_param(_Priority.HIGH, _oids.OID_INT4) == _I32.pack(9)
    assert _enc.encode_binary_param(_Label.ALPHA, _oids.OID_TEXT) == b"alpha"

    # Numeric NaN, +Inf, -Inf, positive exponent, zero
    for val in (Decimal("NaN"), Decimal("Infinity"), Decimal("-Infinity"), Decimal("1E+4")):
        raw = _enc.encode_binary_param(val, _oids.OID_NUMERIC)
        assert raw is not None
        decoded = _dec.decode_binary_value(memoryview(raw), 0, len(raw), _oids.OID_NUMERIC)
        assert isinstance(decoded, Decimal)
        assert decoded.is_nan() if val.is_nan() else decoded == val

    # Timestamp aware -> naive stripping + naive normal + PgInfinity
    aware_dt = datetime(2026, 4, 19, 12, 0, tzinfo=timezone(timedelta(hours=2)))
    naive_dt = datetime(2026, 4, 19, 12, 0)
    assert _enc.encode_binary_param(aware_dt, _oids.OID_TIMESTAMP) == _enc.encode_binary_param(
        naive_dt, _oids.OID_TIMESTAMP
    )
    assert _enc.encode_binary_param(PgInfinity.POSITIVE, _oids.OID_TIMESTAMP) == _I64.pack(
        0x7FFFFFFFFFFFFFFF
    )
    assert _enc.encode_binary_param(PgInfinity.NEGATIVE, _oids.OID_TIMESTAMP) == _I64.pack(
        -0x8000000000000000
    )

    # UUID from valid string
    u = UUID("0190a1b2-c3d4-7e5f-8901-23456789abcd")
    assert _enc.encode_binary_param(str(u), _oids.OID_UUID) == u.bytes

    # INET & CIDR from strings and ipaddress objects (v4 + v6)
    ip_cases: list[tuple[object, int]] = [
        ("10.0.0.1", _oids.OID_INET),
        ("2001:db8::1", _oids.OID_INET),
        ("10.0.0.1/24", _oids.OID_INET),
        ("2001:db8::1/64", _oids.OID_INET),
        ("10.0.0.0/8", _oids.OID_CIDR),
        ("2001:db8::/32", _oids.OID_CIDR),
        (IPv4Address("10.0.0.1"), _oids.OID_INET),
        (IPv6Address("2001:db8::1"), _oids.OID_INET),
        (IPv4Interface("10.0.0.1/24"), _oids.OID_INET),
        (IPv6Interface("2001:db8::1/64"), _oids.OID_INET),
        (IPv4Network("10.0.0.0/8"), _oids.OID_CIDR),
        (IPv6Network("2001:db8::/32"), _oids.OID_CIDR),
    ]
    for ip_val, oid in ip_cases:
        encoded = _enc.encode_binary_param(ip_val, oid)
        assert encoded is not None
        assert len(encoded) in (8, 20)

    # pg_lsn from int and hex string
    assert _enc.encode_binary_param(0x1600000001, _oids.OID_PG_LSN) == _U64.pack(0x1600000001)
    assert _enc.encode_binary_param("16/1", _oids.OID_PG_LSN) == _U64.pack(0x1600000001)

    # JSON bytes passthrough
    assert _enc.encode_binary_param(b'{"a":1}', _oids.OID_JSON) == b'{"a":1}'
    assert _enc.encode_binary_param(b'{"a":1}', _oids.OID_JSONB) == b'\x01{"a":1}'

    # Point & Box from string
    assert _enc.encode_binary_param("(1.5, 2.5)", _oids.OID_POINT) == _POINT.pack(1.5, 2.5)
    assert _enc.encode_binary_param("(3,4),(1,2)", _oids.OID_BOX) == _BOX.pack(3.0, 4.0, 1.0, 2.0)

    # Interval with PgInfinity
    assert _enc.encode_binary_param(PgInfinity.POSITIVE, _oids.OID_INTERVAL) == _INTERVAL.pack(
        0x7FFFFFFFFFFFFFFF, 0x7FFFFFFF, 0x7FFFFFFF
    )
    assert _enc.encode_binary_param(PgInfinity.NEGATIVE, _oids.OID_INTERVAL) == _INTERVAL.pack(
        -0x8000000000000000, -0x80000000, -0x80000000
    )

    # Unknown OID falls back to encode_text_param
    assert _enc.encode_binary_param("fallback", 999999) == b"fallback"


@pytest.mark.unit
def test_encode_text_param_and_encode_param_dispatch() -> None:
    assert _enc.encode_text_param(None) is None
    assert _enc.encode_text_param(True) == b"t"
    assert _enc.encode_text_param(False) == b"f"
    assert _enc.encode_text_param(b"\xab\xcd") == b"\\xabcd"
    assert _enc.encode_text_param({"a": 1}) == b'{"a":1}'
    assert _enc.encode_text_param([None, ["x", _Mode.FAST], 'a"b\\c']) == (
        b'{NULL,{"x","fast"},"a\\"b\\\\c"}'
    )
    assert _enc.encode_text_param(_Mode.FAST) == b"fast"
    assert _enc.encode_text_param(42) == b"42"

    assert _enc.encode_param(None, _oids.OID_INT4) == (None, 1)
    assert _enc.encode_param(None, 999999) == (None, 0)
    assert _enc.encode_param(7, _oids.OID_INT4) == (_I32.pack(7), 1)
    assert _enc.encode_param("custom", 999999) == (b"custom", 0)


@pytest.mark.unit
def test_copy_binary_fast_packers_and_numeric_roundtrip_edge_cases() -> None:
    col_oids = (
        _oids.OID_BOOL,
        _oids.OID_INT2,
        _oids.OID_INT4,
        _oids.OID_INT8,
        _oids.OID_FLOAT8,
        _oids.OID_TEXT,
        _oids.OID_NUMERIC,
        _oids.OID_TIMESTAMPTZ,
    )
    now_utc = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
    now_plus2 = datetime(2026, 3, 1, 14, 0, tzinfo=timezone(timedelta(hours=2)))
    rows = [
        (True, 1, 2, 3, 1.5, "fast", Decimal("12.34"), now_utc),
        (False, _Priority.LOW, _Priority.HIGH, _Priority.LOW, 7, _Label.ALPHA, -42, now_plus2),
        (None, None, None, None, None, None, None, None),
    ]
    chunks = _copy.encode_copy_binary_chunks(rows, col_oids, chunk_bytes=32)
    assert len(chunks) >= 2
    assert chunks[0].startswith(b"PGCOPY\n\xff\r\n")
    assert chunks[-1].endswith(b"\xff\xff")
    with pytest.raises(TypeError, match="Expected bool"):
        _copy.encode_copy_binary_chunks([("not-bool",)], (_oids.OID_BOOL,))

    # Numeric encoder/decoder: ints, zero groups, sci-notation, >=16 groups, dscale > -exp
    huge = Decimal("1234567890123456789012345678901234567890123456789012345678901234567890.12")
    samples = [
        0,
        42,
        -42,
        Decimal("0.00"),
        Decimal("12.34"),
        Decimal("-12.34"),
        Decimal(120000),
        Decimal("123.00"),
        Decimal("1e10"),
        Decimal("1e9"),
        Decimal("-1e-7"),
        Decimal("1234567890123456.12"),
        Decimal("1234567890120000.00"),
        huge,
        Decimal("NaN"),
        Decimal("Infinity"),
        Decimal("-Infinity"),
    ]
    for sample in samples:
        raw = _enc_compound.encode_numeric(sample)
        dec = _dec._decode_numeric(raw, 0, len(raw))
        if isinstance(sample, Decimal) and sample.is_nan():
            assert dec.is_nan()
        else:
            assert dec == Decimal(sample)

    # Nested plan OID validation: empty rows & nested child table recursion
    _targets = importlib.import_module("pgdorm.runtime._primitives._hydrate_targets")
    _wt = importlib.import_module("pgdorm.runtime._primitives._wire_types")
    from tests.test_support.dorm import Region

    cols = (
        _wt.ColumnDesc(
            name="region_id",
            table_oid=0,
            attr_num=1,
            type_oid=_oids.OID_INT4,
            type_size=4,
            type_mod=-1,
            format_code=1,
        ),
        _wt.ColumnDesc(
            name="code",
            table_oid=0,
            attr_num=2,
            type_oid=_oids.OID_TEXT,
            type_size=-1,
            type_mod=-1,
            format_code=1,
        ),
    )
    child_node = (Region, "table", False, (0,), None, (("region_id", 0), ("code", 1)))
    parent_node = (
        dict,
        "model",
        False,
        (),
        None,
        (
            ("r", child_node),
            ("raw_id", 0),
            (
                "inc",
                (
                    "include",
                    SimpleNamespace(
                        col_indices=(),
                        as_tuple=False,
                        col_names=(),
                        elem_cls=object,
                        post_specs=(),
                        is_jsonb_rows=False,
                    ),
                ),
            ),
        ),
    )
    assert _targets.hydrate_nested_into(parent_node, [], cols) == []
    res = _targets.hydrate_nested_into(parent_node, [(1, "EU")], cols)
    assert len(res) == 1
    assert res[0]["raw_id"] == 1
