"""Unit tests for canonical SERVER/CLIENT/Pydantic JSON formatting parity."""

import importlib
import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, timezone
from decimal import Decimal

import pytest
from pydantic import BaseModel, TypeAdapter

import pgdorm as pgd
import pgdorm.types as pgt
from tests.test_support.codecs_ddl_fixtures import RichJsonRow
from tests.test_support.dorm import Dormitory, GuestReview, Region

pytestmark = pytest.mark.unit


class _RichPydDto(BaseModel):
    amount: Decimal
    ts: datetime
    dur: timedelta
    span: pgt.Range[datetime]


@dataclass(frozen=True, slots=True)
class _RichDcDto:
    amount: Decimal
    ts: datetime
    dur: timedelta
    span: pgt.Range[datetime]


def test_fast_path_preserved_for_simple_tables_and_transforms_applied_for_rich_types() -> None:
    # Fast path: table with only int/str/bool/date keeps row_to_json(_pgdorm_j)
    reg_sql = pgd.compile(pgd.select(Region)).wrap_server_json(single=False).sql
    assert "row_to_json(_pgdorm_j)" in reg_sql

    # Dormitory has city_tax (Decimal): casts numeric to text while leaving fast-path cols raw
    dorm_sql = pgd.compile(pgd.select(Dormitory)).wrap_server_json(single=False).sql
    assert "(_pgdorm_j.city_tax)::text" in dorm_sql
    assert "'code', _pgdorm_j.code" in dorm_sql

    # GuestReview has Decimal (score) + timestamptz (created_at): uses json_build_object with casts
    rev_sql = pgd.compile(pgd.select(GuestReview)).wrap_server_json(single=False).sql
    assert "json_build_object(" in rev_sql
    assert "(_pgdorm_j.score)::text" in rev_sql
    assert "AT TIME ZONE 'UTC'" in rev_sql

    # Rich table emits exact SERVER JSON transforms for Decimal, timestamptz, interval, and Range
    rich_sql = pgd.compile(pgd.select(RichJsonRow)).wrap_server_json(single=True).sql
    assert "(_pgdorm_j.amount)::text" in rich_sql
    assert "(_pgdorm_j.amounts)::text[]" in rich_sql
    assert "AT TIME ZONE 'UTC'" in rich_sql
    assert "'PT0S'" in rich_sql
    assert "trim_scale(_s)::text" in rich_sql
    assert "'lower_inc', lower_inc(_pgdorm_j.span)" in rich_sql
    assert "'empty', isempty(_pgdorm_j.span)" in rich_sql
    assert "(lower(_pgdorm_j.num_span))::text" in rich_sql
    # Fast-path columns (day, label) remain uncast
    assert "'label', _pgdorm_j.label" in rich_sql
    assert "'day', _pgdorm_j.day" in rich_sql


def test_client_json_matches_pydantic_dump_json_and_roundtrips_via_validate_json() -> None:
    hydrate = importlib.import_module("pgdorm.runtime._primitives._hydrate")
    sydney_tz = timezone(timedelta(hours=11))
    amount_val = Decimal("12345678901234567.89")
    dur_val = timedelta(days=1, minutes=1, seconds=30)
    row = RichJsonRow(
        rich_json_row_id=1,
        label="alpha",
        amount=amount_val,
        amounts=[Decimal("1.25"), Decimal("2.50")],
        ts=datetime(2030, 1, 1, 23, 0, 0, tzinfo=sydney_tz),
        dur=dur_val,
        span=pgt.Range(
            datetime(2030, 1, 1, 23, 0, 0, tzinfo=sydney_tz),
            datetime(2030, 1, 2, 0, 0, 0, tzinfo=sydney_tz),
        ),
        num_span=pgt.Range(Decimal("1.50"), Decimal("2.50")),
        int_span=pgt.Range(1, 5),
        day=date(2030, 1, 1),
        at_time=time(12, 30, 0),
    )

    client_bytes = hydrate.rows_to_json_bytes([row], (), target=RichJsonRow, single=True)
    client_doc = json.loads(client_bytes)
    assert client_doc["amount"] == "12345678901234567.89"
    assert client_doc["amounts"] == ["1.25", "2.50"]
    assert client_doc["ts"] == "2030-01-01T12:00:00Z"
    assert client_doc["dur"] == "P1DT1M30S"
    assert client_doc["span"] == {
        "lower": "2030-01-01T12:00:00Z",
        "upper": "2030-01-01T13:00:00Z",
        "lower_inc": True,
        "upper_inc": False,
        "empty": False,
    }
    assert client_doc["num_span"] == {
        "lower": "1.50",
        "upper": "2.50",
        "lower_inc": True,
        "upper_inc": False,
        "empty": False,
    }

    # TypeAdapter(Table).validate_json accepts CLIENT output and matches dump_json
    ta_tbl = TypeAdapter(RichJsonRow)
    validated = ta_tbl.validate_json(client_bytes)
    assert validated == row
    assert json.loads(ta_tbl.dump_json(validated)) == client_doc

    # Pydantic DTO and dataclass DTO produce identical JSON in CLIENT mode
    wire_types = importlib.import_module("pgdorm.runtime._primitives._wire_types")
    oids = importlib.import_module("pgdorm.runtime._primitives._codecs_oids")
    dto_cols = (
        wire_types.ColumnDesc(name="amount", type_oid=oids.OID_NUMERIC),
        wire_types.ColumnDesc(name="ts", type_oid=oids.OID_TIMESTAMPTZ),
        wire_types.ColumnDesc(name="dur", type_oid=oids.OID_INTERVAL),
        wire_types.ColumnDesc(name="span", type_oid=oids.OID_TSTZRANGE),
    )
    utc_ts = datetime(2030, 1, 1, 12, 0, 0, tzinfo=UTC)
    utc_span = pgt.Range(utc_ts, datetime(2030, 1, 1, 13, 0, 0, tzinfo=UTC))
    raw_tuple_row = (amount_val, utc_ts, dur_val, utc_span)
    pyd_dto = _RichPydDto(amount=amount_val, ts=utc_ts, dur=dur_val, span=utc_span)
    pyd_bytes = hydrate.rows_to_json_bytes(
        [raw_tuple_row], dto_cols, target=_RichPydDto, single=True
    )
    dc_bytes = hydrate.rows_to_json_bytes([raw_tuple_row], dto_cols, target=_RichDcDto, single=True)
    assert json.loads(pyd_bytes) == json.loads(dc_bytes)
    assert TypeAdapter(_RichPydDto).validate_json(dc_bytes) == pyd_dto


def test_server_json_types_arrays_ranges_and_non_table_fallbacks() -> None:
    jt = importlib.import_module("pgdorm.query._compile._compile_json_types")
    jo = importlib.import_module("pgdorm.query._compile._compile_json_obj")
    hydrate = importlib.import_module("pgdorm.runtime._primitives._hydrate")

    assert jo.table_has_secrets_or_sti(object, include_secrets=False) is False
    assert jt.format_server_json_col("x", None, include_secrets=False) == "x"
    assert jt.format_server_json_pg_type("x", "numeric") == "(x)::text"
    assert jt.format_server_json_pg_type("x", "numeric[]") == "(x)::text[]"
    assert "array_agg" in jt.format_server_json_pg_type("x", "timestamptz[]")
    assert "array_agg" in jt.format_server_json_pg_type("x", "interval[]")
    assert "json_agg" in jt.format_server_json_pg_type("x", "tstzrange[]")
    assert jt.format_server_json_pg_type("x", "text[]") == "x"
    assert "lower_inc" in jt.format_server_json_pg_type("x", "int4range")

    # _format_temporal_json covers both aware and naive datetime
    aware = datetime(2030, 1, 1, 12, 0, 0, tzinfo=UTC)
    naive = datetime(2030, 1, 1, 12, 0, 0)
    assert hydrate._format_temporal_json(aware) == "2030-01-01T12:00:00Z"
    assert hydrate._format_temporal_json(naive) == "2030-01-01T12:00:00"
