"""Live PostgreSQL 18 verification for Field Note 3 (Nested .into(), split_load & pool.json)."""

from dataclasses import dataclass
from decimal import Decimal

import pytest

import pgdorm as pg
from pgdorm import Col
from pgdorm.testing import TestDB


class FnRegion(pg.Table, schema="public"):
    fn_region_id: Col[int] = pg.pk(default=pg.identity())
    name: Col[str] = pg.col()


class FnDorm(pg.Table, schema="public"):
    fn_dorm_id: Col[int] = pg.pk(default=pg.identity())
    fn_region_id: Col[int | None] = pg.fk(
        FnRegion.fn_region_id, default=None, on_delete=pg.enums.OnDelete.NO_ACTION
    )
    code: Col[str] = pg.col(unique=True)


class FnVisitor(pg.Table, schema="public"):
    fn_visitor_id: Col[int] = pg.pk(default=pg.identity())
    full_name: Col[str] = pg.col()


class FnStay(pg.Table, schema="public"):
    fn_stay_id: Col[int] = pg.pk(default=pg.identity())
    fn_dorm_id: Col[int] = pg.fk(FnDorm.fn_dorm_id, on_delete=pg.enums.OnDelete.NO_ACTION)
    fn_visitor_id: Col[int] = pg.fk(FnVisitor.fn_visitor_id, on_delete=pg.enums.OnDelete.NO_ACTION)
    reference_code: Col[str] = pg.col(unique=True)


class FnFolioItem(pg.Table, schema="public"):
    fn_folio_item_id: Col[int] = pg.pk(default=pg.identity())
    fn_stay_id: Col[int] = pg.fk(FnStay.fn_stay_id, on_delete=pg.enums.OnDelete.CASCADE)
    amount: Col[Decimal] = pg.col()


class FnReceipt(pg.Table, schema="public"):
    fn_receipt_id: Col[int] = pg.pk(default=pg.identity())
    fn_stay_id: Col[int] = pg.fk(FnStay.fn_stay_id, on_delete=pg.enums.OnDelete.CASCADE)
    amount: Col[Decimal] = pg.col()


@dataclass(frozen=True, kw_only=True, slots=True)
class _RegionDto:
    fn_region_id: int
    name: str


@dataclass(frozen=True, kw_only=True, slots=True)
class _DormDto:
    fn_dorm_id: int
    code: str
    fn_region: _RegionDto | None


@dataclass(frozen=True, kw_only=True, slots=True)
class _VisitorDto:
    fn_visitor_id: int
    full_name: str


@dataclass(frozen=True, kw_only=True, slots=True)
class _StayBoardDto:
    fn_stay_id: int
    reference_code: str
    fn_visitor: _VisitorDto
    fn_dorm: _DormDto


@pytest.mark.pg("==18")
async def test_field_note_nested_hydration_and_split_load(pg_db: TestDB) -> None:
    await pg_db.create_all(FnRegion, FnDorm, FnVisitor, FnStay, FnFolioItem, FnReceipt)
    iberia = await pg_db.one(
        pg.insert(FnRegion).values(FnRegion(name="Iberia")).returning(FnRegion)
    )
    lis = await pg_db.one(
        pg.insert(FnDorm)
        .values(FnDorm(code="LIS", fn_region_id=iberia.fn_region_id))
        .returning(FnDorm)
    )
    pop_up = await pg_db.one(pg.insert(FnDorm).values(FnDorm(code="POP")).returning(FnDorm))
    jumbo, pip = await pg_db.all(
        pg.insert_many(
            FnVisitor,
            [FnVisitor(full_name="Jumbo Kalahari"), FnVisitor(full_name="Pip Kinabatangan")],
        ).returning(FnVisitor)
    )
    s1, s2 = await pg_db.all(
        pg.insert_many(
            FnStay,
            [
                FnStay(
                    fn_dorm_id=lis.fn_dorm_id,
                    fn_visitor_id=jumbo.fn_visitor_id,
                    reference_code="NH-01",
                ),
                FnStay(
                    fn_dorm_id=pop_up.fn_dorm_id,
                    fn_visitor_id=pip.fn_visitor_id,
                    reference_code="NH-02",
                ),
            ],
        ).returning(FnStay)
    )
    await pg_db.execute(
        pg.insert_many(
            FnFolioItem,
            [
                FnFolioItem(fn_stay_id=s1.fn_stay_id, amount=Decimal("180.00")),
                FnFolioItem(fn_stay_id=s1.fn_stay_id, amount=Decimal("45.00")),
                FnFolioItem(fn_stay_id=s1.fn_stay_id, amount=Decimal("30.00")),
                FnFolioItem(fn_stay_id=s2.fn_stay_id, amount=Decimal("90.00")),
            ],
        )
    )
    await pg_db.execute(
        pg.insert_many(
            FnReceipt,
            [
                FnReceipt(fn_stay_id=s1.fn_stay_id, amount=Decimal("100.00")),
                FnReceipt(fn_stay_id=s1.fn_stay_id, amount=Decimal("155.00")),
            ],
        )
    )

    # 1. Explicit multi-hop nested .into() in 1 RTT with NULL-safe LEFT JOIN sub-DTO.
    async with pg_db.trace() as tr_nested:
        board = await pg_db.all(
            pg.select(FnStay)
            .join(FnVisitor)
            .join(FnDorm)
            .join(FnRegion, kind=pg.enums.JoinKind.LEFT)
            .order_by(FnStay.reference_code.asc())
            .into(_StayBoardDto)
        )
    assert tr_nested.rtts == 1
    assert len(board) == 2
    assert board[0].fn_dorm.fn_region == _RegionDto(fn_region_id=iberia.fn_region_id, name="Iberia")
    assert board[1].fn_dorm.fn_region is None
    assert not hasattr(board[0], "__dict__")

    # 2. Naive multi-1:N JOIN produces 3 x 2 = 6 Cartesian rows.
    cartesian = await pg_db.all(
        pg.select(FnStay)
        .join(FnFolioItem)
        .join(FnReceipt)
        .columns(FnStay.reference_code, FnFolioItem.fn_folio_item_id, FnReceipt.fn_receipt_id)
        .where(FnStay.reference_code == "NH-01")
    )
    assert len(cartesian) == 6

    # 3. split_load() avoids Cartesian multiplication in 2 RTTs.
    items_rel = pg.SplitRelation(
        name="items",
        child_table=FnFolioItem,
        child_fk=FnFolioItem.fn_stay_id,
        parent_key=FnStay.fn_stay_id,
    )
    receipts_rel = pg.SplitRelation(
        name="receipts",
        child_table=FnReceipt,
        child_fk=FnReceipt.fn_stay_id,
        parent_key=FnStay.fn_stay_id,
    )
    async with pg_db.trace() as tr_split:
        bundle = await pg_db.split_load(
            pg.select(FnStay).order_by(FnStay.reference_code.asc()),
            relations=(items_rel, receipts_rel),
        )
    assert tr_split.rtts == 2
    assert len(bundle.for_parent(items_rel, s1.fn_stay_id)) == 3
    assert len(bundle.for_parent(receipts_rel, s1.fn_stay_id)) == 2
    assert len(bundle.for_parent(receipts_rel, s2.fn_stay_id)) == 0

    # 4. pool.json() serializes directly in PostgreSQL in 1 RTT.
    async with pg_db.trace() as tr_json:
        raw_json = await pg_db.json(
            pg.select(FnStay).columns(FnStay.reference_code).order_by(FnStay.reference_code.asc())
        )
    assert tr_json.rtts == 1
    assert raw_json == b'[{"reference_code":"NH-01"},{"reference_code":"NH-02"}]'
