from decimal import Decimal
from enum import Enum, IntEnum, StrEnum
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm import Col
from pgdorm.testing import (
    PgContainerInfo,
    SpecRecord,
    TestDB,
    render_scenario_readme,
    write_or_check_readme,
)
from tests.models.inheritance.schema import (
    CardPayment,
    Payment,
    PaymentKind,
    PaymentType,
    WirePayment,
)


def test_strict_type_table_and_non_string_discriminator_lint() -> None:
    # 1. String-valued Enum / StrEnum is forbidden for TypeTable
    class BadStrKind(StrEnum):
        CARD = "card"

    with pytest.raises(pg.SchemaLintError, match="string"):

        class BadTypeTable(pg.TypeTable, enum=BadStrKind):
            bad_type_table_id: Col[int] = pg.pk()

    # 2. pg.discriminator() cannot point to a regular Table (must be a pg.TypeTable)
    class PlainRef(pg.Table):
        plain_ref_id: Col[int] = pg.pk(default=pg.identity())

    with pytest.raises(pg.SchemaLintError, match=r"pg\.TypeTable"):

        class BadDiscTarget(pg.Table):
            bad_disc_target_id: Col[int] = pg.pk(default=pg.identity())
            ref_id: Col[int] = pg.discriminator(PlainRef.plain_ref_id)

    # 3. String-annotated discriminator column is forbidden even when referencing a TypeTable
    with pytest.raises(pg.SchemaLintError, match="string"):

        class BadStrCol(pg.Table):
            bad_str_col_id: Col[int] = pg.pk(default=pg.identity())
            payment_type_id: Col[str] = pg.discriminator(PaymentType.payment_type_id)

    # 4. Raw string / raw int / wrong enum `variant=` are all forbidden
    with pytest.raises(pg.SchemaLintError, match="PaymentKind"):

        class BadStrVariant(Payment, variant="card"):
            extra: Col[str] = pg.col()

    with pytest.raises(pg.SchemaLintError, match="PaymentKind"):

        class BadIntVariant(Payment, variant=1):
            extra: Col[str] = pg.col()

    # 5. Duplicate variant registration is rejected
    with pytest.raises(pg.SchemaLintError, match="Duplicate variant"):

        class DupCard(Payment, variant=PaymentKind.CARD):
            extra: Col[str] = pg.col()

    # 6. Unknown key in explicit `codes=` mapping is rejected
    class OtherKind(IntEnum):
        A = 1

    with pytest.raises(pg.SchemaLintError, match="not in PaymentKind"):

        class BadCodes(pg.TypeTable, enum=PaymentKind, codes={OtherKind.A: "a"}):
            bad_codes_id: Col[PaymentKind] = pg.pk()


async def test_type_table_pk_widths_and_code_formatting_options(pg_db: TestDB) -> None:
    class DeliveryDefaultKind(IntEnum):
        DROP_OFF = 1
        HAND_OVER = 2

    class DeliveryCompactKind(IntEnum):
        DROP_OFF = 1
        HAND_OVER = 2

    class DeliveryBigKind(IntEnum):
        DROP_OFF = 1
        HAND_OVER = 2

    # Default: INTEGER (int4) PK + lowercase snake_case code (`hand_over`)
    class DeliveryDefaultType(pg.TypeTable, enum=DeliveryDefaultKind):
        delivery_default_type_id: Col[DeliveryDefaultKind] = pg.pk()

    # SMALLINT (int2) PK + kebab-case `code_fn` (`hand-over`)
    class DeliveryCompactType(
        pg.TypeTable,
        enum=DeliveryCompactKind,
        code_fn=lambda m: m.name.lower().replace("_", "-"),
    ):
        delivery_compact_type_id: Col[Annotated[DeliveryCompactKind, pg.Int2]] = pg.pk()

    # BIGINT (int8) PK + explicit `codes=` override (partial override falls back to default)
    class DeliveryBigType(
        pg.TypeTable,
        enum=DeliveryBigKind,
        codes={DeliveryBigKind.HAND_OVER: "in_person"},
    ):
        delivery_big_type_id: Col[Annotated[DeliveryBigKind, pg.BigInt]] = pg.pk()

    # UUID PK + preserved uppercase `code_fn` (`HAND_OVER`)
    class UuidKind(Enum):
        DROP_OFF = UUID("01960000-0000-7000-8000-000000000001")
        HAND_OVER = UUID("01960000-0000-7000-8000-000000000002")

    class DeliveryUuidType(pg.TypeTable, enum=UuidKind, code_fn=lambda m: m.name):
        delivery_uuid_type_id: Col[UuidKind] = pg.pk()

    await pg_db.create_all(
        DeliveryDefaultType, DeliveryCompactType, DeliveryBigType, DeliveryUuidType
    )

    # Verify physical PostgreSQL PK data types via read-only pg_catalog ORM
    col_types = await pg_db.all(
        pg.select(pgm.PgAttribute)
        .columns(
            pgm.PgClass.relname,
            pg.func("pg_catalog.format_type", pgm.PgAttribute.atttypid, pgm.PgAttribute.atttypmod),
        )
        .join(pgm.PgClass)
        .join(pgm.PgNamespace)
        .where(
            (pgm.PgNamespace.nspname == pg_db.schema)
            & (pgm.PgClass.relkind == "r")
            & pgm.PgAttribute.attname.like("%_id")
            & (pgm.PgAttribute.attnum > 0)
            & (pgm.PgAttribute.attisdropped == False)  # noqa: E712
        )
        .order_by(pgm.PgClass.relname.asc())
    )
    assert col_types == [
        ("delivery_big_type", "bigint"),
        ("delivery_compact_type", "smallint"),
        ("delivery_default_type", "integer"),
        ("delivery_uuid_type", "uuid"),
    ]

    # Verify auto-seeded rows and typed enum hydration for all 4 strategies
    def_rows = await pg_db.all(
        pg.select(DeliveryDefaultType).order_by(DeliveryDefaultType.delivery_default_type_id.asc())
    )
    assert [(r.delivery_default_type_id, r.code) for r in def_rows] == [
        (DeliveryDefaultKind.DROP_OFF, "drop_off"),
        (DeliveryDefaultKind.HAND_OVER, "hand_over"),
    ]
    assert def_rows[1].delivery_default_type_id is DeliveryDefaultKind.HAND_OVER

    cmp_rows = await pg_db.all(
        pg.select(DeliveryCompactType).order_by(DeliveryCompactType.delivery_compact_type_id.asc())
    )
    assert [(r.delivery_compact_type_id, r.code) for r in cmp_rows] == [
        (DeliveryCompactKind.DROP_OFF, "drop-off"),
        (DeliveryCompactKind.HAND_OVER, "hand-over"),
    ]

    big_rows = await pg_db.all(
        pg.select(DeliveryBigType).order_by(DeliveryBigType.delivery_big_type_id.asc())
    )
    assert [(r.delivery_big_type_id, r.code) for r in big_rows] == [
        (DeliveryBigKind.DROP_OFF, "drop_off"),
        (DeliveryBigKind.HAND_OVER, "in_person"),
    ]

    uuid_rows = await pg_db.all(
        pg.select(DeliveryUuidType).order_by(DeliveryUuidType.delivery_uuid_type_id.asc())
    )
    assert [(r.delivery_uuid_type_id, r.code) for r in uuid_rows] == [
        (UuidKind.DROP_OFF, "DROP_OFF"),
        (UuidKind.HAND_OVER, "HAND_OVER"),
    ]
    assert uuid_rows[1].delivery_uuid_type_id is UuidKind.HAND_OVER


async def test_discriminated_sti_auto_check_and_polymorphic_hydration(
    pg_db: TestDB,
    pg_snapshot: Any,
    pg_info: PgContainerInfo,
    request: pytest.FixtureRequest,
) -> None:
    await pg_db.create_all(PaymentType, Payment)

    # `PaymentType` lookup rows are automatically seeded idempotently by `create_all`!
    seeded = await pg_db.all(pg.select(PaymentType).order_by(PaymentType.payment_type_id.asc()))
    assert [(t.payment_type_id, t.code) for t in seeded] == [
        (PaymentKind.CARD, "card"),
        (PaymentKind.WIRE, "wire"),
    ]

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
    assert isinstance(card, CardPayment)
    assert card.payment_type_id is PaymentKind.CARD
    assert isinstance(wire, WirePayment)
    assert wire.payment_type_id is PaymentKind.WIRE

    # Polymorphic query on root `Payment` hydrates exact Python variant subclasses + IntEnum!
    all_payments = await pg_db.all(
        pg.select(Payment).order_by(Payment.payment_id.asc()).tag("inheritance.all_payments")
    )
    assert tuple(type(p) for p in all_payments) == (CardPayment, WirePayment)
    assert all_payments == pg_snapshot(name="polymorphic_payments")

    # Variant-scoped query auto-injects `WHERE "payment_type_id" = $1` (INT4)!
    q_cards = pg.select(CardPayment).tag("inheritance.card_payments")
    cards = await pg_db.all(q_cards)
    assert cards == [card]

    # Symmetric `JOIN payment_type USING (payment_type_id)` projects human-readable lookup codes!
    q_with_code = (
        pg.select(Payment)
        .join(PaymentType, require_using=True)
        .columns(Payment.payment_id, PaymentType.code, Payment.amount)
        .order_by(Payment.payment_id.asc())
        .tag("inheritance.payments_with_type_code")
    )
    assert await pg_db.all(q_with_code) == [
        (card.payment_id, "card", Decimal("49.99")),
        (wire.payment_id, "wire", Decimal("1250.00")),
    ]

    # Auto-generated PostgreSQL CHECK + FK constraints enforce strict variant invariants!
    class _Raw:
        class Payment(pg.Table, strict_pk=False):
            payment_type_id: Col[pg.Int4] = pg.col()
            amount: Col[Decimal] = pg.col()
            card_last4: Col[str | None] = pg.col(default=None)
            iban: Col[str | None] = pg.col(default=None)

    RawPayment = _Raw.Payment

    with pytest.raises(pg.CheckViolationError) as chk_card:
        await pg_db.execute(
            pg.insert(RawPayment).values(
                RawPayment(payment_type_id=1, amount=Decimal("10.00"), card_last4=None)
            )
        )
    assert chk_card.value.sqlstate == "23514"
    assert chk_card.value.constraint == "chk_payment_card"

    # Strict disjointness: a CARD row cannot also populate wire's exclusive `iban` column!
    with pytest.raises(pg.CheckViolationError) as chk_disjoint:
        await pg_db.execute(
            pg.insert(RawPayment).values(
                RawPayment(
                    payment_type_id=1,
                    amount=Decimal("10.00"),
                    card_last4="4242",
                    iban="DE89370400440532013000",
                )
            )
        )
    assert chk_disjoint.value.sqlstate == "23514"
    assert chk_disjoint.value.constraint == "chk_payment_card"

    # Unknown numeric type ID rejected by CHECK / FK before hitting the table
    with pytest.raises((pg.CheckViolationError, pg.ForeignKeyViolationError)):
        await pg_db.execute(
            pg.insert(RawPayment).values(RawPayment(payment_type_id=99, amount=Decimal("10.00")))
        )

    q_pk = (
        pg.select(Payment)
        .where(Payment.payment_id == card.payment_id)
        .tag("inheritance.get_payment")
    )
    plan_pk = await pg_db.explain(q_pk, disable_seqscan=True)
    plan_pk.assert_no_seq_scan()
    plan_pk.assert_uses_index("payment_pkey")

    compiled_cards = pg_db._compile(q_cards)

    # F2 live verification: STI UPDATE & DELETE on CardPayment never touch WirePayment rows!
    updated_cards = await pg_db.execute(
        pg.update(CardPayment)
        .set(amount=Decimal("55.00"))
        .allow_full_table(reason="reprice card payments only")
    )
    assert updated_cards == 1
    wire_after_update = await pg_db.one(pg.select(WirePayment))
    assert wire_after_update.amount == Decimal("1250.00")

    deleted_cards = await pg_db.execute(
        pg.delete(CardPayment).allow_full_table(reason="remove card payments only")
    )
    assert deleted_cards == 1
    assert await pg_db.all(pg.select(CardPayment)) == []
    assert len(await pg_db.all(pg.select(WirePayment))) == 1

    if pg_info.major_version == 18:
        assert plan_pk == pg_snapshot(name="plan_get_payment")
        readme_md, schema_svg = render_scenario_readme(
            title="Discriminated Single-Table Inheritance (STI) with `TypeTable` & Auto-`CHECK`",
            overview=(
                "Maps a discriminated sum type (`Payment` -> `CardPayment` | `WirePayment`) onto "
                "a `PaymentType` integer lookup table (`pg.TypeTable`, never string discriminators)"
                " with strict disjoint auto-`CHECK` constraints, polymorphic `IntEnum` hydration, "
                "and auto-scoped variant queries."
            ),
            tables=[PaymentType, Payment],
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
                    plan_summary="Scoped by payment_type_id = $1 (INT4)",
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
