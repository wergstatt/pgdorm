from decimal import Decimal

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
import pgdorm.migrate._catalog as pgm_catalog
from pgdorm import Col
from pgdorm.testing import (
    TestDB,
)
from tests.test_support.dorm import (
    DORM_CORE_TABLES,
    BankTransfer,
    BookingChannelType,
    BookingStatusType,
    CardPayment,
    Payment,
    PaymentMethod,
    PaymentMethodType,
    Region,
    VoucherPayment,
)
from tests.test_support.factories import seed_full_dorm


def test_strict_type_table_and_non_string_discriminator_lint() -> None:
    # 1. Extra columns on TypeTable are forbidden
    with pytest.raises(pgd.errors.SchemaLintError, match="cannot declare additional columns"):

        class BadTypeTable(pgd.TypeTable, schema="public"):
            CARD = 1
            extra: Col[str]

    # 2. pg.discriminator() cannot point to a regular Table (must be a pg.TypeTable)
    with pytest.raises(pgd.errors.SchemaLintError, match=r"pg\.TypeTable"):

        class BadDiscTarget(pgd.Table, schema="public"):
            bad_disc_target_id: Col[int] = pgd.pk()
            ref_id: Col[int] = pgd.discriminator(Region.region_id)

    # 3. String-annotated discriminator column is forbidden even when referencing a TypeTable
    with pytest.raises(pgd.errors.SchemaLintError, match="string"):

        class BadStrCol(pgd.Table, schema="public"):
            bad_str_col_id: Col[int] = pgd.pk()
            payment_method_type_id: Col[str] = pgd.discriminator(PaymentMethodType)

    # 4. Raw string / raw int / wrong enum `variant=` are all forbidden
    with pytest.raises(pgd.errors.SchemaLintError, match="PaymentMethodType"):

        class BadStrVariant(Payment, variant="card"):
            extra: Col[str] = pgd.col()

    with pytest.raises(pgd.errors.SchemaLintError, match="PaymentMethodType"):

        class BadIntVariant(Payment, variant=1):
            extra: Col[str] = pgd.col()

    # 5. Duplicate variant registration is rejected
    with pytest.raises(pgd.errors.SchemaLintError, match="Duplicate variant"):

        class DupCard(Payment, variant=PaymentMethod.CARD):
            extra: Col[str] = pgd.col()

    # 6. Unknown key in explicit `codes=` mapping is rejected
    with pytest.raises(pgd.errors.SchemaLintError, match="not in BadCodesType"):

        class BadCodesType(pgd.TypeTable, codes={"UNKNOWN": "a"}, schema="public"):
            CARD = 1


async def test_type_table_int4_pk_and_code_formatting_options(pg_db: TestDB) -> None:
    await pg_db.create_all(BookingStatusType, PaymentMethodType)

    # Verify physical PostgreSQL PK data types are always integer (int4)
    col_types = await pg_db.all(
        pgd.select(pgm_catalog.PgAttribute)
        .columns(
            pgdm.PgClass.relname,
            pgd.func(
                "pg_catalog.format_type",
                pgm_catalog.PgAttribute.atttypid,
                pgm_catalog.PgAttribute.atttypmod,
            ),
        )
        .join(pgdm.PgClass)
        .join(pgdm.PgNamespace)
        .where(
            (pgdm.PgNamespace.nspname == "core")
            & (pgdm.PgClass.relkind == "r")
            & pgm_catalog.PgAttribute.attname.like("%_id")
            & (pgm_catalog.PgAttribute.attnum > 0)
            & ~pgm_catalog.PgAttribute.attisdropped
        )
        .order_by(pgdm.PgClass.relname.asc())
    )
    assert ("booking_status_type", "integer") in col_types
    assert ("payment_method_type", "integer") in col_types

    # Verify auto-seeded rows and direct IntEnum hydration (including multi-word snake_case codes).
    status_rows = await pg_db.all(
        pgd.select(BookingStatusType).order_by(BookingStatusType.pk.asc())
    )
    assert [(r, r.code) for r in status_rows] == [
        (BookingStatusType.PENDING, "pending"),
        (BookingStatusType.CONFIRMED, "confirmed"),
        (BookingStatusType.CHECKED_IN, "checked_in"),
        (BookingStatusType.CHECKED_OUT, "checked_out"),
        (BookingStatusType.CANCELLED, "cancelled"),
    ]
    assert status_rows[2] is BookingStatusType.CHECKED_IN


async def test_discriminated_sti_auto_check_and_polymorphic_hydration(dorm_db: TestDB) -> None:
    seed = await seed_full_dorm(dorm_db)
    booking_id = seed.bookings[0].booking_id

    # `PaymentMethodType` lookup rows are automatically seeded idempotently by `create_all`!
    seeded = await dorm_db.all(pgd.select(PaymentMethodType).order_by(PaymentMethodType.pk.asc()))
    assert [(t, t.code) for t in seeded] == [
        (PaymentMethod.CARD, "card"),
        (PaymentMethod.TRANSFER, "transfer"),
        (PaymentMethod.VOUCHER, "voucher"),
    ]

    card = await dorm_db.one(
        pgd.insert(CardPayment)
        .values(CardPayment(booking_id=booking_id, amount=Decimal("49.99"), card_last4="1111"))
        .returning(CardPayment)
        .tag("inheritance.insert_card")
    )
    transfer = await dorm_db.one(
        pgd.insert(BankTransfer)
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
        pgd.select(Payment).order_by(Payment.payment_id.asc()).tag("inheritance.all_payments")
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
        pgd.select(CardPayment).order_by(CardPayment.payment_id.asc()).tag("inheritance.cards")
    )
    assert cards[-1] == card
    assert {type(c) for c in cards} == {CardPayment}

    # Symmetric `JOIN payment_method_type USING (payment_method_type_id)` projects lookup codes!
    q_with_code = (
        pgd.select(Payment)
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
    with pytest.raises(pgd.errors.CheckViolationError) as chk_card:
        await dorm_db.execute(
            pgd.insert(CardPayment).values(
                CardPayment(
                    booking_id=booking_id,
                    amount=Decimal("10.00"),
                    card_last4=None,
                )
            )
        )
    assert dorm_db.schema is not None
    pay_snap = pgdm.snapshot_from_tables(*DORM_CORE_TABLES, schema=dorm_db.schema).tables[
        "desk.payment"
    ]
    card_chk = next(c.name for c in pay_snap.checks if "card_last4 IS NOT NULL" in c.expr_sql)
    assert chk_card.value.sqlstate == "23514"
    assert chk_card.value.constraint_name == card_chk

    # Strict disjointness: a CARD row cannot also populate the transfer-only `iban` column!
    with pytest.raises(pgd.errors.CheckViolationError) as chk_disjoint:
        await dorm_db.execute(
            pgd.update(Payment).set(iban="DE89").where(Payment.payment_id == card.payment_id)
        )
    assert chk_disjoint.value.sqlstate == "23514"
    assert chk_disjoint.value.constraint_name == card_chk

    # Unknown numeric type ID rejected by CHECK / FK before hitting the table
    with pytest.raises((pgd.errors.CheckViolationError, pgd.errors.ForeignKeyViolationError)):
        await dorm_db.execute(
            pgd.update(Payment)
            .set(payment_method_type_id=99)
            .where(Payment.payment_id == card.payment_id)
        )

    q_pk = (
        pgd.select(Payment)
        .where(Payment.payment_id == card.payment_id)
        .tag("inheritance.get_payment")
    )
    plan_pk = await dorm_db.explain(q_pk, pgd.ExplainOptions(disable_seqscan=True))
    plan_pk.assert_no_seq_scan()
    assert pay_snap.primary_key_name is not None
    plan_pk.assert_uses_index(pay_snap.primary_key_name)

    # STI UPDATE & DELETE on CardPayment never touch the other variants' rows!
    updated_cards = await dorm_db.execute(
        pgd.update(CardPayment)
        .set(amount=Decimal("55.00"))
        .allow_full_table(reason="reprice card payments only")
    )
    assert updated_cards == len(cards)
    transfers = await dorm_db.all(pgd.select(BankTransfer).order_by(BankTransfer.payment_id.asc()))
    assert [t.amount for t in transfers] == [Decimal("1090.00"), Decimal("1250.00")]

    deleted_cards = await dorm_db.execute(
        pgd.delete(CardPayment).allow_full_table(reason="remove card payments only")
    )
    assert deleted_cards == len(cards)
    assert await dorm_db.all(pgd.select(CardPayment)) == []
    assert len(await dorm_db.all(pgd.select(BankTransfer))) == 2


@pytest.mark.integration
async def test_sti_variant_type_table_fks_enforced_in_postgres(dorm_db: TestDB) -> None:
    await seed_full_dorm(dorm_db)

    # Physical STI root table has a real Postgres FK to PaymentMethodType.
    snap = await pgdm.introspect_schema(dorm_db, schema="desk")
    fk_refs = {fk.ref_table for fk in snap.tables["payment"].foreign_keys}
    assert "payment_method_type" in fk_refs

    # Pruning a referenced PaymentMethodType member via migration is blocked by the Postgres FK!
    with pytest.raises(pgd.errors.RestrictViolationError):
        await pgdm.apply_ddl(
            dorm_db,
            pgdm.SyncTypeTable(
                table="payment_method_type",
                pk_column="payment_method_type_id",
                pk_pg_type="integer",
                seeds=(("2", "transfer"), ("3", "voucher")),
                prune=True,
            ),
            schema="core",
        )


@pytest.mark.integration
async def test_sti_variant_uniques_and_checks_bind_only_their_own_rows(pg_db: TestDB) -> None:
    class StayToken(pgd.Table, schema="public"):
        stay_token_id: pgd.Col[int] = pgd.pk()
        booking_channel_type_id: pgd.Col[BookingChannelType] = pgd.discriminator(BookingChannelType)
        serial: pgd.Col[str]

    class RoomKeyToken(StayToken, variant=BookingChannelType.DIRECT):
        floor: pgd.Col[int | None] = pgd.col(default=None)

    class PeanutVoucherToken(StayToken, variant=BookingChannelType.HERD_OTA):
        voucher_code: pgd.Col[str] = pgd.col(unique=True)
        peanuts_kg: pgd.Col[int]

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (pgd.Check(cls.peanuts_kg > 0),)

    await pg_db.create_all(BookingChannelType, StayToken, RoomKeyToken, PeanutVoucherToken)
    plan = await pgdm.plan_migration(
        pg_db,
        (BookingChannelType, StayToken, RoomKeyToken, PeanutVoucherToken),
        schema=pg_db.schema,
    )
    assert plan.ops == ()

    await pg_db.execute(
        pgd.insert(PeanutVoucherToken).values(
            PeanutVoucherToken(serial="V-1", voucher_code="NUTS-1", peanuts_kg=5)
        )
    )
    with pytest.raises(pgd.errors.UniqueViolationError):
        await pg_db.execute(
            pgd.insert(PeanutVoucherToken).values(
                PeanutVoucherToken(serial="V-2", voucher_code="NUTS-1", peanuts_kg=3)
            )
        )
    with pytest.raises(pgd.errors.CheckViolationError):
        await pg_db.execute(
            pgd.insert(PeanutVoucherToken).values(
                PeanutVoucherToken(serial="V-3", voucher_code="NUTS-3", peanuts_kg=0)
            )
        )
    # The voucher rule never binds sibling room keys, which share the physical table.
    for floor in (1, 2):
        await pg_db.execute(
            pgd.insert(RoomKeyToken).values(RoomKeyToken(serial=f"K-{floor}", floor=floor))
        )
    assert len(await pg_db.all(pgd.select(RoomKeyToken))) == 2


@pytest.mark.integration
async def test_sti_root_unique_and_super_constraints_dedup_live(pg_db: TestDB) -> None:
    from tests.test_support.model_schema_fixtures import (
        StiFiveV1,
        StiFiveV2,
        StiFiveV3,
        StiFiveV4,
        StiFiveV5,
        StiKindType,
        StiOneV1,
        StiRootFive,
        StiRootOne,
    )

    tables = (
        StiKindType,
        StiRootOne,
        StiOneV1,
        StiRootFive,
        StiFiveV1,
        StiFiveV2,
        StiFiveV3,
        StiFiveV4,
        StiFiveV5,
    )
    await pg_db.create_all(*tables)
    plan = await pgdm.plan_migration(pg_db, tables, schema="ext")
    assert plan.ops == ()

    snap = await pgdm.introspect_schema(pg_db, schema="ext")
    t_one = snap.tables["sti_root_one"]
    t_five = snap.tables["sti_root_five"]
    # Root's Unique(code) and Index(rank) are NOT duplicated per variant
    assert [u.columns for u in t_one.unique_constraints] == [("code",)]
    assert [u.columns for u in t_five.unique_constraints] == [("code",)]
    assert sorted(ix.columns for ix in t_one.indexes) == [
        ("rank",),
        ("sti_kind_type_id",),
    ]
    assert sorted(ix.columns for ix in t_five.indexes) == [
        ("rank",),
        ("sti_kind_type_id",),
    ]

    # Root Unique(code) enforces cross-variant uniqueness; V2's extra_val check still fires
    await pg_db.execute(pgd.insert(StiFiveV1).values(StiFiveV1(code="DUP-1", rank=1)))
    with pytest.raises(pgd.errors.UniqueViolationError):
        await pg_db.execute(
            pgd.insert(StiFiveV2).values(StiFiveV2(code="DUP-1", rank=2, extra_val=5))
        )
    with pytest.raises(pgd.errors.CheckViolationError):
        await pg_db.execute(
            pgd.insert(StiFiveV2).values(StiFiveV2(code="OK-2", rank=2, extra_val=0))
        )
    await pg_db.execute(pgd.insert(StiFiveV2).values(StiFiveV2(code="OK-2", rank=2, extra_val=5)))
    await pg_db.execute(pgd.insert(StiFiveV3).values(StiFiveV3(code="OK-3", rank=3, mixin_score=7)))
    assert len(await pg_db.all(pgd.select(StiRootFive))) == 3
