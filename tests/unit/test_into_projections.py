from dataclasses import dataclass
from decimal import Decimal
from typing import NamedTuple, assert_type

import pytest
from pydantic import BaseModel

import pgdorm as pg
from pgdorm.testing import TestDB


class _IntoCustomer(pg.Table, name="into_customer"):
    into_customer_id: pg.Col[int] = pg.pk(default=pg.identity())
    name: pg.Col[str] = pg.col()
    email: pg.Col[str] = pg.col()
    tier: pg.Col[str] = pg.col(default="free")


class _IntoOrder(pg.Table, name="into_order"):
    into_order_id: pg.Col[int] = pg.pk(default=pg.identity())
    into_customer_id: pg.Col[int] = pg.fk(_IntoCustomer.into_customer_id)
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
    await pg_db.create_all(_IntoCustomer, _IntoOrder)

    alice = await pg_db.one(
        pg.insert(_IntoCustomer)
        .values(_IntoCustomer(name="Alice", email="alice@example.com", tier="pro"))
        .returning(_IntoCustomer)
    )
    bob = await pg_db.one(
        pg.insert(_IntoCustomer)
        .values(_IntoCustomer(name="Bob", email="bob@example.com", tier="free"))
        .returning(_IntoCustomer)
    )

    # 1. Returning.into(NamedTuple)
    inserted_ref = await pg_db.one(
        pg.insert(_IntoOrder)
        .values(
            _IntoOrder(
                into_customer_id=alice.into_customer_id,
                sku="BOOK-1",
                amount=Decimal("25.00"),
            )
        )
        .returning(_IntoOrder.into_order_id, _IntoOrder.sku)
        .into(_InsertedOrderRef)
    )
    assert_type(inserted_ref, _InsertedOrderRef)
    assert inserted_ref.sku == "BOOK-1"

    await pg_db.execute(
        pg.insert_many(
            _IntoOrder,
            [
                _IntoOrder(
                    into_customer_id=alice.into_customer_id,
                    sku="MUG-2",
                    amount=Decimal("15.50"),
                ),
                _IntoOrder(
                    into_customer_id=bob.into_customer_id,
                    sku="PEN-3",
                    amount=Decimal("4.50"),
                ),
            ],
        )
    )

    # 2. Single-table auto-projection into @dataclass (emits ONLY declared fields, zero over-fetch!)
    q_cards = (
        pg.select(_IntoCustomer).order_by(_IntoCustomer.into_customer_id.asc()).into(_CustomerCard)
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
        pg.select(_IntoOrder)
        .join(_IntoCustomer, require_using=True)
        .columns(_IntoCustomer.name, _IntoOrder.sku, _IntoOrder.amount)
        .order_by(_IntoOrder.into_order_id.asc())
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
        pg.select(_IntoCustomer)
        .where(_IntoCustomer.tier == pg.param("tier", str))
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
        pg.select(_IntoOrder)
        .join(_IntoCustomer, require_using=True)
        .columns(
            _IntoCustomer.name,
            pg.count(_IntoOrder.into_order_id).alias("order_count"),
            pg.sum(_IntoOrder.amount).alias("total_spend"),
        )
        .group_by(_IntoCustomer.name)
        .order_by(_IntoCustomer.name.asc())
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
            pg.select(_IntoCustomer).columns(_IntoCustomer.name).where(_IntoCustomer.tier == "pro"),
            pg.select(_IntoCustomer)
            .columns(_IntoCustomer.name)
            .where(_IntoCustomer.tier == "free"),
        )
        .order_by(pg.col_ref("name").asc())
        .into(_NameOnly)
    )
    assert await ro.all(q_union) == [_NameOnly(name="Alice"), _NameOnly(name="Bob")]

    c_pro = pg.cte("c_pro", pg.select(_IntoCustomer).columns(_IntoCustomer.name))
    q_with = pg.with_(
        c_pro,
        query=pg.select(c_pro).columns(c_pro.col("name")).order_by(c_pro.col("name").asc()),
    ).into(_NameOnly)
    assert await ro.all(q_with) == [_NameOnly(name="Alice"), _NameOnly(name="Bob")]

    # 6. Duplicate wire column names raise ValueError from Rust hydrator
    with pytest.raises(ValueError, match="Duplicate column name"):
        await ro.all(
            pg.select(_IntoCustomer).columns(_IntoCustomer.name, _IntoCustomer.name).into(_NameOnly)
        )


def test_into_guardrails() -> None:
    @dataclass(frozen=True, slots=True)
    class _BadFieldDto:
        into_customer_id: int
        nonexistent_col: str

    with pytest.raises(TypeError, match=r"is a pg\.Table"):
        pg.select(_IntoCustomer).into(_IntoCustomer)
    with pytest.raises(
        TypeError, match=r"requires a @dataclass, NamedTuple, or Pydantic BaseModel"
    ):
        pg.select(_IntoCustomer).into(int)
    with pytest.raises(pg.QueryBuildError, match="do not exist on _IntoCustomer"):
        pg.select(_IntoCustomer).into(_BadFieldDto)
