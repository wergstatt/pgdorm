from dataclasses import dataclass
from decimal import Decimal
from typing import NamedTuple, assert_type

import pytest
from pydantic import BaseModel

import pgdorm as pg
from pgdorm.testing import TestDB


class IntoCustomer(pg.Table, schema="public"):
    into_customer_id: pg.Col[int] = pg.pk(default=pg.identity())
    name: pg.Col[str] = pg.col()
    email: pg.Col[str] = pg.col()
    tier: pg.Col[str] = pg.col(default="free")


class IntoOrder(pg.Table, schema="public"):
    into_order_id: pg.Col[int] = pg.pk(default=pg.identity())
    into_customer_id: pg.Col[int] = pg.fk(
        IntoCustomer.into_customer_id, on_delete=pg.enums.OnDelete.NO_ACTION
    )
    sku: pg.Col[str] = pg.col()
    amount: pg.Col[Decimal] = pg.col()


@dataclass(frozen=True, kw_only=True, slots=True)
class _CustomerCard:
    into_customer_id: int
    name: str


class _OrderLineNT(NamedTuple):
    name: str
    sku: str
    amount: Decimal


class _CustomerSpendModel(BaseModel):
    name: str
    order_count: int
    total_spend: Decimal


class _InsertedOrderRef(NamedTuple):
    into_order_id: int
    sku: str


class _NameOnly(NamedTuple):
    name: str


async def test_into_named_projections_end_to_end(pg_db: TestDB) -> None:
    await pg_db.create_all(IntoCustomer, IntoOrder)

    alice = await pg_db.one(
        pg.insert(IntoCustomer)
        .values(IntoCustomer(name="Alice", email="alice@example.com", tier="pro"))
        .returning(IntoCustomer)
    )
    bob = await pg_db.one(
        pg.insert(IntoCustomer)
        .values(IntoCustomer(name="Bob", email="bob@example.com", tier="free"))
        .returning(IntoCustomer)
    )

    # 1. Returning.into(NamedTuple)
    inserted_ref = await pg_db.one(
        pg.insert(IntoOrder)
        .values(
            IntoOrder(
                into_customer_id=alice.into_customer_id,
                sku="BOOK-1",
                amount=Decimal("25.00"),
            )
        )
        .returning(IntoOrder.into_order_id, IntoOrder.sku)
        .into(_InsertedOrderRef)
    )
    assert_type(inserted_ref, _InsertedOrderRef)
    assert inserted_ref.sku == "BOOK-1"

    await pg_db.execute(
        pg.insert_many(
            IntoOrder,
            [
                IntoOrder(
                    into_customer_id=alice.into_customer_id,
                    sku="MUG-2",
                    amount=Decimal("15.50"),
                ),
                IntoOrder(
                    into_customer_id=bob.into_customer_id,
                    sku="PEN-3",
                    amount=Decimal("4.50"),
                ),
            ],
        )
    )

    # 2. Single-table auto-projection into @dataclass (emits ONLY declared fields, zero over-fetch!)
    q_cards = (
        pg.select(IntoCustomer).order_by(IntoCustomer.into_customer_id.asc()).into(_CustomerCard)
    )
    assert_type(q_cards, pg.Select[_CustomerCard])
    compiled_cards = pg.compile(q_cards)
    assert '"email"' not in compiled_cards.sql
    assert '"tier"' not in compiled_cards.sql
    cards = await pg_db.all(q_cards)
    assert_type(cards, list[_CustomerCard])
    assert cards == [
        _CustomerCard(into_customer_id=alice.into_customer_id, name="Alice"),
        _CustomerCard(into_customer_id=bob.into_customer_id, name="Bob"),
    ]

    # 3. Explicit multi-table join projection into NamedTuple + ReadPool + PreparedQuery + Stream
    q_lines = (
        pg.select(IntoOrder)
        .join(IntoCustomer, require_using=True)
        .columns(IntoCustomer.name, IntoOrder.sku, IntoOrder.amount)
        .order_by(IntoOrder.into_order_id.asc())
        .into(_OrderLineNT)
    )
    assert_type(q_lines, pg.Select[_OrderLineNT])
    ro = pg_db.read_only()
    lines = await ro.all(q_lines)
    assert_type(lines, list[_OrderLineNT])
    assert lines == [
        _OrderLineNT(name="Alice", sku="BOOK-1", amount=Decimal("25.00")),
        _OrderLineNT(name="Alice", sku="MUG-2", amount=Decimal("15.50")),
        _OrderLineNT(name="Bob", sku="PEN-3", amount=Decimal("4.50")),
    ]

    pq_cards = pg.prepare(
        pg.select(IntoCustomer)
        .where(IntoCustomer.tier == pg.param("tier", str))
        .into(_CustomerCard)
    )
    pro_cards = await ro.all(pq_cards.bind("pro"))
    assert_type(pro_cards, list[_CustomerCard])
    assert pro_cards == [_CustomerCard(into_customer_id=alice.into_customer_id, name="Alice")]

    streamed: list[_CustomerCard] = []
    async for batch in ro.stream(q_cards, batch_size=1):
        assert_type(batch, list[_CustomerCard])
        streamed.extend(batch)
    assert streamed == cards

    # 4. Aggregate projection into Pydantic BaseModel (calls model_validate) + pipeline
    q_spend = (
        pg.select(IntoOrder)
        .join(IntoCustomer, require_using=True)
        .columns(
            IntoCustomer.name,
            pg.count(IntoOrder.into_order_id).alias("order_count"),
            pg.sum(IntoOrder.amount).alias("total_spend"),
        )
        .group_by(IntoCustomer.name)
        .order_by(IntoCustomer.name.asc())
        .into(_CustomerSpendModel)
    )
    async with pg_db.pipeline() as pipe:
        h_spend = pipe.add(q_spend)
    spend = h_spend.all()
    assert_type(spend, list[_CustomerSpendModel])
    assert spend == [
        _CustomerSpendModel(name="Alice", order_count=2, total_spend=Decimal("40.50")),
        _CustomerSpendModel(name="Bob", order_count=1, total_spend=Decimal("4.50")),
    ]

    # 5. SetOp.into(Model) & WithQuery.into(Model)
    q_union = (
        pg.union(
            pg.select(IntoCustomer).columns(IntoCustomer.name).where(IntoCustomer.tier == "pro"),
            pg.select(IntoCustomer).columns(IntoCustomer.name).where(IntoCustomer.tier == "free"),
        )
        .order_by(pg.col_ref("name").asc())
        .into(_NameOnly)
    )
    assert await ro.all(q_union) == [_NameOnly(name="Alice"), _NameOnly(name="Bob")]

    c_pro = pg.cte("c_pro", pg.select(IntoCustomer).columns(IntoCustomer.name))
    q_with = pg.with_(
        c_pro,
        query=pg.select(c_pro).columns(c_pro.col("name")).order_by(c_pro.col("name").asc()),
    ).into(_NameOnly)
    assert await ro.all(q_with) == [_NameOnly(name="Alice"), _NameOnly(name="Bob")]

    # 6. Duplicate wire column names raise ValueError from Rust hydrator
    with pytest.raises(ValueError, match="Duplicate column name"):
        await ro.all(
            pg.select(IntoCustomer).columns(IntoCustomer.name, IntoCustomer.name).into(_NameOnly)
        )


def test_into_guardrails() -> None:
    @dataclass(frozen=True, slots=True)
    class _BadFieldDto:
        into_customer_id: int
        nonexistent_col: str

    with pytest.raises(TypeError, match=r"is a pg\.Table"):
        pg.select(IntoCustomer).into(IntoCustomer)
    with pytest.raises(
        TypeError, match=r"requires a @dataclass, NamedTuple, or Pydantic BaseModel"
    ):
        pg.select(IntoCustomer).into(int)
    with pytest.raises(pg.QueryBuildError, match="do not exist on IntoCustomer"):
        pg.select(IntoCustomer).into(_BadFieldDto)


class IntoRegion(pg.Table, schema="public"):
    into_region_id: pg.Col[int] = pg.pk(default=pg.identity())
    name: pg.Col[str] = pg.col()


class IntoDorm(pg.Table, schema="public"):
    into_dorm_id: pg.Col[int] = pg.pk(default=pg.identity())
    into_region_id: pg.Col[int] = pg.fk(
        IntoRegion.into_region_id, on_delete=pg.enums.OnDelete.NO_ACTION
    )
    name: pg.Col[str] = pg.col()


class IntoStay(pg.Table, schema="public"):
    into_stay_id: pg.Col[int] = pg.pk(default=pg.identity())
    into_customer_id: pg.Col[int] = pg.fk(
        IntoCustomer.into_customer_id, on_delete=pg.enums.OnDelete.NO_ACTION
    )
    into_dorm_id: pg.Col[int] = pg.fk(IntoDorm.into_dorm_id, on_delete=pg.enums.OnDelete.NO_ACTION)


class IntoReceipt(pg.Table, schema="public"):
    into_receipt_id: pg.Col[int] = pg.pk(default=pg.identity())
    into_stay_id: pg.Col[int] = pg.fk(IntoStay.into_stay_id, on_delete=pg.enums.OnDelete.NO_ACTION)
    amount: pg.Col[Decimal] = pg.col()


@dataclass(frozen=True, slots=True)
class _RegionCard:
    into_region_id: int
    name: str


@dataclass(frozen=True, kw_only=True, slots=True)
class _DormCard:
    into_dorm_id: int
    name: str
    into_region: _RegionCard


@dataclass(frozen=True, slots=True)
class _ReceiptCard:
    into_receipt_id: int
    amount: Decimal


@dataclass(frozen=True, slots=True)
class _StaySummary:
    into_stay_id: int
    into_customer: _CustomerCard
    into_dorm: _DormCard
    into_receipt: _ReceiptCard | None


async def test_into_nested_multi_hop_and_left_join_end_to_end(pg_db: TestDB) -> None:
    await pg_db.create_all(IntoRegion, IntoDorm, IntoCustomer, IntoStay, IntoReceipt)

    reg = await pg_db.one(
        pg.insert(IntoRegion).values(IntoRegion(name="Savanna")).returning(IntoRegion)
    )
    dorm = await pg_db.one(
        pg.insert(IntoDorm)
        .values(IntoDorm(into_region_id=reg.into_region_id, name="Baobab Hall"))
        .returning(IntoDorm)
    )
    alice = await pg_db.one(
        pg.insert(IntoCustomer)
        .values(IntoCustomer(name="Alice", email="alice@example.com"))
        .returning(IntoCustomer)
    )
    bob = await pg_db.one(
        pg.insert(IntoCustomer)
        .values(IntoCustomer(name="Bob", email="bob@example.com"))
        .returning(IntoCustomer)
    )
    stay_paid = await pg_db.one(
        pg.insert(IntoStay)
        .values(IntoStay(into_customer_id=alice.into_customer_id, into_dorm_id=dorm.into_dorm_id))
        .returning(IntoStay)
    )
    stay_unpaid = await pg_db.one(
        pg.insert(IntoStay)
        .values(IntoStay(into_customer_id=bob.into_customer_id, into_dorm_id=dorm.into_dorm_id))
        .returning(IntoStay)
    )
    receipt = await pg_db.one(
        pg.insert(IntoReceipt)
        .values(IntoReceipt(into_stay_id=stay_paid.into_stay_id, amount=Decimal("99.50")))
        .returning(IntoReceipt)
    )

    q = (
        pg.select(IntoStay)
        .join(IntoCustomer)
        .join(IntoDorm)
        .join(IntoRegion)
        .join(IntoReceipt, kind=pg.enums.JoinKind.LEFT)
        .order_by(IntoStay.into_stay_id.asc())
        .into(_StaySummary)
    )
    assert_type(q, pg.Select[_StaySummary])

    async with pg_db.trace() as tr:
        rows = await pg_db.all(q)
    assert tr.rtts == 1
    assert_type(rows, list[_StaySummary])
    expected_dorm = _DormCard(
        into_dorm_id=dorm.into_dorm_id,
        name="Baobab Hall",
        into_region=_RegionCard(into_region_id=reg.into_region_id, name="Savanna"),
    )
    assert rows == [
        _StaySummary(
            into_stay_id=stay_paid.into_stay_id,
            into_customer=_CustomerCard(into_customer_id=alice.into_customer_id, name="Alice"),
            into_dorm=expected_dorm,
            into_receipt=_ReceiptCard(
                into_receipt_id=receipt.into_receipt_id, amount=Decimal("99.50")
            ),
        ),
        _StaySummary(
            into_stay_id=stay_unpaid.into_stay_id,
            into_customer=_CustomerCard(into_customer_id=bob.into_customer_id, name="Bob"),
            into_dorm=expected_dorm,
            into_receipt=None,
        ),
    ]
