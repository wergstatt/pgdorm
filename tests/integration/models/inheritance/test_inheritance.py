from decimal import Decimal
from typing import Any

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
import pgdorm.migrate._catalog as pgm_catalog
from pgdorm import Col
from pgdorm.testing import (
    TestDB,
)
from tests.test_support.dorm import (
    DORM_CORE_TABLES,
    BankTransfer,
    CardPayment,
    Payment,
    PaymentMethod,
    PaymentMethodType,
    VoucherPayment,
)
from tests.test_support.factories import seed_full_dorm


def test_strict_type_table_and_non_string_discriminator_lint() -> None:
    # 1. Extra columns on TypeTable are forbidden
    with pytest.raises(pg.SchemaLintError, match="cannot declare additional columns"):

        class BadTypeTable(pg.TypeTable, schema="public"):
            CARD = 1
            extra: Col[str]

    # 2. pg.discriminator() cannot point to a regular Table (must be a pg.TypeTable)
    class PlainRef(pg.Table, schema="public"):
        plain_ref_id: Col[int] = pg.pk(default=pg.identity())

    with pytest.raises(pg.SchemaLintError, match=r"pg\.TypeTable"):

        class BadDiscTarget(pg.Table, schema="public"):
            bad_disc_target_id: Col[int] = pg.pk(default=pg.identity())
            ref_id: Col[int] = pg.discriminator(PlainRef.plain_ref_id)

    # 3. String-annotated discriminator column is forbidden even when referencing a TypeTable
    with pytest.raises(pg.SchemaLintError, match="string"):

        class BadStrCol(pg.Table, schema="public"):
            bad_str_col_id: Col[int] = pg.pk(default=pg.identity())
            payment_method_type_id: Col[str] = pg.discriminator(PaymentMethodType)

    # 4. Raw string / raw int / wrong enum `variant=` are all forbidden
    with pytest.raises(pg.SchemaLintError, match="PaymentMethodType"):

        class BadStrVariant(Payment, variant="card"):
            extra: Col[str] = pg.col()

    with pytest.raises(pg.SchemaLintError, match="PaymentMethodType"):

        class BadIntVariant(Payment, variant=1):
            extra: Col[str] = pg.col()

    # 5. Duplicate variant registration is rejected
    with pytest.raises(pg.SchemaLintError, match="Duplicate variant"):

        class DupCard(Payment, variant=PaymentMethod.CARD):
            extra: Col[str] = pg.col()

    # 6. Unknown key in explicit `codes=` mapping is rejected
    with pytest.raises(pg.SchemaLintError, match="not in BadCodesType"):

        class BadCodesType(pg.TypeTable, codes={"UNKNOWN": "a"}, schema="public"):
            CARD = 1


async def test_type_table_int4_pk_and_code_formatting_options(pg_db: TestDB) -> None:
    # Default: INTEGER (int4) PK + lowercase snake_case code (`hand_over`)
    class DeliveryDefaultType(pg.TypeTable, schema="public"):
        DROP_OFF = 1
        HAND_OVER = 2

    # Kebab-case `code_fn` (`hand-over`)
    class DeliveryKebabType(
        pg.TypeTable,
        code_fn=lambda m: m.name.lower().replace("_", "-"),
        schema="public",
    ):
        DROP_OFF = 1
        HAND_OVER = 2

    # Explicit `codes=` override (partial override falls back to default)
    class DeliveryCustomType(
        pg.TypeTable,
        codes={"HAND_OVER": "in_person"},
        schema="public",
    ):
        DROP_OFF = 1
        HAND_OVER = 2

    await pg_db.create_all(DeliveryDefaultType, DeliveryKebabType, DeliveryCustomType)

    # Verify physical PostgreSQL PK data types are always integer (int4)
    col_types = await pg_db.all(
        pg.select(pgm_catalog.PgAttribute)
        .columns(
            pgm.PgClass.relname,
            pg.func(
                "pg_catalog.format_type",
                pgm_catalog.PgAttribute.atttypid,
                pgm_catalog.PgAttribute.atttypmod,
            ),
        )
        .join(pgm.PgClass)
        .join(pgm.PgNamespace)
        .where(
            (pgm.PgNamespace.nspname == pg_db.schema)
            & (pgm.PgClass.relkind == "r")
            & pgm_catalog.PgAttribute.attname.like("%_id")
            & (pgm_catalog.PgAttribute.attnum > 0)
            & (pgm_catalog.PgAttribute.attisdropped == False)  # noqa: E712
        )
        .order_by(pgm.PgClass.relname.asc())
    )
    assert col_types == [
        ("delivery_custom_type", "integer"),
        ("delivery_default_type", "integer"),
        ("delivery_kebab_type", "integer"),
    ]

    # Verify auto-seeded rows and direct IntEnum hydration for all 3 formatting options
    def_rows = await pg_db.all(
        pg.select(DeliveryDefaultType).order_by(DeliveryDefaultType.pk.asc())
    )
    assert [(r, r.code) for r in def_rows] == [
        (DeliveryDefaultType.DROP_OFF, "drop_off"),
        (DeliveryDefaultType.HAND_OVER, "hand_over"),
    ]
    assert def_rows[1] is DeliveryDefaultType.HAND_OVER

    kebab_rows = await pg_db.all(pg.select(DeliveryKebabType).order_by(DeliveryKebabType.pk.asc()))
    assert [(r, r.code) for r in kebab_rows] == [
        (DeliveryKebabType.DROP_OFF, "drop-off"),
        (DeliveryKebabType.HAND_OVER, "hand-over"),
    ]

    custom_rows = await pg_db.all(
        pg.select(DeliveryCustomType).order_by(DeliveryCustomType.pk.asc())
    )
    assert [(r, r.code) for r in custom_rows] == [
        (DeliveryCustomType.DROP_OFF, "drop_off"),
        (DeliveryCustomType.HAND_OVER, "in_person"),
    ]


async def test_discriminated_sti_auto_check_and_polymorphic_hydration(dorm_db: TestDB) -> None:
    seed = await seed_full_dorm(dorm_db)
    booking_id = seed.bookings[0].booking_id

    # `PaymentMethodType` lookup rows are automatically seeded idempotently by `create_all`!
    seeded = await dorm_db.all(pg.select(PaymentMethodType).order_by(PaymentMethodType.pk.asc()))
    assert [(t, t.code) for t in seeded] == [
        (PaymentMethod.CARD, "card"),
        (PaymentMethod.TRANSFER, "transfer"),
        (PaymentMethod.VOUCHER, "voucher"),
    ]

    card = await dorm_db.one(
        pg.insert(CardPayment)
        .values(CardPayment(booking_id=booking_id, amount=Decimal("49.99"), card_last4="1111"))
        .returning(CardPayment)
        .tag("inheritance.insert_card")
    )
    transfer = await dorm_db.one(
        pg.insert(BankTransfer)
        .values(BankTransfer(booking_id=booking_id, amount=Decimal("1250.00"), iban="DE89370400"))
        .returning(BankTransfer)
        .tag("inheritance.insert_transfer")
    )
    assert isinstance(card, CardPayment)
    assert card.payment_method_type_id is PaymentMethod.CARD
    assert isinstance(transfer, BankTransfer)
    assert transfer.payment_method_type_id is PaymentMethod.TRANSFER

    # Polymorphic query on root `Payment` hydrates exact Python variant subclasses + IntEnum!
    all_payments = await dorm_db.all(
        pg.select(Payment).order_by(Payment.payment_id.asc()).tag("inheritance.all_payments")
    )
    assert tuple(type(p) for p in all_payments) == (
        CardPayment,
        BankTransfer,
        VoucherPayment,
        CardPayment,
        BankTransfer,
    )

    # Variant-scoped query auto-injects `WHERE payment_method_type_id = $1` (INT4)!
    cards = await dorm_db.all(
        pg.select(CardPayment).order_by(CardPayment.payment_id.asc()).tag("inheritance.cards")
    )
    assert cards[-1] == card
    assert {type(c) for c in cards} == {CardPayment}

    # Symmetric `JOIN payment_method_type USING (payment_method_type_id)` projects lookup codes!
    q_with_code = (
        pg.select(Payment)
        .join(PaymentMethodType, require_using=True)
        .columns(Payment.payment_id, PaymentMethodType.code, Payment.amount)
        .where(Payment.payment_id.in_any([card.payment_id, transfer.payment_id]))
        .order_by(Payment.payment_id.asc())
        .tag("inheritance.payments_with_type_code")
    )
    assert await dorm_db.all(q_with_code) == [
        (card.payment_id, "card", Decimal("49.99")),
        (transfer.payment_id, "transfer", Decimal("1250.00")),
    ]

    # Auto-generated PostgreSQL CHECK + FK constraints enforce strict variant invariants!
    class _Raw:
        class Payment(pg.Table, schema="desk"):
            payment_id: Col[int] = pg.pk(default=pg.identity())
            payment_method_type_id: Col[pg.Int4] = pg.col()
            booking_id: Col[int] = pg.col()
            amount: Col[Decimal] = pg.col()
            card_last4: Col[str | None] = pg.col(default=None)
            iban: Col[str | None] = pg.col(default=None)

    RawPayment = _Raw.Payment

    def raw(type_id: int, **cols: Any) -> RawPayment:
        return RawPayment(
            payment_method_type_id=type_id, booking_id=booking_id, amount=Decimal("10.00"), **cols
        )

    with pytest.raises(pg.CheckViolationError) as chk_card:
        await dorm_db.execute(pg.insert(RawPayment).values(raw(1, card_last4=None)))
    pay_snap = pgm.snapshot_from_tables(*DORM_CORE_TABLES, schema=dorm_db.schema).tables[
        "desk.payment"
    ]
    card_chk = next(c.name for c in pay_snap.checks if "card_last4 IS NOT NULL" in c.expr_sql)
    assert chk_card.value.sqlstate == "23514"
    assert chk_card.value.constraint == card_chk

    # Strict disjointness: a CARD row cannot also populate the transfer-only `iban` column!
    with pytest.raises(pg.CheckViolationError) as chk_disjoint:
        await dorm_db.execute(pg.insert(RawPayment).values(raw(1, card_last4="4242", iban="DE89")))
    assert chk_disjoint.value.sqlstate == "23514"
    assert chk_disjoint.value.constraint == card_chk

    # Unknown numeric type ID rejected by CHECK / FK before hitting the table
    with pytest.raises((pg.CheckViolationError, pg.ForeignKeyViolationError)):
        await dorm_db.execute(pg.insert(RawPayment).values(raw(99)))

    q_pk = (
        pg.select(Payment)
        .where(Payment.payment_id == card.payment_id)
        .tag("inheritance.get_payment")
    )
    plan_pk = await dorm_db.explain(q_pk, disable_seqscan=True)
    plan_pk.assert_no_seq_scan()
    assert pay_snap.primary_key_name is not None
    plan_pk.assert_uses_index(pay_snap.primary_key_name)

    # STI UPDATE & DELETE on CardPayment never touch the other variants' rows!
    updated_cards = await dorm_db.execute(
        pg.update(CardPayment)
        .set(amount=Decimal("55.00"))
        .allow_full_table(reason="reprice card payments only")
    )
    assert updated_cards == len(cards)
    transfers = await dorm_db.all(pg.select(BankTransfer).order_by(BankTransfer.payment_id.asc()))
    assert [t.amount for t in transfers] == [Decimal("1090.00"), Decimal("1250.00")]

    deleted_cards = await dorm_db.execute(
        pg.delete(CardPayment).allow_full_table(reason="remove card payments only")
    )
    assert deleted_cards == len(cards)
    assert await dorm_db.all(pg.select(CardPayment)) == []
    assert len(await dorm_db.all(pg.select(BankTransfer))) == 2


@pytest.mark.integration
async def test_sti_variant_type_table_fks_enforced_in_postgres(pg_db: TestDB) -> None:
    class ElemKindType(pg.TypeTable, schema="public"):
        NODE = 1
        BRANCH = 2

    class VoltKindType(pg.TypeTable, schema="public"):
        LV = 1
        MV = 2

    class GridAsset(pg.Table, schema="public"):
        grid_asset_id: pg.Col[int] = pg.pk(default=pg.identity())
        elem_kind_type_id: pg.Col[ElemKindType] = pg.discriminator(ElemKindType)
        name: pg.Col[str]

    class GridNode(GridAsset, variant=ElemKindType.NODE):
        volt_kind_type_id: pg.Col[VoltKindType]

    await pg_db.create_all(GridNode, GridAsset, VoltKindType, ElemKindType)

    # Physical root table has real Postgres FK to VoltKindType (plus ElemKindType).
    snap = await pgm.introspect_schema(pg_db, schema=pg_db.schema)
    fk_refs = {fk.ref_table for fk in snap.tables["grid_asset"].foreign_keys}
    assert {"elem_kind_type", "volt_kind_type"} <= fk_refs

    inserted = await pg_db.one(
        pg.insert(GridNode)
        .values(GridNode(name="busbar-1", volt_kind_type_id=VoltKindType.LV))
        .returning(GridNode)
    )
    assert inserted.volt_kind_type_id is VoltKindType.LV

    # Pruning a referenced VoltKindType member via migration is blocked by the Postgres FK!
    class V2:
        class VoltKindType(pg.TypeTable, schema="public"):
            MV = 2

    with pytest.raises(pg.RestrictViolationError):
        await pgm.sync_schema(
            pg_db, (ElemKindType, V2.VoltKindType, GridAsset), title="prune_lv_blocked"
        )


@pytest.mark.integration
async def test_sti_variant_uniques_and_checks_bind_only_their_own_rows(pg_db: TestDB) -> None:
    class StayTokenKindType(pg.TypeTable, schema="public"):
        ROOM_KEY = 1
        PEANUT_VOUCHER = 2

    class StayToken(pg.Table, schema="public"):
        stay_token_id: pg.Col[int] = pg.pk(default=pg.identity())
        stay_token_kind_type_id: pg.Col[StayTokenKindType] = pg.discriminator(StayTokenKindType)
        serial: pg.Col[str]

    class RoomKeyToken(StayToken, variant=StayTokenKindType.ROOM_KEY):
        floor: pg.Col[int | None] = pg.col(default=None)

    class PeanutVoucherToken(StayToken, variant=StayTokenKindType.PEANUT_VOUCHER):
        voucher_code: pg.Col[str] = pg.col(unique=True)
        peanuts_kg: pg.Col[int]

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (pg.Check(cls.peanuts_kg > 0),)

    await pg_db.create_all(StayTokenKindType, StayToken, RoomKeyToken, PeanutVoucherToken)
    plan = await pgm.plan_migration(
        pg_db, (StayTokenKindType, StayToken, RoomKeyToken, PeanutVoucherToken), schema=pg_db.schema
    )
    assert plan.ops == ()

    await pg_db.execute(
        pg.insert(PeanutVoucherToken).values(
            PeanutVoucherToken(serial="V-1", voucher_code="NUTS-1", peanuts_kg=5)
        )
    )
    with pytest.raises(pg.UniqueViolationError):
        await pg_db.execute(
            pg.insert(PeanutVoucherToken).values(
                PeanutVoucherToken(serial="V-2", voucher_code="NUTS-1", peanuts_kg=3)
            )
        )
    with pytest.raises(pg.CheckViolationError):
        await pg_db.execute(
            pg.insert(PeanutVoucherToken).values(
                PeanutVoucherToken(serial="V-3", voucher_code="NUTS-3", peanuts_kg=0)
            )
        )
    # The voucher rule never binds sibling room keys, which share the physical table.
    for floor in (1, 2):
        await pg_db.execute(
            pg.insert(RoomKeyToken).values(RoomKeyToken(serial=f"K-{floor}", floor=floor))
        )
    assert len(await pg_db.all(pg.select(RoomKeyToken))) == 2
