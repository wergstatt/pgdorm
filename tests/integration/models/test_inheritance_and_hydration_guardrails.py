from decimal import Decimal
from typing import Annotated

import pytest
from pydantic import TypeAdapter, ValidationError

import pgdorm as pg
from pgdorm import Col
from pgdorm.testing import TestDB
from tests.test_support.dorm import (
    CardPayment,
    CleaningTask,
    Guest,
    Payment,
    PaymentMethod,
    Species,
    TaskKind,
)
from tests.test_support.factories import seed_full_dorm


@pytest.mark.negative_guardrail
async def test_sti_variant_enforces_unique_index_in_postgres(pg_db: TestDB) -> None:
    class StiUniqueKindType(pg.TypeTable, schema=pg_db.schema):
        ALPHA = 1
        BETA = 2

    class StiUniqueRoot(pg.Table, schema=pg_db.schema):
        sti_unique_root_id: Col[int] = pg.pk()
        sti_unique_kind_type_id: Col[StiUniqueKindType] = pg.discriminator(StiUniqueKindType)

    class StiUniqueAlpha(StiUniqueRoot, variant=StiUniqueKindType.ALPHA):
        tag: Col[str]

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (pg.Index(cls.tag, unique=True),)

    await pg_db.create_all(StiUniqueKindType, StiUniqueRoot)
    await pg_db.execute(pg.insert(StiUniqueAlpha).values(StiUniqueAlpha(tag="dup")))
    with pytest.raises(pg.UniqueViolationError):
        await pg_db.execute(pg.insert(StiUniqueAlpha).values(StiUniqueAlpha(tag="dup")))


@pytest.mark.negative_guardrail
async def test_sti_variant_enforces_max_len_and_numeric_precision_in_postgres(
    pg_db: TestDB,
) -> None:
    class StiModKindType(pg.TypeTable, schema=pg_db.schema):
        ALPHA = 1

    class StiModRoot(pg.Table, schema=pg_db.schema):
        sti_mod_root_id: Col[int] = pg.pk()
        sti_mod_kind_type_id: Col[StiModKindType] = pg.discriminator(StiModKindType)

    class StiModAlpha(StiModRoot, variant=StiModKindType.ALPHA):
        short_code: Col[Annotated[str, pg.MaxLen(4)]] = pg.col()
        price: Col[Annotated[Decimal, pg.Numeric(6, 2)]] = pg.col()

    await pg_db.create_all(StiModKindType, StiModRoot)
    with pytest.raises(pg.PostgresError):
        await pg_db.execute(
            pg.insert(StiModAlpha).values(
                StiModAlpha(short_code="WAY_LONGER_THAN_FOUR", price=Decimal("1234567.8901"))
            )
        )


@pytest.mark.negative_guardrail
async def test_abstract_mixin_enforces_auto_type_table_fk_and_column_lints(pg_db: TestDB) -> None:
    class MixinLookupType(pg.TypeTable, schema=pg_db.schema):
        PRIMARY = 1

    class SharedLookupMixin(pg.Table, abstract=True, schema=pg_db.schema):
        mixin_lookup_type_id: Col[MixinLookupType]

    class MixinConsumer(SharedLookupMixin):
        mixin_consumer_id: Col[int] = pg.pk()

    await pg_db.create_all(MixinLookupType, MixinConsumer)
    await pg_db.execute(
        pg.insert(MixinConsumer).values(MixinConsumer(mixin_lookup_type_id=MixinLookupType.PRIMARY))
    )
    with pytest.raises(pg.PostgresError):
        await pg_db.drop_all(MixinLookupType, cascade=False)

    class BadKeywordMixin(pg.Table, abstract=True, schema=pg_db.schema):
        order: Col[str]
        species_type_id: Col[Species]
        maybe_uniq: Col[str | None] = pg.col(unique=True, default=None)

    with pytest.raises(pg.SchemaLintError):

        class BadKeywordConsumer(BadKeywordMixin):
            bad_keyword_consumer_id: Col[int] = pg.pk()


@pytest.mark.negative_guardrail
async def test_sti_variants_reject_mismatched_discriminator_values(
    pg_db: TestDB,
) -> None:
    with pytest.raises((ValueError, pg.SchemaLintError)):
        CardPayment(
            booking_id=1,
            amount=Decimal("10.00"),
            card_last4="4242",
            payment_method_type_id=PaymentMethod.VOUCHER,  # ty: ignore[unknown-argument]
        )

    with pytest.raises((ValueError, pg.SchemaLintError)):
        CleaningTask(
            room_id=1,
            summary="clean",
            task_kind_type_id=TaskKind.MAINTENANCE,  # ty: ignore[unknown-argument]
        )

    class LooseKindType(pg.TypeTable, schema=pg_db.schema):
        FIRST = 1
        SECOND = 2

    class LooseRoot(pg.Table, schema=pg_db.schema):
        loose_root_id: Col[int] = pg.pk()
        loose_kind_type_id: Col[LooseKindType] = pg.discriminator(LooseKindType)
        note: Col[str]

    class LooseFirst(LooseRoot, variant=LooseKindType.FIRST):
        opt_a: Col[str | None] = pg.col(default=None)

    class LooseSecond(LooseRoot, variant=LooseKindType.SECOND):
        opt_b: Col[str | None] = pg.col(default=None)

    await pg_db.create_all(LooseKindType, LooseRoot)
    with pytest.raises((ValueError, pg.SchemaLintError)):
        LooseFirst(
            note="spoofed",
            loose_kind_type_id=LooseKindType.SECOND,  # ty: ignore[unknown-argument]
        )


async def test_sti_root_create_dto_to_model_and_insert(dorm_db: TestDB) -> None:
    env = await seed_full_dorm(dorm_db)
    dto = pg.Create(
        Payment,
        booking_id=env.bookings[0].booking_id,
        amount=Decimal("25.00"),
        payment_method_type_id=PaymentMethod.CARD,
        card_last4="4242",
    )
    model = dto.to_model()
    inserted = await dorm_db.one(pg.insert(Payment).values(model).returning(Payment))
    assert inserted.amount == Decimal("25.00")


@pytest.mark.negative_guardrail
async def test_registry_freeze_blocks_late_sti_variant_and_table_rejects_duplicate_discriminator(
    pg_db: TestDB,
) -> None:
    class FreezeKindType(pg.TypeTable, schema=pg_db.schema):
        ALPHA = 1
        BETA = 2

    class FreezeRoot(pg.Table, schema=pg_db.schema):
        freeze_root_id: Col[int] = pg.pk()
        freeze_kind_type_id: Col[FreezeKindType] = pg.discriminator(FreezeKindType)

    class FreezeAlpha(FreezeRoot, variant=FreezeKindType.ALPHA):
        alpha_col: Col[str]

    pg.Registry(FreezeKindType, FreezeRoot).freeze()
    with pytest.raises(pg.SchemaLintError):

        class FreezeBeta(FreezeRoot, variant=FreezeKindType.BETA):
            beta_col: Col[str]

    with pytest.raises(pg.SchemaLintError):

        class DualDiscriminatorTable(pg.Table, schema=pg_db.schema):
            dual_discriminator_table_id: Col[int] = pg.pk()
            species_type_id: Col[Species] = pg.discriminator(Species)
            payment_method_type_id: Col[PaymentMethod] = pg.discriminator(PaymentMethod)


@pytest.mark.xfail(
    strict=True,
    reason=(
        "TypeAdapter(Guest).validate_python accepts and writes a caller-supplied value into "
        "generated column full_name, bypassing Guest.__init__ generated-column immutability"
    ),
)
async def test_pydantic_table_validator_rejects_manual_generated_column_assignment(
    dorm_db: TestDB,
) -> None:
    _ = dorm_db
    adapter = TypeAdapter(Guest)
    with pytest.raises((ValidationError, ValueError)):
        adapter.validate_python(
            {
                "email": "forged@dorm.pt",
                "first_name": "Ellie",
                "last_name": "Trunk",
                "full_name": "FORGED GENERATED VALUE",
            }
        )


@pytest.mark.negative_guardrail
async def test_composite_fk_subtype_exclusivity_and_floordiv_in_postgres(pg_db: TestDB) -> None:
    class EntryType(pg.TypeTable, schema=pg_db.schema):
        MESSAGE = 1
        COMMENT = 2

    class Entry(pg.Table, schema=pg_db.schema):
        entry_id: Col[int] = pg.pk()
        entry_type_id: Col[EntryType] = pg.col()
        title: Col[str] = pg.col()

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (pg.Unique(cls.entry_id, cls.entry_type_id),)

    class Message(pg.Table, schema=pg_db.schema):
        message_id: Col[int] = pg.pk()
        entry_id: Col[int] = pg.col()
        entry_type_id: Col[EntryType] = pg.generated(mode=pg.enums.GeneratedMode.STORED)
        body: Col[str] = pg.col()

        @classmethod
        def __generated__(cls) -> tuple[pg.Generated, ...]:
            return (pg.Generated(cls.entry_type_id, pg.lit(EntryType.MESSAGE)),)

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.Unique(cls.entry_id, cls.entry_type_id),
                pg.ForeignKey(
                    (cls.entry_id, cls.entry_type_id),
                    (Entry.entry_id, Entry.entry_type_id),
                    on_delete=pg.enums.OnDelete.CASCADE,
                ),
            )

    await pg_db.create_all(EntryType, Entry, Message)

    msg_entry = await pg_db.one(
        pg.insert(Entry)
        .values(Entry(entry_type_id=EntryType.MESSAGE, title="Hello"))
        .returning(Entry)
    )
    cmt_entry = await pg_db.one(
        pg.insert(Entry)
        .values(Entry(entry_type_id=EntryType.COMMENT, title="Reply"))
        .returning(Entry)
    )
    msg = await pg_db.one(
        pg.insert(Message)
        .values(Message(entry_id=msg_entry.entry_id, body="Body text"))
        .returning(Message)
    )
    assert msg.entry_type_id is EntryType.MESSAGE

    # 1. Wrong subtype rejected by composite FK
    with pytest.raises(pg.ForeignKeyViolationError):
        await pg_db.execute(
            pg.insert(Message).values(Message(entry_id=cmt_entry.entry_id, body="Wrong subtype"))
        )

    # 2. Mutating parent entry_type_id rejected by composite FK
    with pytest.raises(pg.ForeignKeyViolationError):
        await pg_db.execute(
            pg.update(Entry)
            .set(entry_type_id=EntryType.COMMENT)
            .where(Entry.entry_id == msg_entry.entry_id)
        )

    # 3. Duplicate 1:1 child rejected by composite UNIQUE
    with pytest.raises(pg.UniqueViolationError):
        await pg_db.execute(
            pg.insert(Message).values(Message(entry_id=msg_entry.entry_id, body="Duplicate child"))
        )

    # 4. Unambiguous Entry -> Message -> EntryType join works cleanly
    rows = await pg_db.all(
        pg.select(Entry)
        .left_join(Message)
        .join(EntryType)
        .columns(Entry.title, Message.body, EntryType.code)
        .order_by(Entry.entry_id.asc())
    )
    assert rows == [("Hello", "Body text", "message"), ("Reply", None, "comment")]

    # 5. ON DELETE CASCADE removes child cleanly
    await pg_db.execute(pg.delete(Entry).where(Entry.entry_id == msg_entry.entry_id))
    assert await pg_db.all(pg.select(Message)) == []

    # 6. Python-semantic floor division (//) on live PG 19 (including negatives and NULL)
    fdiv_row = await pg_db.one(
        pg.select_expr(
            pg.lit(-7) // 2,
            pg.lit(7) // -2,
            pg.lit(-7) // -2,
            pg.lit(Decimal(-7)) // 2,
            pg.lit(-7.0) // 2,
            pg.nullif(pg.lit(7), 7) // 2,
        )
    )
    assert fdiv_row == (-4, -4, 3, Decimal(-4), -4.0, None)
