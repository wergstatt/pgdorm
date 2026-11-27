from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

import pgdorm as pg
from pgdorm.testing import (
    PgContainerInfo,
    SpecRecord,
    TestDB,
    render_scenario_readme,
    write_or_check_readme,
)
from tests.models.inheritance.schema import CardPayment, Payment, WirePayment


async def test_discriminated_sti_auto_check_and_polymorphic_hydration(
    pg_db: TestDB,
    pg_snapshot: Any,
    pg_info: PgContainerInfo,
    request: pytest.FixtureRequest,
) -> None:
    await pg_db.create_all(Payment)

    card = await pg_db.one(
        pg.insert(CardPayment)
        .values(CardPayment(amount=Decimal("49.99"), card_last4="4242"))
        .returning(CardPayment)
        .tag("inheritance.insert_card")
    )
    wire = await pg_db.one(
        pg.insert(WirePayment)
        .values(WirePayment(amount=Decimal("1250.00"), iban="DE89370400440532013000"))
        .returning(WirePayment)
        .tag("inheritance.insert_wire")
    )
    assert isinstance(card, CardPayment) and card.kind == "card"
    assert isinstance(wire, WirePayment) and wire.kind == "wire"

    # Polymorphic query on root `Payment` hydrates exact Python variant subclasses!
    all_payments = await pg_db.all(
        pg.select(Payment).order_by(Payment.payment_id.asc()).tag("inheritance.all_payments")
    )
    assert [type(p) for p in all_payments] == [CardPayment, WirePayment]
    assert all_payments == pg_snapshot(name="polymorphic_payments")

    # Variant-scoped query auto-injects `WHERE "kind" = 'card'`!
    q_cards = pg.select(CardPayment).tag("inheritance.card_payments")
    cards = await pg_db.all(q_cards)
    assert cards == [card]

    # Auto-generated PostgreSQL CHECK constraints enforce strict variant invariants & disjointness!
    with pytest.raises(pg.CheckViolationError) as chk_card:
        await pg_db.execute_raw(t"""
            INSERT INTO {Payment} ("kind", "amount", "card_last4")
            VALUES ('card', 10.00, NULL)
        """)
    assert chk_card.value.sqlstate == "23514"
    assert chk_card.value.constraint == "chk_payment_card"

    # Strict disjointness: a 'card' row cannot also populate wire's exclusive `iban` column!
    with pytest.raises(pg.CheckViolationError) as chk_disjoint:
        await pg_db.execute_raw(t"""
            INSERT INTO {Payment} ("kind", "amount", "card_last4", "iban")
            VALUES ('card', 10.00, '4242', 'DE89370400440532013000')
        """)
    assert chk_disjoint.value.sqlstate == "23514"
    assert chk_disjoint.value.constraint == "chk_payment_card"

    with pytest.raises(pg.CheckViolationError) as chk_kind:
        await pg_db.execute_raw(t"""
            INSERT INTO {Payment} ("kind", "amount")
            VALUES ('crypto', 10.00)
        """)
    assert chk_kind.value.sqlstate == "23514"
    assert chk_kind.value.constraint == "chk_payment_kind_variants"

    q_pk = (
        pg.select(Payment)
        .where(Payment.payment_id == card.payment_id)
        .tag("inheritance.get_payment")
    )
    plan_pk = await pg_db.explain(q_pk, disable_seqscan=True)
    plan_pk.assert_no_seq_scan()
    plan_pk.assert_uses_index("payment_pkey")

    compiled_cards = pg_db._compile(q_cards)

    if pg_info.major_version == 18:
        assert plan_pk == pg_snapshot(name="plan_get_payment")
        readme_md, schema_svg = render_scenario_readme(
            title="Discriminated Single-Table Inheritance (STI) with Auto-`CHECK`",
            overview=(
                "Maps a discriminated sum type (`Payment` -> `CardPayment` | `WirePayment`) onto "
                "one PostgreSQL table with auto-generated `CHECK` constraints enforcing variant "
                "NOT NULL invariants, polymorphic hydration, and auto-scoped variant queries."
            ),
            tables=[Payment],
            records=[
                SpecRecord(
                    test_name="get_payment (polymorphic)",
                    sql=plan_pk.sql,
                    rtts=1,
                    plan_summary=plan_pk.summary(),
                ),
                SpecRecord(
                    test_name="card_payments (auto-scoped)",
                    sql=compiled_cards.sql,
                    rtts=1,
                    plan_summary="Scoped by kind = $1",
                ),
            ],
            test_file="test_inheritance.py",
        )
        write_or_check_readme(
            Path(__file__).with_name("README.md"),
            readme_md,
            svg_content=schema_svg,
            update=bool(request.config.getoption("--update-readmes")),
            check=bool(request.config.getoption("--check-readmes")),
        )
