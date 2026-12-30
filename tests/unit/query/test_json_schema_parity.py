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
from tests.test_support.dorm import Dormitory, GuestReview, Region

pytestmark = pytest.mark.unit


def _make_rich_table() -> type[pgd.Table]:
    return type(
        "RichJsonRow",
        (pgd.Table,),
        {
            "__annotations__": {
                "rich_json_row_id": pgd.Col[int],
                "label": pgd.Col[str],
                "amount": pgd.Col[Decimal],
                "amounts": pgd.Col[list[Decimal]],
                "ts": pgd.Col[datetime],
                "dur": pgd.Col[timedelta],
                "span": pgd.Col[pgt.Range[datetime]],
                "num_span": pgd.Col[pgt.Range[Decimal]],
                "int_span": pgd.Col[pgt.Range[int]],
                "day": pgd.Col[date],
                "at_time": pgd.Col[time],
            },
            "rich_json_row_id": pgd.pk(),
            "label": pgd.col(),
            "amount": pgd.col(),
            "amounts": pgd.col(),
            "ts": pgd.col(),
            "dur": pgd.col(),
            "span": pgd.col(),
            "num_span": pgd.col(),
            "int_span": pgd.col(),
            "day": pgd.col(),
            "at_time": pgd.col(),
        },
        schema="demo",
    )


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
    rich = _make_rich_table()
    rich_sql = pgd.compile(pgd.select(rich)).wrap_server_json(single=True).sql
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
    rich = _make_rich_table()
    sydney_tz = timezone(timedelta(hours=11))
    amount_val = Decimal("12345678901234567.89")
    dur_val = timedelta(days=1, minutes=1, seconds=30)
    row = rich(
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

    client_bytes = hydrate.rows_to_json_bytes([row], (), target=rich, single=True)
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
    ta_tbl = TypeAdapter(rich)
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
