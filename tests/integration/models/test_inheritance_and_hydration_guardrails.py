from decimal import Decimal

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


async def test_sti_variant_enforces_unique_index_in_postgres(pg_db: TestDB) -> None:
    with pytest.raises(pg.UniqueViolationError):  # noqa: PT012

        class StiUniqueKindType(pg.TypeTable, schema=pg_db.schema):
            ALPHA = 1
            BETA = 2

        class StiUniqueRoot(pg.Table, schema=pg_db.schema):
            sti_unique_root_id: Col[int] = pg.pk(default=pg.identity())
            sti_unique_kind_type_id: Col[StiUniqueKindType] = pg.discriminator(StiUniqueKindType)

        class StiUniqueAlpha(StiUniqueRoot, variant=StiUniqueKindType.ALPHA):
            tag: Col[str]

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Index(cls.tag, unique=True),)

        await pg_db.create_all(StiUniqueKindType, StiUniqueRoot)
        await pg_db.execute(pg.insert(StiUniqueAlpha).values(StiUniqueAlpha(tag="dup")))
        await pg_db.execute(pg.insert(StiUniqueAlpha).values(StiUniqueAlpha(tag="dup")))


async def test_sti_variant_enforces_max_len_and_numeric_precision_in_postgres(
    pg_db: TestDB,
) -> None:
    with pytest.raises(pg.PostgresError):  # noqa: PT012

        class StiModKindType(pg.TypeTable, schema=pg_db.schema):
            ALPHA = 1

        class StiModRoot(pg.Table, schema=pg_db.schema):
            sti_mod_root_id: Col[int] = pg.pk(default=pg.identity())
            sti_mod_kind_type_id: Col[StiModKindType] = pg.discriminator(StiModKindType)

        class StiModAlpha(StiModRoot, variant=StiModKindType.ALPHA):
            short_code: Col[str] = pg.col(max_len=4)
            price: Col[Decimal] = pg.col(precision=6, scale=2)

        await pg_db.create_all(StiModKindType, StiModRoot)
        await pg_db.execute(
            pg.insert(StiModAlpha).values(
                StiModAlpha(short_code="WAY_LONGER_THAN_FOUR", price=Decimal("1234567.8901"))
            )
        )


async def test_cti_subtype_creates_declared_triggers_in_postgres(pg_db: TestDB) -> None:
    with pytest.raises(pg.PostgresError, match="blocked by subtype trigger"):  # noqa: PT012

        class TriggeredBase(pg.Table, schema=pg_db.schema):
            triggered_base_id: Col[int] = pg.pk(default=pg.identity())
            title: Col[str]

        @pg.trigger_function(schema=pg_db.schema)
        def block_subtype_insert(tg: pg.TriggerContext[TriggeredBase]) -> pg.plpgsql.Body:
            _ = tg
            return pg.plpgsql.block(pg.plpgsql.raise_exception("blocked by subtype trigger"))

        class TriggeredSub(TriggeredBase, joined=True):
            detail: Col[str]

            @classmethod
            def __triggers__(cls) -> tuple[pg.Trigger, ...]:
                return (
                    pg.Trigger(
                        fn=block_subtype_insert,
                        timing=pg.enums.TriggerTiming.BEFORE,
                        events=(pg.enums.TriggerEvent.INSERT,),
                        for_each=pg.enums.TriggerLevel.ROW,
                    ),
                )

        await pg_db.create_all(TriggeredBase, TriggeredSub)
        await pg_db.execute(
            pg.insert(TriggeredSub).values(
                TriggeredSub(title="t", detail="allowed_without_trigger")
            )
        )


async def test_cti_subtype_enforces_auto_type_table_fk_in_postgres(pg_db: TestDB) -> None:
    with pytest.raises(pg.PostgresError):  # noqa: PT012

        class CtiLookupType(pg.TypeTable, schema=pg_db.schema):
            FIRST = 1

        class CtiFkBase(pg.Table, schema=pg_db.schema):
            cti_fk_base_id: Col[int] = pg.pk(default=pg.identity())
            title: Col[str]

        class CtiFkSub(CtiFkBase, joined=True):
            cti_lookup_type_id: Col[CtiLookupType]

        await pg_db.create_all(CtiLookupType, CtiFkBase, CtiFkSub)
        await pg_db.drop_all(CtiLookupType, cascade=False)
        await pg_db.execute(
            pg.insert(CtiFkSub).values(
                CtiFkSub(title="dangling", cti_lookup_type_id=CtiLookupType.FIRST)
            )
        )


async def test_cti_subtype_enforces_column_lints_and_temp_rejection(pg_db: TestDB) -> None:
    with pytest.raises(pg.SchemaLintError):  # noqa: PT012

        class CtiLintBase(pg.Table, schema=pg_db.schema):
            cti_lint_base_id: Col[int] = pg.pk(default=pg.identity())

        class CtiLintSub(CtiLintBase, joined=True, temp=True):
            order: Col[str]
            maybe_uniq: Col[str | None] = pg.col(unique=True, default=None)
            wrong_fk_name: Col[int | None] = pg.fk(
                CtiLintBase, on_delete=pg.enums.OnDelete.SET_NULL, default=None
            )

        await pg_db.create_all(CtiLintBase, CtiLintSub)


async def test_abstract_mixin_enforces_auto_type_table_fk_and_column_lints(pg_db: TestDB) -> None:
    with pytest.raises(pg.PostgresError):  # noqa: PT012

        class MixinLookupType(pg.TypeTable, schema=pg_db.schema):
            PRIMARY = 1

        class SharedLookupMixin(pg.Table, abstract=True, schema=pg_db.schema):
            mixin_lookup_type_id: Col[MixinLookupType]

        class MixinConsumer(SharedLookupMixin):
            mixin_consumer_id: Col[int] = pg.pk(default=pg.identity())

        await pg_db.create_all(MixinLookupType, MixinConsumer)
        await pg_db.drop_all(MixinLookupType, cascade=False)
        await pg_db.execute(
            pg.insert(MixinConsumer).values(
                MixinConsumer(mixin_lookup_type_id=MixinLookupType.PRIMARY)
            )
        )

    with pytest.raises(pg.SchemaLintError):  # noqa: PT012

        class BadKeywordMixin(pg.Table, abstract=True, schema=pg_db.schema):
            order: Col[str]
            species_type_id: Col[Species]
            maybe_uniq: Col[str | None] = pg.col(unique=True, default=None)

        class BadKeywordConsumer(BadKeywordMixin):
            bad_keyword_consumer_id: Col[int] = pg.pk(default=pg.identity())

        await pg_db.create_all(BadKeywordConsumer)


async def test_sti_and_cti_variants_reject_mismatched_discriminator_values(
    pg_db: TestDB,
) -> None:
    # Dormitory STI and CTI variants accept mismatched discriminator kwargs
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

    # Live PG proof: inserting LooseFirst with SECOND discriminator persists a LooseSecond row
    with pytest.raises((ValueError, pg.SchemaLintError, pg.CheckViolationError)):  # noqa: PT012

        class LooseKindType(pg.TypeTable, schema=pg_db.schema):
            FIRST = 1
            SECOND = 2

        class LooseRoot(pg.Table, schema=pg_db.schema):
            loose_root_id: Col[int] = pg.pk(default=pg.identity())
            loose_kind_type_id: Col[LooseKindType] = pg.discriminator(LooseKindType)
            note: Col[str]

        class LooseFirst(LooseRoot, variant=LooseKindType.FIRST):
            opt_a: Col[str | None] = pg.col(default=None)

        class LooseSecond(LooseRoot, variant=LooseKindType.SECOND):
            opt_b: Col[str | None] = pg.col(default=None)

        await pg_db.create_all(LooseKindType, LooseRoot)
        spoofed = LooseFirst(
            note="spoofed",
            loose_kind_type_id=LooseKindType.SECOND,  # ty: ignore[unknown-argument]
        )
        await pg_db.execute(pg.insert(LooseFirst).values(spoofed))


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


async def test_registry_freeze_blocks_cti_grandchild_and_table_rejects_duplicate_discriminator(
    pg_db: TestDB,
) -> None:
    with pytest.raises(pg.SchemaLintError):  # noqa: PT012

        class FreezeRoot(pg.Table, schema=pg_db.schema):
            freeze_root_id: Col[int] = pg.pk(default=pg.identity())

        class FreezeMid(FreezeRoot, joined=True):
            mid_col: Col[str]

        pg.Registry(FreezeRoot).freeze()

        class FreezeLeaf(FreezeMid, joined=True):
            leaf_col: Col[str]

        await pg_db.create_all(FreezeRoot, FreezeMid, FreezeLeaf)

    with pytest.raises(pg.SchemaLintError):  # noqa: PT012

        class DiscOneType(pg.TypeTable, schema=pg_db.schema):
            A = 1

        class DiscTwoType(pg.TypeTable, schema=pg_db.schema):
            B = 1

        class DualDiscriminatorTable(pg.Table, schema=pg_db.schema):
            dual_discriminator_table_id: Col[int] = pg.pk(default=pg.identity())
            disc_one_type_id: Col[DiscOneType] = pg.discriminator(DiscOneType)
            disc_two_type_id: Col[DiscTwoType] = pg.discriminator(DiscTwoType)

        await pg_db.create_all(DiscOneType, DiscTwoType, DualDiscriminatorTable)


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
