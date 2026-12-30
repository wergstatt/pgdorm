"""Live PostgreSQL integration tests for JSON schema parity and qualified DML RETURNING."""

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, timezone
from decimal import Decimal

import pytest
from pydantic import BaseModel, TypeAdapter

import pgdorm as pgd
from pgdorm import types as pgt
from pgdorm.testing import TestDB
from tests.test_support.codecs_ddl_fixtures import RichJsonChild, RichJsonRow
from tests.test_support.dorm import Dormitory, FrontDeskNote, Region, Room, RoomCategoryType

pytestmark = pytest.mark.integration


class _RichRowPydDto(BaseModel):
    rich_json_row_id: int
    label: str
    amount: Decimal
    amounts: list[Decimal]
    ts: datetime
    dur: timedelta
    span: pgt.Range[datetime]
    num_span: pgt.Range[Decimal]
    int_span: pgt.Range[int]
    day: date
    at_time: time


@dataclass(frozen=True, kw_only=True, slots=True)
class _RichRowDcDto:
    rich_json_row_id: int
    label: str
    amount: Decimal
    amounts: list[Decimal]
    ts: datetime
    dur: timedelta
    span: pgt.Range[datetime]
    num_span: pgt.Range[Decimal]
    int_span: pgt.Range[int]
    day: date
    at_time: time


class _RichChildPydDto(BaseModel):
    rich_json_child_id: int
    fee: Decimal
    at: datetime
    interval_len: timedelta
    slot: pgt.Range[datetime]


class _RichParentWithChildrenDto(BaseModel):
    rich_json_row_id: int
    label: str
    amount: Decimal
    ts: datetime
    dur: timedelta
    span: pgt.Range[datetime]
    children: list[_RichChildPydDto]


async def test_json_server_client_pydantic_parity_under_non_utc_timezone(pg_db: TestDB) -> None:
    await pg_db.create_all(RichJsonRow, RichJsonChild)
    sydney_tz = timezone(timedelta(hours=11))
    ts_val = datetime(2030, 1, 1, 23, 0, 0, tzinfo=sydney_tz)
    span_val = pgt.Range(
        datetime(2030, 1, 1, 23, 0, 0, tzinfo=sydney_tz),
        datetime(2030, 1, 2, 0, 0, 0, tzinfo=sydney_tz),
    )
    rows_to_insert = [
        RichJsonRow(
            label="pos",
            amount=Decimal("12345678901234567.89"),
            amounts=[Decimal("1.25"), Decimal("2.50")],
            ts=ts_val,
            dur=timedelta(days=1, minutes=1, seconds=30),
            span=span_val,
            num_span=pgt.Range(Decimal("1.50"), Decimal("2.50")),
            int_span=pgt.Range(1, 5),
            day=date(2030, 1, 1),
            at_time=time(12, 30, 0),
        ),
        RichJsonRow(
            label="neg_and_zero",
            amount=Decimal("-0.005"),
            amounts=[Decimal("0.00")],
            ts=datetime(2030, 6, 15, 0, 0, 0, 125000, tzinfo=UTC),
            dur=timedelta(days=-1, seconds=-90),
            span=pgt.Range(empty=True),
            num_span=pgt.Range(Decimal(0), None),
            int_span=pgt.Range(None, 10, upper_inc=True),
            day=date(2030, 6, 15),
            at_time=time(0, 0, 0),
        ),
    ]
    inserted = await pg_db.all(
        pgd.insert(RichJsonRow).values(rows_to_insert).returning(RichJsonRow)
    )
    await pg_db.execute(
        pgd.insert(RichJsonChild).values(
            [
                RichJsonChild(
                    rich_json_row_id=inserted[0].rich_json_row_id,
                    fee=Decimal("99.95"),
                    at=ts_val,
                    interval_len=timedelta(seconds=0),
                    slot=span_val,
                ),
            ]
        )
    )

    # Execute inside a transaction with non-UTC session timezone (Australia/Sydney).
    async with pg_db.transaction(
        pgd.TxOptions(local_settings={"TimeZone": "Australia/Sydney"})
    ) as tx:
        q_tbl = pgd.select(RichJsonRow).order_by(RichJsonRow.rich_json_row_id.asc())
        tbl_rows = await tx.all(q_tbl)
        srv_tbl = await tx.json(q_tbl, mode=pgd.enums.JsonMode.SERVER)
        cli_tbl = await tx.json(q_tbl, mode=pgd.enums.JsonMode.CLIENT)
        ta_tbl = TypeAdapter(list[RichJsonRow])
        pyd_tbl = ta_tbl.dump_json(tbl_rows)

        assert json.loads(srv_tbl) == json.loads(cli_tbl) == json.loads(pyd_tbl)
        assert ta_tbl.validate_json(srv_tbl) == tbl_rows
        assert ta_tbl.validate_json(cli_tbl) == tbl_rows
        # Decimal must stay a JSON string so floats cannot lose precision.
        assert json.loads(srv_tbl)[0]["amount"] == "12345678901234567.89"
        assert json.loads(srv_tbl)[0]["ts"] == "2030-01-01T12:00:00Z"
        assert json.loads(srv_tbl)[0]["dur"] == "P1DT1M30S"

        # Flat .into(Pydantic DTO) and .into(dataclass DTO) parity
        q_pyd = q_tbl.into(_RichRowPydDto)
        pyd_rows = await tx.all(q_pyd)
        srv_dto = await tx.json(q_pyd, mode=pgd.enums.JsonMode.SERVER)
        cli_dto = await tx.json(q_pyd, mode=pgd.enums.JsonMode.CLIENT)
        ta_dto = TypeAdapter(list[_RichRowPydDto])
        assert json.loads(srv_dto) == json.loads(cli_dto) == json.loads(ta_dto.dump_json(pyd_rows))
        assert ta_dto.validate_json(srv_dto) == pyd_rows

        q_dc = q_tbl.into(_RichRowDcDto)
        srv_dc = await tx.json(q_dc, mode=pgd.enums.JsonMode.SERVER)
        cli_dc = await tx.json(q_dc, mode=pgd.enums.JsonMode.CLIENT)
        assert json.loads(srv_dc) == json.loads(cli_dc) == json.loads(srv_dto)

        # Nested include() parity under non-UTC timezone
        q_inc = (
            pgd.select(RichJsonRow)
            .include(
                pgd.include(
                    RichJsonChild,
                    alias="children",
                    order_by=RichJsonChild.rich_json_child_id.asc(),
                )
            )
            .order_by(RichJsonRow.rich_json_row_id.asc())
            .into(_RichParentWithChildrenDto)
        )
        inc_rows = await tx.all(q_inc)
        srv_inc = await tx.json(q_inc, mode=pgd.enums.JsonMode.SERVER)
        cli_inc = await tx.json(q_inc, mode=pgd.enums.JsonMode.CLIENT)
        ta_inc = TypeAdapter(list[_RichParentWithChildrenDto])
        assert json.loads(srv_inc) == json.loads(cli_inc) == json.loads(ta_inc.dump_json(inc_rows))
        assert ta_inc.validate_json(srv_inc) == inc_rows
        assert ta_inc.validate_json(cli_inc) == inc_rows


async def test_update_from_and_delete_using_whole_table_returning_with_optimistic_lock(
    pg_db: TestDB,
) -> None:
    await pg_db.create_all(RoomCategoryType, Region, Dormitory, Room, FrontDeskNote)
    reg = await pg_db.one(
        pgd.insert(Region).values(Region(code="EU", name="Europe")).returning(Region)
    )
    dorm = await pg_db.one(
        pgd.insert(Dormitory)
        .values(
            Dormitory(
                region_id=reg.region_id,
                code="LIS",
                name="Lisbon",
                city="Lisbon",
                country="PT",
                timezone="Europe/Lisbon",
                opened_on=date(2020, 1, 1),
                city_tax=Decimal("2.50"),
            )
        )
        .returning(Dormitory)
    )
    room = await pg_db.one(
        pgd.insert(Room)
        .values(
            Room(
                dormitory_id=dorm.dormitory_id,
                number="101",
                floor=1,
                room_category_type_id=RoomCategoryType.POD,
                max_guests=2,
            )
        )
        .returning(Room)
    )
    n1, n2 = await pg_db.all(
        pgd.insert(FrontDeskNote)
        .values(
            [
                FrontDeskNote(
                    dormitory_id=dorm.dormitory_id,
                    room_id=room.room_id,
                    message="initial-1",
                ),
                FrontDeskNote(
                    dormitory_id=dorm.dormitory_id,
                    room_id=room.room_id,
                    message="initial-2",
                ),
            ]
        )
        .returning(FrontDeskNote)
    )

    # 1. UPDATE ... FROM table where both tables share `dormitory_id` and `room_id`,
    #    returning whole optimistic_lock=True table (including qualified xmin).
    updated_from_tbl = await pg_db.all(
        pgd.update(FrontDeskNote)
        .from_(Room)
        .set(message="from-table")
        .where(
            (FrontDeskNote.room_id == Room.room_id)
            & (FrontDeskNote.front_desk_note_id == n1.front_desk_note_id)
        )
        .returning(FrontDeskNote)
    )
    assert len(updated_from_tbl) == 1
    assert updated_from_tbl[0].message == "from-table"
    assert updated_from_tbl[0].xmin != n1.xmin

    # 2. UPDATE ... FROM CTE (FOR UPDATE SKIP LOCKED queue claim pattern) with shared column name
    picked_cte = pgd.cte(
        "picked",
        pgd.select(FrontDeskNote)
        .columns(FrontDeskNote.front_desk_note_id, FrontDeskNote.dormitory_id)
        .where(FrontDeskNote.front_desk_note_id == n2.front_desk_note_id)
        .for_update(skip_locked=True),
    )
    claimed = await pg_db.all(
        pgd.update(FrontDeskNote)
        .from_(picked_cte)
        .set(message="claimed-via-cte")
        .where(FrontDeskNote.front_desk_note_id == picked_cte[FrontDeskNote.front_desk_note_id])
        .returning(FrontDeskNote)
    )
    assert len(claimed) == 1
    assert claimed[0].message == "claimed-via-cte"
    assert claimed[0].xmin != n2.xmin

    # 3. DELETE ... USING table with shared column names returning whole FrontDeskNote
    del_from_tbl = await pg_db.all(
        pgd.delete(FrontDeskNote)
        .using(Room)
        .where(
            (FrontDeskNote.room_id == Room.room_id)
            & (FrontDeskNote.front_desk_note_id == n1.front_desk_note_id)
        )
        .returning(FrontDeskNote)
    )
    assert [r.front_desk_note_id for r in del_from_tbl] == [n1.front_desk_note_id]

    # 4. DELETE ... USING CTE with shared column names returning whole FrontDeskNote
    del_cte = pgd.cte(
        "to_drop",
        pgd.select(FrontDeskNote)
        .columns(FrontDeskNote.front_desk_note_id, FrontDeskNote.room_id)
        .where(FrontDeskNote.front_desk_note_id == n2.front_desk_note_id),
    )
    del_from_cte = await pg_db.all(
        pgd.delete(FrontDeskNote)
        .using(del_cte)
        .where(FrontDeskNote.front_desk_note_id == del_cte[FrontDeskNote.front_desk_note_id])
        .returning(FrontDeskNote)
    )
    assert [r.front_desk_note_id for r in del_from_cte] == [n2.front_desk_note_id]
