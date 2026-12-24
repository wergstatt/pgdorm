"""FFI encoder matrix, reloadable cache regression, checked DDL, and wire error hierarchy tests."""

import asyncio
import math
import os
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta, timezone
from decimal import Decimal
from enum import IntEnum, StrEnum
from ipaddress import (
    IPv4Address,
    IPv4Interface,
    IPv4Network,
    IPv6Address,
    IPv6Interface,
    IPv6Network,
)
from pathlib import Path
from uuid import UUID

import pytest

import pgdorm as pgd
from pgdorm.enums import PgInfinity
from pgdorm.model import Range
from pgdorm.runtime import PoolTimeoutError, WireTransportError
from pgdorm.typing import PgValue

_UUID_SAMPLE = UUID("0190a1b2-c3d4-7e5f-8901-23456789abcd")
_FIXED_OFFSET_TZ = timezone(timedelta(hours=2))


class _Priority(IntEnum):
    HIGH = 7


class _Tag(StrEnum):
    ALPHA = "alpha"


@dataclass(frozen=True, kw_only=True, slots=True)
class _DdlCol:
    name: str
    pg_type: str
    nullable: bool = False
    identity: bool = False
    default_sql: str | None = None
    generated_expr: str | None = None
    generated_stored: bool = False
    collation: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class _CreateTableSpec:
    schema: str
    name: str
    columns: list[_DdlCol]
    primary_key_name: str | None = None
    pk_columns: list[str] = field(default_factory=list)
    uniques: list[object] = field(default_factory=list)
    temporals: list[object] = field(default_factory=list)
    excludes: list[object] = field(default_factory=list)
    fks: list[object] = field(default_factory=list)
    checks: list[object] = field(default_factory=list)
    partition_by: object | None = None
    unlogged: bool = False


def _compile_param_roundtrip(value: PgValue, pg_type: str) -> tuple[str, object]:
    """Compile a single typed parameter through `pgdorm_py::convert` and return `(ddl_sql, rt)`."""
    expr = pgd._pgdorm.RustExpr.param(value, pg_type)
    ddl_sql = expr.to_ddl_sql()
    compiled = pgd.compile(pgd.select_expr(pgd.lit(value, pg_type=pg_type)))
    return ddl_sql, compiled.params[0]


# ---------------------------------------------------------------------------
# 1. Exhaustive 5th-encoder (`pgdorm_py::convert`) FFI matrix
# ---------------------------------------------------------------------------

_ENCODER_CASES: tuple[tuple[str, str, PgValue, str, object], ...] = (
    ("null_text", "text", None, "NULL", None),
    ("null_int4", "int4", None, "NULL", None),
    ("bool_true", "bool", True, "TRUE", True),
    ("bool_false", "boolean", False, "FALSE", False),
    ("int2_min", "int2", -32768, "-32768", -32768),
    ("int2_max", "smallint", 32767, "32767", 32767),
    ("int4", "int4", -123456, "-123456", -123456),
    ("int8", "bigint", 9_000_000_000_000, "9000000000000", 9_000_000_000_000),
    ("float4", "float4", 1.5, "1.5", 1.5),
    ("float4_inf", "real", float("inf"), "'Infinity'::real", float("inf")),
    ("float4_neg_inf", "real", float("-inf"), "'-Infinity'::real", float("-inf")),
    ("float8", "double precision", -3.25, "-3.25", -3.25),
    ("float8_inf", "float8", float("inf"), "'Infinity'::double precision", float("inf")),
    ("text_quotes", "text", "it's ok", "'it''s ok'", "it's ok"),
    ("varchar", "varchar(32)", "dorm", "'dorm'", "dorm"),
    ("bytea", "bytea", b"\x00\xde\xad\xbe\xef", "'\\x00deadbeef'::bytea", b"\x00\xde\xad\xbe\xef"),
    ("uuid_obj", "uuid", _UUID_SAMPLE, f"'{_UUID_SAMPLE}'::uuid", _UUID_SAMPLE),
    ("uuid_str", "uuid", str(_UUID_SAMPLE), f"'{_UUID_SAMPLE}'::uuid", _UUID_SAMPLE),
    ("date", "date", date(2026, 4, 19), "'2026-04-19'::date", date(2026, 4, 19)),
    ("date_inf_pos", "date", PgInfinity.POSITIVE, "'infinity'::date", PgInfinity.POSITIVE),
    ("date_inf_neg", "date", PgInfinity.NEGATIVE, "'-infinity'::date", PgInfinity.NEGATIVE),
    ("time_us", "time", time(9, 8, 7, 654321), "'09:08:07.654321'::time", time(9, 8, 7, 654321)),
    (
        "timestamp",
        "timestamp",
        datetime(2026, 4, 19, 12, 30, 45, 123456),
        "'2026-04-19 12:30:45.123456'::timestamp",
        datetime(2026, 4, 19, 12, 30, 45, 123456),
    ),
    (
        "timestamp_inf_pos",
        "timestamp",
        PgInfinity.POSITIVE,
        "'infinity'::timestamp",
        PgInfinity.POSITIVE,
    ),
    (
        "timestamp_inf_neg",
        "timestamp",
        PgInfinity.NEGATIVE,
        "'-infinity'::timestamp",
        PgInfinity.NEGATIVE,
    ),
    (
        "timestamptz_offset",
        "timestamptz",
        datetime(2026, 4, 19, 14, 0, 0, tzinfo=_FIXED_OFFSET_TZ),
        "'2026-04-19 12:00:00+00'::timestamptz",
        datetime(2026, 4, 19, 12, 0, 0, tzinfo=UTC),
    ),
    (
        "timestamptz_inf_pos",
        "timestamptz",
        PgInfinity.POSITIVE,
        "'infinity'::timestamptz",
        PgInfinity.POSITIVE,
    ),
    (
        "timestamptz_inf_neg",
        "timestamptz",
        PgInfinity.NEGATIVE,
        "'-infinity'::timestamptz",
        PgInfinity.NEGATIVE,
    ),
    (
        "interval_delta",
        "interval",
        timedelta(days=2, seconds=3, microseconds=400),
        "'0 mon 2 day 3000400 us'::interval",
        timedelta(days=2, seconds=3, microseconds=400),
    ),
    (
        "interval_inf_pos",
        "interval",
        PgInfinity.POSITIVE,
        "'infinity'::interval",
        PgInfinity.POSITIVE,
    ),
    (
        "interval_inf_neg",
        "interval",
        PgInfinity.NEGATIVE,
        "'-infinity'::interval",
        PgInfinity.NEGATIVE,
    ),
    ("numeric_plain", "numeric", Decimal("12345.6700"), "12345.6700", Decimal("12345.6700")),
    ("numeric_ps", "numeric(10,2)", Decimal("-0.05"), "-0.05", Decimal("-0.05")),
    (
        "numeric_inf",
        "numeric",
        Decimal("Infinity"),
        "'Infinity'::numeric",
        Decimal("Infinity"),
    ),
    (
        "numeric_neg_inf",
        "numeric",
        Decimal("-Infinity"),
        "'-Infinity'::numeric",
        Decimal("-Infinity"),
    ),
    (
        "json",
        "json",
        {"a": 1, "b": [True, None]},
        '\'{"a": 1, "b": [true, null]}\'::json',
        {"a": 1, "b": [True, None]},
    ),
    ("jsonb", "jsonb", {"k": "v"}, '\'{"k": "v"}\'::jsonb', {"k": "v"}),
    ("jsonpath", "jsonpath", "$.a[*]", "'$.a[*]'", "$.a[*]"),
    ("tsvector", "tsvector", "'eleph':1", "'''eleph'':1'", "'eleph':1"),
    ("tsquery", "tsquery", "eleph & dorm", "'eleph & dorm'", "eleph & dorm"),
    ("regconfig", "regconfig", "english", "'english'", "english"),
    (
        "inet_v4_host",
        "inet",
        IPv4Address("10.0.0.1"),
        "'10.0.0.1/32'::inet",
        IPv4Address("10.0.0.1"),
    ),
    (
        "inet_v4_iface",
        "inet",
        IPv4Interface("10.0.0.5/24"),
        "'10.0.0.5/24'::inet",
        IPv4Interface("10.0.0.5/24"),
    ),
    (
        "inet_v6_host",
        "inet",
        IPv6Address("2001:db8::1"),
        "'2001:db8::1/128'::inet",
        IPv6Address("2001:db8::1"),
    ),
    (
        "inet_v6_iface",
        "inet",
        IPv6Interface("2001:db8::5/64"),
        "'2001:db8::5/64'::inet",
        IPv6Interface("2001:db8::5/64"),
    ),
    (
        "cidr_v4",
        "cidr",
        IPv4Network("192.168.1.0/24"),
        "'192.168.1.0/24'::cidr",
        IPv4Network("192.168.1.0/24"),
    ),
    (
        "cidr_v6",
        "cidr",
        IPv6Network("2001:db8::/32"),
        "'2001:db8::/32'::cidr",
        IPv6Network("2001:db8::/32"),
    ),
    ("int4range", "int4range", Range(1, 10), "'[1,10)'::int4range", Range(1, 10)),
    (
        "int8range_closed",
        "int8range",
        Range(10, 20, lower_inc=False, upper_inc=True),
        "'(10,20]'::int8range",
        Range(10, 20, lower_inc=False, upper_inc=True),
    ),
    (
        "numrange",
        "numrange",
        Range(Decimal("1.5"), Decimal("2.5")),
        "'[1.5,2.5)'::numrange",
        Range(Decimal("1.5"), Decimal("2.5")),
    ),
    (
        "tsrange_unbounded",
        "tsrange",
        Range(datetime(2026, 1, 1, 0, 0), None),
        "'[2026-01-01 00:00:00,)'::tsrange",
        Range(datetime(2026, 1, 1, 0, 0), None),
    ),
    (
        "tstzrange",
        "tstzrange",
        Range(datetime(2026, 1, 1, tzinfo=UTC), PgInfinity.POSITIVE),
        "'[2026-01-01 00:00:00+00,infinity)'::tstzrange",
        Range(datetime(2026, 1, 1, tzinfo=UTC), PgInfinity.POSITIVE),
    ),
    (
        "daterange_inf",
        "daterange",
        Range(PgInfinity.NEGATIVE, PgInfinity.POSITIVE),
        "'[-infinity,infinity)'::daterange",
        Range(PgInfinity.NEGATIVE, PgInfinity.POSITIVE),
    ),
    (
        "daterange_empty",
        "daterange",
        Range(empty=True, lower_inc=False, upper_inc=False),
        "'empty'::daterange",
        Range(empty=True, lower_inc=False, upper_inc=False),
    ),
    ("xid", "xid", 42, "'42'::xid", 42),
    ("xid_high_bit", "xid", 3_000_000_000, "'3000000000'::xid", 3_000_000_000),
    ("xid_u32_max", "xid", (1 << 32) - 1, "'4294967295'::xid", (1 << 32) - 1),
    (
        "array_xid",
        "xid[]",
        [42, 3_000_000_000],
        "ARRAY['42'::xid, '3000000000'::xid]::XID[]",
        [42, 3_000_000_000],
    ),
    ("oid8_small", "oid8", 42, "42::oid8", 42),
    ("oid8_u64_max", "oid8", (1 << 64) - 1, "'18446744073709551615'::oid8", (1 << 64) - 1),
    ("xid8", "xid8", (1 << 64) - 1, "'18446744073709551615'::xid8", (1 << 64) - 1),
    ("pg_lsn", "pg_lsn", "16/16b3748", "'16/16B3748'::pg_lsn", "16/16B3748"),
    ("tid", "tid", (12, 3), "'(12,3)'::tid", (12, 3)),
    ("custom_citext", "custom:citext", "Dorm", "'Dorm'::citext", "Dorm"),
    ("custom_point", "custom:point", "(1.5,2.5)", "'(1.5,2.5)'::point", "(1.5,2.5)"),
    ("custom_box", "custom:box", "(1,2),(3,4)", "'(1,2),(3,4)'::box", "(1,2),(3,4)"),
    ("custom_ltree", "custom:ltree", "a.b.c", "'a.b.c'::ltree", "a.b.c"),
    ("array_int4", "int4[]", [1, None, 3], "ARRAY[1, NULL, 3]::INTEGER[]", [1, None, 3]),
    ("array_int4_tuple", "int4[]", (4, 5), "ARRAY[4, 5]::INTEGER[]", [4, 5]),
    ("array_empty", "text[]", [], "ARRAY[]::TEXT[]", []),
    (
        "array_uuid",
        "uuid[]",
        [_UUID_SAMPLE],
        f"ARRAY['{_UUID_SAMPLE}'::uuid]::UUID[]",
        [_UUID_SAMPLE],
    ),
    ("array_jsonb", "jsonb[]", [{"a": 1}], "ARRAY['{\"a\": 1}'::jsonb]::JSONB[]", [{"a": 1}]),
    (
        "array_daterange",
        "daterange[]",
        [Range(date(2026, 1, 1), date(2026, 1, 2))],
        "ARRAY['[2026-01-01,2026-01-02)'::daterange]::DATERANGE[]",
        [Range(date(2026, 1, 1), date(2026, 1, 2))],
    ),
    (
        "array_custom_point",
        "custom:point[]",
        ["(1,2)", "(3,4)"],
        "ARRAY['(1,2)'::point, '(3,4)'::point]::point[]",
        ["(1,2)", "(3,4)"],
    ),
    (
        "array_custom_box",
        "custom:box[]",
        ["(1,2),(3,4)", "(5,6),(7,8)"],
        "ARRAY['(1,2),(3,4)'::box, '(5,6),(7,8)'::box]::box[]",
        ["(1,2),(3,4)", "(5,6),(7,8)"],
    ),
    (
        "array_2d_int4",
        "int4[][]",
        [[1, 2], [3, 4]],
        "ARRAY[ARRAY[1, 2]::INTEGER[], ARRAY[3, 4]::INTEGER[]]::INTEGER[][]",
        [[1, 2], [3, 4]],
    ),
    ("int_enum_unwrap", "int4", _Priority.HIGH, "7", 7),
    ("str_enum_unwrap", "text", _Tag.ALPHA, "'alpha'", "alpha"),
)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("case_id", "pg_type", "value", "expected_ddl", "expected_rt"),
    _ENCODER_CASES,
    ids=[c[0] for c in _ENCODER_CASES],
)
def test_ffi_convert_matrix_roundtrip_and_ddl(
    case_id: str,
    pg_type: str,
    value: PgValue,
    expected_ddl: str,
    expected_rt: object,
) -> None:
    _ = case_id
    ddl_sql, rt = _compile_param_roundtrip(value, pg_type)
    assert ddl_sql == expected_ddl
    assert rt == expected_rt


@pytest.mark.unit
@pytest.mark.parametrize(
    ("pg_type", "value", "expected_ddl"),
    [
        ("float4", float("nan"), "'NaN'::real"),
        ("float8", float("nan"), "'NaN'::double precision"),
        ("numeric", Decimal("NaN"), "'NaN'::numeric"),
    ],
)
def test_ffi_convert_matrix_nan_roundtrip(pg_type: str, value: PgValue, expected_ddl: str) -> None:
    ddl_sql, rt = _compile_param_roundtrip(value, pg_type)
    assert ddl_sql == expected_ddl
    if isinstance(rt, Decimal):
        assert rt.is_nan()
    else:
        assert isinstance(rt, float)
        assert math.isnan(rt)


_CONVERT_ERROR_CASES: tuple[tuple[str, str, object, type[Exception], str], ...] = (
    ("record_direct", "record", (1, "a"), TypeError, "RECORD"),
    ("inf_on_text", "text", PgInfinity.POSITIVE, TypeError, "PgInfinity"),
    ("inf_on_int4", "int4", PgInfinity.NEGATIVE, TypeError, "PgInfinity"),
    ("inf_on_numeric", "numeric", PgInfinity.POSITIVE, TypeError, "PgInfinity"),
    ("inf_on_time", "time", PgInfinity.POSITIVE, TypeError, "PgInfinity"),
    ("bool_on_int2", "int2", True, TypeError, "boolean"),
    ("bool_on_int4", "int4", False, TypeError, "boolean"),
    ("bool_on_int8", "int8", True, TypeError, "boolean"),
    ("bool_on_xid", "xid", True, TypeError, "boolean"),
    ("bool_on_oid8", "oid8", True, TypeError, "boolean"),
    ("bool_on_xid8", "xid8", True, TypeError, "boolean"),
    ("xid_negative", "xid", -1, OverflowError, "small"),
    ("xid_overflow", "xid", 1 << 32, OverflowError, "large"),
    ("aware_time", "time", time(12, 0, tzinfo=UTC), TypeError, "naive"),
    ("naive_timestamptz", "timestamptz", datetime(2026, 1, 1, 0, 0), TypeError, "timezone-aware"),
    ("bad_uuid_str", "uuid", "not-a-uuid", ValueError, "invalid UUID"),
    ("bad_uuid_type", "uuid", 12345, TypeError, "uuid"),
    ("bad_pg_lsn", "pg_lsn", "ZZ/1", ValueError, "pg_lsn"),
    ("tid_not_tuple", "tid", [1, 2], TypeError, "2-tuple"),
    ("tid_wrong_arity", "tid", (1,), ValueError, "2 elements"),
    ("tid_bool_elem", "tid", (True, 1), TypeError, "boolean"),
    ("array_non_seq", "text[]", "not-a-list", TypeError, "list or tuple"),
    ("bad_decimal", "numeric", "not-a-number", TypeError, "Decimal"),
)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("case_id", "pg_type", "value", "exc_type", "match"),
    _CONVERT_ERROR_CASES,
    ids=[c[0] for c in _CONVERT_ERROR_CASES],
)
def test_ffi_convert_matrix_error_bounds(
    case_id: str,
    pg_type: str,
    value: object,
    exc_type: type[Exception],
    match: str,
) -> None:
    _ = case_id
    with pytest.raises(exc_type, match=match):
        pgd._pgdorm.RustExpr.param(value, pg_type)  # ty: ignore[invalid-argument-type]


@pytest.mark.unit
@pytest.mark.parametrize(
    "bad_spec",
    ["varchar(abc)", "numeric(1,2,3)", "numeric(abc)", "custom:bad;sql", "???"],
)
def test_rust_pg_type_parse_rejects_malformed_specs(bad_spec: str) -> None:
    with pytest.raises(TypeError):
        pgd._pgdorm.RustPgType.parse(bad_spec)


# ---------------------------------------------------------------------------
# 2. Reloadable `pgdorm.*` module cache regression (coverage.py / sys.modules)
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_reloadable_pgdorm_cache_survives_coverage_sys_modules_unload(tmp_path: Path) -> None:
    """Reproduce `coverage.Coverage(source=["pgdorm.migrate._plan._ops_table"])` reload cycle."""
    cov_file = tmp_path / ".cov_repro"
    script = f"""
import coverage
from datetime import date

cov = coverage.Coverage(
    data_file={str(cov_file)!r},
    source=["pgdorm.migrate._plan._ops_table"],
    branch=True,
)
cov.start()
import pgdorm as pgd

try:
    pgd._pgdorm.RustExpr.param(pgd.enums.PgInfinity.POSITIVE, "text")
except TypeError as exc:
    assert "PgInfinity" in str(exc), exc
else:
    raise AssertionError("PgInfinity.POSITIVE on text did not raise TypeError after reload")

try:
    pgd._pgdorm.RustExpr.param(pgd.enums.PgInfinity.NEGATIVE, "text")
except TypeError as exc:
    assert "PgInfinity" in str(exc), exc
else:
    raise AssertionError("PgInfinity.NEGATIVE on text did not raise TypeError after reload")

pos_ddl = pgd._pgdorm.RustExpr.param(pgd.enums.PgInfinity.POSITIVE, "date").to_ddl_sql()
assert pos_ddl == "'infinity'::date"
q_inf = pgd.compile(pgd.select_expr(pgd.lit(pgd.enums.PgInfinity.POSITIVE, pg_type="date")))
assert q_inf.params[0] is pgd.enums.PgInfinity.POSITIVE

expected_rng = pgd.model.Range(date(2026, 1, 1), date(2026, 1, 10))
q_rng = pgd.compile(pgd.select_expr(pgd.lit(expected_rng, pg_type="daterange")))
rt_rng = q_rng.params[0]
assert isinstance(rt_rng, pgd.model.Range), type(rt_rng)
assert rt_rng == expected_rng

json_ddl = pgd._pgdorm.RustExpr.param({{"ok": True}}, "jsonb").to_ddl_sql()
assert json_ddl == "'" + '{{"ok": true}}' + "'::jsonb"
cov.stop()
"""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("COV_", "COVERAGE_"))}
    proc = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}"


@pytest.mark.unit
def test_reloadable_pgdorm_cache_survives_explicit_sys_modules_purge() -> None:
    """Purging `pgdorm.enums` and `pgdorm.model` after warming caches refreshes Rust refs."""
    script = """
import sys
from datetime import date
import pgdorm as pgd

old_inf = pgd.enums.PgInfinity.POSITIVE
old_range_cls = pgd.model.Range
assert pgd._pgdorm.RustExpr.param(old_inf, "date").to_ddl_sql() == "'infinity'::date"
_ = pgd.compile(pgd.select_expr(pgd.lit(old_range_cls(1, 5), pg_type="int4range"))).params[0]
_ = pgd._pgdorm.RustExpr.param({"v": 1}, "jsonb").to_ddl_sql()

stale = [
    k for k in sys.modules
    if k == "pgdorm" or (k.startswith("pgdorm.") and k != "pgdorm._pgdorm")
]
for name in stale:
    del sys.modules[name]

import pgdorm as pg2
import pgdorm._pgdorm as ext2
assert pg2.enums.PgInfinity.POSITIVE is not old_inf
assert pg2.model.Range is not old_range_cls

try:
    ext2.RustExpr.param(pg2.enums.PgInfinity.POSITIVE, "text")
except TypeError:
    pass
else:
    raise AssertionError("Reloaded PgInfinity.POSITIVE failed to raise TypeError")

want = pg2.model.Range(date(2026, 2, 1), date(2026, 2, 5))
rt_rng = pg2.compile(pg2.select_expr(pg2.lit(want, pg_type="daterange"))).params[0]
assert isinstance(rt_rng, pg2.model.Range)
assert rt_rng == want
"""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("COV_", "COVERAGE_"))}
    proc = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}"


# ---------------------------------------------------------------------------
# 3. PoolTimeoutError / WireTransportError multi-base hierarchy
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize(
    ("exc_cls", "stdlib_base", "attr_name"),
    [
        (PoolTimeoutError, TimeoutError, "PoolTimeoutError"),
        (WireTransportError, RuntimeError, "WireTransportError"),
    ],
)
def test_wire_error_hierarchy_and_runtime_exports(
    exc_cls: type[Exception],
    stdlib_base: type[Exception],
    attr_name: str,
) -> None:
    assert getattr(pgd._pgdorm, attr_name) is exc_cls
    assert attr_name in pgd.runtime.__all__
    assert attr_name not in pgd.__all__
    assert issubclass(exc_cls, pgd.PgdormError)
    assert issubclass(exc_cls, stdlib_base)

    err = exc_cls("boom")
    assert isinstance(err, pgd.PgdormError)
    assert isinstance(err, stdlib_base)
    with pytest.raises(pgd.PgdormError, match="boom"):
        raise err
    with pytest.raises(stdlib_base, match="boom"):
        raise err


@pytest.mark.unit
def test_invalid_dsn_raises_wire_transport_error() -> None:
    with pytest.raises(WireTransportError) as exc_info:
        asyncio.run(pgd.Pool.connect("not-a-valid-dsn"))
    assert isinstance(exc_info.value, pgd.PgdormError)
    assert isinstance(exc_info.value, RuntimeError)


# ---------------------------------------------------------------------------
# 4. Unified CreateTable emitter & checked FFI DDL validation
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_ffi_checked_ddl_temp_scratch_and_temp_ops() -> None:
    ddl_cls = pgd._pgdorm.RustCompiledDdl
    q_cls = pgd._pgdorm.RustCompiledQuery

    scratch = ddl_cls.create_temp_scratch(
        "tmp_vals",
        [_DdlCol(name="label", pg_type="text", collation="C")],
        [("ck_nonempty", "label <> ''")],
    )
    assert "CREATE TEMP TABLE tmp_vals" in scratch.sql
    assert 'COLLATE "C"' in scratch.sql

    with pytest.raises(ValueError, match="collation"):
        ddl_cls.create_temp_scratch(
            "tmp_bad",
            [_DdlCol(name="label", pg_type="text", collation="bad; DROP TABLE x")],
            [],
        )

    unlogged = ddl_cls.create_table(
        _CreateTableSpec(
            schema="public",
            name="ephemeral_log",
            columns=[_DdlCol(name="ephemeral_log_id", pg_type="bigint", identity=True)],
            pk_columns=["ephemeral_log_id"],
            unlogged=True,
        )  # ty: ignore[invalid-argument-type]
    )
    assert unlogged.sql.startswith("CREATE UNLOGGED TABLE IF NOT EXISTS public.ephemeral_log (")

    idx_q = q_cls.compile_temp_index("tmp_vals", "ix_tmp_label", ["label"], "k1")
    assert idx_q.sql == "CREATE INDEX IF NOT EXISTS ix_tmp_label\n  ON pg_temp.tmp_vals (label)"
    an_q = q_cls.compile_temp_analyze("tmp_vals")
    assert an_q.sql == "ANALYZE pg_temp.tmp_vals"
