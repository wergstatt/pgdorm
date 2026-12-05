"""Cross-output-path equivalence matrix on live PostgreSQL 18.

Verifies that Direct Slot Hydration, DTO hydration, typed tuple projections,
Wire JSON Transcoding (`JsonMode.CLIENT`), Server JSON Aggregation (`JsonMode.SERVER`),
Arrow (`arrow()` / `copy_to_arrow()`), unnamed statements, and transaction-pooler
mode all return canonically identical values across a boundary-value corpus.
"""

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Annotated
from uuid import UUID

import pyarrow as pa
import pytest

import pgdorm as pg
from pgdorm import Col
from pgdorm.testing import PgContainerInfo, TestDB

ExactNumeric = Annotated[Decimal, pg.Numeric(precision=20, scale=6)]

_NIL_UUID = UUID("00000000-0000-0000-0000-000000000000")
_MAX_UUID = UUID("ffffffff-ffff-ffff-ffff-ffffffffffff")
_V7_UUID = UUID("0196a5d0-7c2a-7b8e-9f10-3a4b5c6d7e8f")


class BoundaryRecord(pg.Table, schema="public"):
    boundary_record_id: Col[int] = pg.pk(default=pg.identity())
    code: Col[str] = pg.col(unique=True)
    big_int: Col[int | None] = pg.col(default=None)
    small_int: Col[pg.Int4 | None] = pg.col(default=None)
    flag: Col[bool | None] = pg.col(default=None)
    amount: Col[ExactNumeric | None] = pg.col(default=None)
    ratio: Col[float | None] = pg.col(default=None)
    note: Col[str | None] = pg.col(default=None)
    ext_id: Col[UUID | None] = pg.col(default=None)
    recorded_at: Col[datetime | None] = pg.col(default=None)
    on_date: Col[date | None] = pg.col(default=None)
    at_time: Col[time | None] = pg.col(default=None)
    meta: Col[pg.Jsonb[pg.JsonValue] | None] = pg.col(default=None)


@dataclass(frozen=True, kw_only=True, slots=True)
class BoundaryDto:
    code: str
    big_int: int | None
    small_int: int | None
    flag: bool | None
    amount: Decimal | None
    ratio: float | None
    note: str | None
    ext_id: UUID | None
    recorded_at: datetime | None
    on_date: date | None
    at_time: time | None
    meta: pg.JsonValue | None


def _corpus() -> list[BoundaryRecord]:
    return [
        BoundaryRecord(
            code="r01_int8_min",
            big_int=-9_223_372_036_854_775_808,
            small_int=-2_147_483_648,
            flag=True,
            amount=Decimal("0.000000"),
            ratio=0.0,
            note="",
            ext_id=_NIL_UUID,
            recorded_at=datetime(1970, 1, 1, 0, 0, 0, tzinfo=UTC),
            on_date=date(1970, 1, 1),
            at_time=time(0, 0, 0),
            meta={},
        ),
        BoundaryRecord(
            code="r02_int8_max",
            big_int=9_223_372_036_854_775_807,
            small_int=2_147_483_647,
            flag=False,
            amount=Decimal("12345678901234.567890"),
            ratio=1e12,
            note="plain ascii",
            ext_id=_MAX_UUID,
            recorded_at=datetime(1999, 12, 31, 23, 59, 59, 999999, tzinfo=UTC),
            on_date=date(1999, 12, 31),
            at_time=time(23, 59, 59, 999999),
            meta=[],
        ),
        BoundaryRecord(
            code="r03_zero_neg_dec",
            big_int=0,
            small_int=0,
            flag=None,
            amount=Decimal("-0.000001"),
            ratio=-42.5,
            note='a"b\\c\nd\t',
            ext_id=_V7_UUID,
            recorded_at=datetime(2026, 6, 15, 12, 30, 45, 123456, tzinfo=UTC),
            on_date=date(2026, 6, 15),
            at_time=time(12, 30, 45, 123456),
            meta={"nested": {"k": [1, True, None, "v"]}, "empty": {}},
        ),
        BoundaryRecord(
            code="r04_unicode_cjk",
            big_int=42,
            small_int=-7,
            flag=True,
            amount=Decimal("99.950000"),
            ratio=3.125,
            note="🐘 café 日本語",
            ext_id=_V7_UUID,
            recorded_at=datetime(2000, 1, 1, 0, 0, 0, 1, tzinfo=UTC),
            on_date=date(2000, 1, 1),
            at_time=time(8, 15, 0),
            meta=["🐘", {"lang": "日本語"}],
        ),
        BoundaryRecord(code="r05_all_nulls"),
        BoundaryRecord(code="r06_bool_false", flag=False, big_int=-1, small_int=1),
        BoundaryRecord(code="r07_dec_neg", amount=Decimal("-9876543210.123456"), ratio=-0.25),
        BoundaryRecord(code="r08_empty_str", note="", meta={"empty_str": ""}),
        BoundaryRecord(code="r09_quotes_only", note='"""\\\\\n\r\t', meta=["a", "b"]),
        BoundaryRecord(
            code="r10_micro_ts", recorded_at=datetime(2030, 2, 28, 7, 8, 9, 500, tzinfo=UTC)
        ),
        BoundaryRecord(code="r11_leap_date", on_date=date(2024, 2, 29), at_time=time(6, 0, 0)),
        BoundaryRecord(
            code="r12_large_neg", big_int=-(10**15), small_int=-999, flag=True, ratio=2.5
        ),
    ]


def _norm_uuid(val: object) -> UUID | None:
    if val is None or isinstance(val, UUID):
        return val
    if isinstance(val, bytes):
        return UUID(bytes=val)
    return UUID(str(val))


def _norm_dt(val: object) -> datetime | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.astimezone(UTC)
    return datetime.fromisoformat(str(val)).astimezone(UTC)


def _norm_date(val: object) -> date | None:
    if val is None or isinstance(val, date):
        return val
    text = str(val)
    if text.startswith("DateDays(") and text.endswith(")"):
        return date(2000, 1, 1) + timedelta(days=int(text[9:-1]))
    return date.fromisoformat(text)


def _norm_time(val: object) -> time | None:
    if val is None or isinstance(val, time):
        return val
    text = str(val)
    if text.startswith("TimeMicros(") and text.endswith(")"):
        us = int(text[11:-1])
        secs, rem_us = divmod(us, 1_000_000)
        mins, sec = divmod(secs, 60)
        hour, minute = divmod(mins, 60)
        return time(hour, minute, sec, rem_us)
    return time.fromisoformat(text)


def _norm_meta(val: object) -> object:
    if isinstance(val, str):
        return json.loads(val)
    return val


def _canonicalize(row: dict[str, object]) -> dict[str, object]:
    raw_amount = row["amount"]
    raw_ratio = row["ratio"]
    return {
        "code": str(row["code"]),
        "big_int": None if row["big_int"] is None else int(str(row["big_int"])),
        "small_int": None if row["small_int"] is None else int(str(row["small_int"])),
        "flag": row["flag"],
        "amount": None if raw_amount is None else Decimal(str(raw_amount)),
        "ratio": None if raw_ratio is None else float(str(raw_ratio)),
        "note": row["note"],
        "ext_id": _norm_uuid(row["ext_id"]),
        "recorded_at": _norm_dt(row["recorded_at"]),
        "on_date": _norm_date(row["on_date"]),
        "at_time": _norm_time(row["at_time"]),
        "meta": _norm_meta(row["meta"]),
    }


def _from_obj(obj: BoundaryRecord | BoundaryDto) -> dict[str, object]:
    return _canonicalize(
        {
            "code": obj.code,
            "big_int": obj.big_int,
            "small_int": obj.small_int,
            "flag": obj.flag,
            "amount": obj.amount,
            "ratio": obj.ratio,
            "note": obj.note,
            "ext_id": obj.ext_id,
            "recorded_at": obj.recorded_at,
            "on_date": obj.on_date,
            "at_time": obj.at_time,
            "meta": obj.meta,
        }
    )


def _parse_json_rows(raw: bytes) -> list[dict[str, object]]:
    parsed = json.loads(raw, parse_float=Decimal)
    assert isinstance(parsed, list)
    return [_canonicalize(item) for item in parsed]


async def _assert_json_modes(pool: pg.Pool, expected: list[dict[str, object]]) -> None:
    q = pg.select(BoundaryRecord).order_by(BoundaryRecord.code.asc())
    assert _parse_json_rows(await pool.json(q, mode=pg.enums.JsonMode.CLIENT)) == expected
    assert _parse_json_rows(await pool.json(q, mode=pg.enums.JsonMode.SERVER)) == expected

    one_q = pg.select(BoundaryRecord).where(BoundaryRecord.code == "r03_zero_neg_dec")
    empty_q = pg.select(BoundaryRecord).where(BoundaryRecord.code.is_null())
    for mode in (pg.enums.JsonMode.CLIENT, pg.enums.JsonMode.SERVER):
        one_raw = await pool.json_one(one_q, mode=mode)
        assert _canonicalize(json.loads(one_raw, parse_float=Decimal)) == expected[2]
        assert await pool.json(empty_q, mode=mode) == b"[]"
        with pytest.raises(pg.NoResultError):
            await pool.json_one(empty_q, mode=mode)
        with pytest.raises(pg.MultipleResultsError):
            await pool.json_one(q, mode=mode)

    ins_ret = (
        pg.insert(BoundaryRecord)
        .values(BoundaryRecord(code="r99_dml_server_json", big_int=77, flag=True))
        .returning(BoundaryRecord.code, BoundaryRecord.big_int, BoundaryRecord.flag)
    )
    dml_obj = json.loads(await pool.json_one(ins_ret, mode=pg.enums.JsonMode.SERVER))
    assert dml_obj == {"code": "r99_dml_server_json", "big_int": 77, "flag": True}
    await pool.execute(
        pg.delete(BoundaryRecord).where(BoundaryRecord.code == "r99_dml_server_json")
    )


async def _assert_arrow_and_empty(pool: pg.Pool, expected: list[dict[str, object]]) -> None:
    q = pg.select(BoundaryRecord).order_by(BoundaryRecord.code.asc())
    arrow_tbl = pa.table(await pool.arrow(q))
    arrow_rows = [_canonicalize(r) for r in arrow_tbl.to_pylist()]
    assert arrow_rows == expected

    copy_tbl = pa.table(await pool.copy_to_arrow(pg.select(BoundaryRecord)))
    copy_rows = sorted(
        [_canonicalize(r) for r in copy_tbl.to_pylist()],
        key=lambda r: str(r["code"]),
    )
    assert copy_rows == expected

    empty_q = pg.select(BoundaryRecord).where(BoundaryRecord.code.is_null())
    assert await pool.all(empty_q) == []
    assert pa.table(await pool.arrow(empty_q)).num_rows == 0
    assert pa.table(await pool.copy_to_arrow(empty_q)).num_rows == 0


@pytest.mark.pg("==18")
async def test_cross_output_path_equivalence_matrix(
    pg_db: TestDB, pg_info: PgContainerInfo
) -> None:
    await pg_db.create_all(BoundaryRecord)
    corpus = _corpus()
    await pg_db.insert_many(corpus)
    expected = [_from_obj(r) for r in corpus]
    q = pg.select(BoundaryRecord).order_by(BoundaryRecord.code.asc())

    # 1. Direct Slot Hydration
    slot_rows = await pg_db.all(q)
    assert [_from_obj(r) for r in slot_rows] == expected

    # 2. Dataclass DTO hydration (.into())
    dto_rows = await pg_db.all(q.into(BoundaryDto))
    assert [_from_obj(r) for r in dto_rows] == expected

    # 3. 8-column typed tuple projection
    tuple_rows = await pg_db.all(
        pg.select(BoundaryRecord)
        .columns(
            BoundaryRecord.code,
            BoundaryRecord.big_int,
            BoundaryRecord.small_int,
            BoundaryRecord.flag,
            BoundaryRecord.amount,
            BoundaryRecord.ratio,
            BoundaryRecord.note,
            BoundaryRecord.ext_id,
        )
        .order_by(BoundaryRecord.code.asc())
    )
    assert [
        (
            r["code"],
            r["big_int"],
            r["small_int"],
            r["flag"],
            r["amount"],
            r["ratio"],
            r["note"],
            r["ext_id"],
        )
        for r in expected
    ] == tuple_rows

    # 4 & 5. Wire JSON Transcoding (JsonMode.CLIENT) and Server JSON Aggregation (JsonMode.SERVER)
    await _assert_json_modes(pg_db, expected)

    # 6. Arrow (arrow() & copy_to_arrow()) and empty result invariants
    await _assert_arrow_and_empty(pg_db, expected)

    # 7. Unnamed statements & transaction-pooler mode
    async with await pg.Pool.connect(
        pg_db.dsn,
        search_path=pg_db.schema,
        prepared_statements=False,
    ) as unnamed_pool:
        assert [_from_obj(r) for r in await unnamed_pool.all(q)] == expected
        assert (
            _parse_json_rows(await unnamed_pool.json(q, mode=pg.enums.JsonMode.SERVER)) == expected
        )

    async with await pg.Pool.connect(
        pg_db.dsn,
        search_path=pg_db.schema,
        pool_mode=pg.enums.PoolMode.TRANSACTION,
        prepared_statements=False,
    ) as tx_pool:
        assert [_from_obj(r) for r in await tx_pool.all(q)] == expected
        assert _parse_json_rows(await tx_pool.json(q, mode=pg.enums.JsonMode.CLIENT)) == expected
        assert _parse_json_rows(await tx_pool.json(q, mode=pg.enums.JsonMode.SERVER)) == expected
