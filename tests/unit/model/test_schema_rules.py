import dataclasses
from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal
from enum import Enum, IntEnum
from typing import Annotated, Any, ClassVar, cast
from uuid import UUID

import pytest
from pydantic import TypeAdapter

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm import typing as pgt
from tests.test_support.dorm import (
    BankTransfer,
    Bath,
    Booking,
    BookingChannelType,
    CardPayment,
    CleaningTask,
    DoorEvent,
    DoorEventDefault,
    Dormitory,
    FrontDeskNote,
    Guest,
    Payment,
    PaymentMethodType,
    Region,
    Room,
    RoomAssignment,
    RoomCategoryType,
    RoomFixture,
    SecurityDeskLog,
    SecurityShift,
    SpeciesType,
    StageGuestFeed,
    Task,
    TaskKindType,
    VoucherPayment,
)


class EmptyEnum(Enum):
    pass


class StrEnum(Enum):
    A = "a"


class FloatEnum(Enum):
    A = 1.5


@pytest.mark.parametrize(
    ("bad_type", "exc_cls", "match"),
    [
        pytest.param(EmptyEnum, pg.SchemaLintError, "at least one member", id="empty-enum"),
        pytest.param(StrEnum, pg.SchemaLintError, "uses string values", id="str-enum"),
        pytest.param(FloatEnum, TypeError, "Unsupported Enum", id="float-enum"),
        pytest.param(int | str, TypeError, "Unsupported union", id="multi-union"),
        pytest.param(pg.Range[str], TypeError, "Unsupported PostgreSQL Range", id="range-str"),
        pytest.param(object, TypeError, "Unsupported Python type", id="object"),
    ],
)
def test_invalid_column_annotations_rejected(
    bad_type: Any, exc_cls: type[Exception], match: str
) -> None:
    with pytest.raises(exc_cls, match=match):
        type(
            "BadColTable",
            (pg.Table,),
            {
                "__annotations__": {"bad_col_table_id": pg.Col[int], "bad": pg.Col[bad_type]},
                "bad_col_table_id": pg.pk(),
                "bad": pg.col(),
            },
            schema="public",
        )


def _assert_type_table_lint_error(
    match: str,
    *,
    cls_name: str = "BadTtType",
    members: dict[str, Any] | None = None,
    annotations: dict[str, Any] | None = None,
    **kw: Any,
) -> None:
    import types

    ns_vals: dict[str, Any] = dict(members) if members is not None else {"A": 1, "B": 2}
    if annotations is not None:
        ns_vals["__annotations__"] = annotations
    kw.setdefault("schema", "public")
    with pytest.raises(pg.SchemaLintError, match=match):
        types.new_class(cls_name, (pg.TypeTable,), kw, lambda ns: ns.update(ns_vals))


def test_type_table_lint_errors() -> None:
    _assert_type_table_lint_error("at least one member", members={})
    _assert_type_table_lint_error("duplicate seeded code", code_fn=lambda _m: "same")
    _assert_type_table_lint_error("empty/invalid code", code_fn=lambda _m: "")
    _assert_type_table_lint_error(
        "explicit `name=` table overrides are forbidden", name="custom_tt"
    )
    _assert_type_table_lint_error("subclasses IntEnum directly", enum=TaskKindType)
    _assert_type_table_lint_error("reserved for pgdorm", schema="_pgdorm")
    _assert_type_table_lint_error(
        "cannot declare additional columns", annotations={"extra": pg.Col[float]}
    )
    _assert_type_table_lint_error("collides with reserved attribute", members={"code": 1})
    with pytest.raises(pg.SchemaLintError, match="only valid on"):
        type("BadTbl", (pg.Table,), {}, enum=TaskKindType)


def _assert_disc_lint_error(
    match: str, ann: Any, target: Any, *, col_name: str | None = None
) -> None:
    cname = col_name or (target.name if hasattr(target, "name") else f"{target.__pg_table__}_id")
    with pytest.raises(pg.SchemaLintError, match=match):
        type(
            "BadDisc",
            (pg.Table,),
            {
                "__annotations__": {"bad_disc_id": pg.Col[int], cname: pg.Col[ann]},
                "bad_disc_id": pg.pk(),
                cname: pg.discriminator(target),
            },
            schema="public",
        )


_RAW_STR_COL: Any = "kind"
_GUEST_ANY: Any = Guest
_PAYMENT_ANY: Any = Payment
_PATCH_REGION_ANY: Any = pg.Patch(Region)


def test_discriminator_and_variant_lint_errors() -> None:
    with pytest.raises(pg.SchemaLintError, match="string discriminators are forbidden"):
        pg.discriminator(_RAW_STR_COL)
    with pytest.raises(pg.SchemaLintError, match=r"belong to a pg\.TypeTable"):
        pg.discriminator(Region.region_id)
    with pytest.raises(pg.SchemaLintError, match="primary key column"):
        pg.discriminator(TaskKindType.code)

    _assert_disc_lint_error("cannot be nullable", TaskKindType | None, TaskKindType)
    _assert_disc_lint_error("cannot be a string type", str, TaskKindType)
    _assert_disc_lint_error(
        "must be named 'booking_channel_type_id'",
        BookingChannelType,
        BookingChannelType,
        col_name="disc_id",
    )
    _assert_disc_lint_error(
        r"must be annotated with Col\[BookingChannelType\]",
        PaymentMethodType,
        BookingChannelType,
    )
    _assert_disc_lint_error(
        r"must be annotated with Col\[BookingChannelType\]",
        pg.Int2,
        BookingChannelType,
    )
    _assert_disc_lint_error(
        r"must be annotated with Col\[BookingChannelType\]",
        float,
        BookingChannelType,
    )
    with pytest.raises(pg.SchemaLintError, match="must be a member of"):
        type("BadVar", (Payment,), {}, variant=99)
    with pytest.raises(pg.SchemaLintError, match="discriminator"):
        type("BadSti", (Region,), {}, variant=BookingChannelType.DIRECT)


def test_type_table_fk_forced_name_enum_and_auto_fk_sugar() -> None:
    class StatusCodeType(pg.TypeTable, codes={2: "done"}, schema="public"):
        OPEN = 1
        CLOSED = 2

    class UnboundCode(IntEnum):
        X = 1

    assert StatusCodeType.OPEN.pk is StatusCodeType.OPEN
    assert StatusCodeType.OPEN.code == "open"
    assert StatusCodeType.CLOSED.code == "done"
    assert SpeciesType.__constraints__() == ()
    assert SpeciesType.__generated__() == ()
    aliased = SpeciesType.alias("st")
    assert aliased.pk.table_alias == "st"
    assert aliased.code.table_alias == "st"
    with pytest.raises(ValueError, match="non-empty"):
        SpeciesType.alias("")

    # 1. Auto-FK sugar wires FK automatically for bare Col[TypeTable], default=, and nullable.
    assert Guest.__pg_columns__["species_type_id"].fk is not None
    assert Guest.__pg_columns__["species_type_id"].fk.ref_table == "species_type"

    class TicketAuto(pg.Table, schema="public"):
        ticket_auto_id: pg.Col[int] = pg.pk(default=pg.identity())
        species_type_id: pg.Col[SpeciesType | None] = pg.col(default=None)
        primary_species_type_id: pg.Col[SpeciesType] = pg.col(default=SpeciesType.SAVANNA)
        unbound: pg.Col[UnboundCode] = pg.col(default=UnboundCode.X)

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.ForeignKey(
                    (cls.species_type_id,),
                    (SpeciesType.pk,),
                    on_delete=pg.enums.OnDelete.NO_ACTION,
                ),
            )

    assert TicketAuto.__pg_columns__["species_type_id"].fk is not None
    assert TicketAuto.__pg_columns__["primary_species_type_id"].fk is not None
    assert TicketAuto.__pg_columns__["unbound"].fk is None
    assert len(TicketAuto.__pg_resolved_fks__) == 3  # 2 auto-FKs + explicit ForeignKey

    # 2. Wrong column name rejected for both explicit pg.fk(...) and auto-FK sugar.
    with pytest.raises(pg.SchemaLintError, match="must be named 'species_type_id'"):

        class BadFkName(pg.Table, schema="public"):
            bad_fk_name_id: pg.Col[int] = pg.pk()
            species_id: pg.Col[SpeciesType] = pg.fk(
                SpeciesType, on_delete=pg.enums.OnDelete.NO_ACTION
            )

    with pytest.raises(pg.SchemaLintError, match="must be named 'species_type_id'"):

        class BadAutoName(pg.Table, schema="public"):
            bad_auto_name_id: pg.Col[int] = pg.pk()
            species: pg.Col[SpeciesType]

    # 3. Raw integer annotation rejected on TypeTable FK.
    with pytest.raises(pg.SchemaLintError, match=r"must be annotated with Col\[SpeciesType\]"):

        class BadRawInt(pg.Table, schema="public"):
            bad_raw_int_id: pg.Col[int] = pg.pk()
            species_type_id: pg.Col[pg.Int4] = pg.fk(
                SpeciesType, on_delete=pg.enums.OnDelete.NO_ACTION
            )

    # 4. Table-level pg.ForeignKey targeting a TypeTable enforces exact name and Enum type.
    with pytest.raises(pg.SchemaLintError, match="must be named 'species_type_id'"):

        class BadTableFkName(pg.Table, schema="public"):
            bad_table_fk_name_id: pg.Col[int] = pg.pk()
            species_id: pg.Col[pg.Int4] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (
                    pg.ForeignKey(
                        (cls.species_id,),
                        (SpeciesType.pk,),
                        on_delete=pg.enums.OnDelete.NO_ACTION,
                    ),
                )

    with pytest.raises(pg.SchemaLintError, match=r"must be annotated with Col\[SpeciesType\]"):

        class BadTableFkCol(pg.Table, schema="public"):
            bad_table_fk_col_id: pg.Col[int] = pg.pk()
            species_type_id: pg.Col[pg.Int4] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (
                    pg.ForeignKey(
                        (cls.species_type_id,),
                        (SpeciesType.pk,),
                        on_delete=pg.enums.OnDelete.NO_ACTION,
                    ),
                )

    # 5. Runtime DML on TypeTable is forbidden.
    tt_any: Any = SpeciesType
    with pytest.raises(pg.UnsafeDmlError, match="read-only TypeTable"):
        pg.insert(tt_any)
    with pytest.raises(pg.UnsafeDmlError, match="read-only TypeTable"):
        pg.update(tt_any)
    with pytest.raises(pg.UnsafeDmlError, match="read-only TypeTable"):
        pg.delete(tt_any)


def test_cti_and_constraint_lint_errors() -> None:
    with pytest.raises(pg.SchemaLintError, match="must subclass a concrete Table"):
        type("BadCtiRoot", (pg.Table,), {}, joined=True)
    with pytest.raises(pg.SchemaLintError, match="cannot inherit from STI variant"):
        type("BadCtiFromSti", (CardPayment,), {}, joined=True)
    with pytest.raises(pg.SchemaLintError, match="single-column primary key"):
        type("BadCtiComp", (DoorEvent,), {}, joined=True)
    with pytest.raises(pg.SchemaLintError, match="cannot declare another PK"):
        type(
            "BadCtiPk",
            (Region,),
            {"__annotations__": {"extra_id": pg.Col[int]}, "extra_id": pg.pk()},
            joined=True,
        )
    with pytest.raises(ValueError, match="referenced columns"):

        class BadFkEmpty(pg.Table, schema="public"):
            bad_fk_empty_id: pg.Col[int] = pg.pk()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (
                    pg.ForeignKey(
                        local_refs=(cls.bad_fk_empty_id,),
                        ref_cols=(),
                        on_delete=pg.enums.OnDelete.NO_ACTION,
                    ),
                )

    with pytest.raises(ValueError, match="matching non-empty"):

        class BadFkLen(pg.Table, schema="public"):
            bad_fk_len_id: pg.Col[int] = pg.pk()
            a: pg.Col[int] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (
                    pg.ForeignKey(
                        local_refs=(cls.bad_fk_len_id, cls.a),
                        ref_cols=(Region.region_id,),
                        on_delete=pg.enums.OnDelete.NO_ACTION,
                    ),
                )


def test_sti_multi_empty_variant_cti_defaults_and_table_pk_refs() -> None:
    assert (
        CardPayment(booking_id=1, amount=Decimal("10.00"), card_last4="4242").payment_method_type_id
        is PaymentMethodType.CARD
    )
    assert (
        BankTransfer(booking_id=1, amount=Decimal("10.00"), iban="DE00").payment_method_type_id
        is PaymentMethodType.TRANSFER
    )
    multi_sti_snap = pgm.snapshot_from_tables(
        PaymentMethodType, Payment, CardPayment, schema="desk"
    )
    assert multi_sti_snap.tables["desk.payment"].checks

    class EmptySti(pg.Table, schema="public"):
        empty_sti_id: pg.Col[int] = pg.pk(default=pg.identity())
        booking_channel_type_id: pg.Col[BookingChannelType] = pg.discriminator(BookingChannelType)
        note: pg.Col[Annotated[str, "arbitrary_meta"]] = pg.col(default="x")

    class EmptyVar(EmptySti, variant=BookingChannelType.DIRECT):
        pass

    class SharedVarB(EmptySti, variant=BookingChannelType.HERD_OTA):
        note: pg.Col[str] = pg.col()
        extra: pg.Col[str | None] = pg.col(default=None)

    assert EmptyVar().booking_channel_type_id is BookingChannelType.DIRECT
    assert SharedVarB(note="b").booking_channel_type_id is BookingChannelType.HERD_OTA
    assert pgm.snapshot_from_tables(EmptySti, schema="public").tables["empty_sti"].checks

    class TypedRefPk(pg.Table, temp=True):
        k_id: pg.Col[int] = pg.col()
        a_id: pg.Col[int] = pg.col()

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.PrimaryKey(cls.k_id),
                pg.Unique(cls.a_id),
            )

    assert TypedRefPk.k_id.primary_key
    assert DoorEvent.door_event_id.primary_key
    assert DoorEvent.scanned_at.primary_key

    plain_five: Any = 5

    class GoodCti(TypedRefPk, joined=True):
        _helper_tag: ClassVar[str] = "ok"
        score: pg.Col[int] = plain_five
        created_at: pg.Col[datetime] = pg.col(default=pg.now())

    assert GoodCti.score.default == 5


def test_abstract_mixin_diamond_and_private_fields() -> None:
    class MixA(pg.Table, abstract=True):
        _private: ClassVar[int] = 1
        shared: pg.Col[str] = pg.col()

    class MixB(MixA, abstract=True):
        shared: pg.Col[str] = pg.col(default="override")

    class MixB2(MixA, abstract=True):
        other_mix: pg.Col[str | None] = pg.col(default=None)

    class MixDiamond(MixB, MixB2, abstract=True):
        pass

    class MixConcrete(MixDiamond, schema="public"):
        mix_concrete_id: pg.Col[int] = pg.pk()

    assert {"mix_concrete_id", "shared", "other_mix"} <= set(MixConcrete.__pg_columns__)


@pytest.mark.parametrize(
    ("action", "exc_cls", "match"),
    [
        pytest.param(
            lambda: _GUEST_ANY(email="a@herd.org", first_name="A", last_name="B", full_name="A B"),
            ValueError,
            "generated column",
            id="assign-generated",
        ),
        pytest.param(
            lambda: _PAYMENT_ANY(payment_method_type_id=PaymentMethodType.CARD),
            TypeError,
            "missing required argument",
            id="missing-required",
        ),
        pytest.param(
            lambda: Payment.alias(""),
            ValueError,
            "non-empty string",
            id="empty-alias",
        ),
        pytest.param(
            lambda: pg.Create(SecurityDeskLog, logged_by="x", shift_code="S1"),
            TypeError,
            "abstract mixin",
            id="create-abstract",
        ),
        pytest.param(
            lambda: pg.Patch(SecurityDeskLog),
            TypeError,
            "abstract mixin",
            id="patch-abstract",
        ),
        pytest.param(
            lambda: pg.Create(Region, code="EU", name="Europe").nonexistent_field,
            AttributeError,
            "nonexistent_field",
            id="create-bad-getattr",
        ),
        pytest.param(
            lambda: pg.Create(Region, code="EU", name="Europe", bogus=1),
            AttributeError,
            "bogus",
            id="create-unknown-kwarg",
        ),
        pytest.param(
            lambda: pg.Create(Region, code="EU", name=None),
            TypeError,
            "NOT NULL",
            id="create-null-for-not-null",
        ),
        pytest.param(
            lambda: pg.Create(Region, code="EU").to_model(),
            TypeError,
            "missing required",
            id="create-missing-required",
        ),
        pytest.param(
            lambda: pg.Patch(Region).nonexistent_field,
            AttributeError,
            "nonexistent_field",
            id="patch-bad-getattr",
        ),
        pytest.param(
            lambda: pg.Patch(Region, bogus=1),
            AttributeError,
            "bogus",
            id="patch-unknown-kwarg",
        ),
        pytest.param(
            lambda: pg.Patch(Region).set(Payment.booking_id, 1),
            TypeError,
            "does not belong to",
            id="patch-wrong-table-col",
        ),
        pytest.param(
            lambda: _PATCH_REGION_ANY.set(Region.name, None),
            TypeError,
            "NOT NULL",
            id="patch-null-for-not-null",
        ),
        pytest.param(
            lambda: TypeAdapter(pg.Create),
            TypeError,
            r"Create\[T\]",
            id="pydantic-unparam-create",
        ),
        pytest.param(
            lambda: TypeAdapter(pg.Patch),
            TypeError,
            r"Patch\[T\]",
            id="pydantic-unparam-patch",
        ),
    ],
)
def test_model_dto_and_pydantic_guardrails(
    action: Callable[[], Any], exc_cls: type[Exception], match: str
) -> None:
    with pytest.raises(exc_cls, match=match):
        action()


def test_pydantic_sti_client_uuid_and_generated_models() -> None:
    class UuidColEnum(Enum):
        U1 = UUID("00000000-0000-0000-0000-000000000001")

    class UuidPkModel(pg.Table, schema="public"):
        uuid_pk_model_id: pg.Col[UUID] = pg.pk(default=pg.uuidv7(client_generated=True))
        title: pg.Col[str] = pg.col()
        tag: pg.Col[UuidColEnum] = pg.col(default=UuidColEnum.U1)

    assert "uuid_pk_model_id" not in pg.Create(UuidPkModel, title="ok").to_dict()
    assert UuidPkModel.__pg_columns__["tag"].pg_type == "uuid"
    assert pg.Patch(Region, name=pg.UNSET).dirty_mask == 0
    assert pg.Patch(Payment, amount=Decimal("10.00")).to_values() == {"amount": Decimal("10.00")}
    assert (
        "card_last4"
        in pg.Create(CardPayment, booking_id=1, amount=Decimal("5.00"), card_last4="4242").to_dict()
    )

    inst_sti = TypeAdapter(Payment).validate_python(
        {
            "payment_id": 1,
            "payment_method_type_id": PaymentMethodType.CARD,
            "booking_id": 1,
            "amount": Decimal("10.00"),
            "paid_at": datetime(2026, 1, 1),
            "card_last4": "4242",
            "iban": None,
        }
    )
    assert isinstance(inst_sti, CardPayment)
    assert isinstance(
        VoucherPayment(booking_id=1, amount=Decimal("5.00"), voucher_code="V1"), VoucherPayment
    )
    assert "SELECT" in pg.compile(pg.select(SpeciesType).order_by(SpeciesType.pk.asc())).sql

    g_inst = TypeAdapter(Guest).validate_python(
        {
            "guest_id": 1,
            "public_id": UUID("00000000-0000-0000-0000-000000000001"),
            "email": "a@herd.org",
            "first_name": "Ada",
            "last_name": "Herd",
            "created_at": datetime(2026, 1, 1),
        }
    )
    assert g_inst.first_name == "Ada"
    assert g_inst.full_name is None


def test_table_init_rejects_unknown_keyword_arguments() -> None:
    kwargs: dict[str, Any] = {"code": "EU", "name": "ok", "nmae_typo": True}
    with pytest.raises(TypeError, match="nmae_typo"):
        Region(**kwargs)


def test_sti_variants_with_conflicting_column_types_are_rejected() -> None:
    class UnitFee(pg.Table, schema="public"):
        unit_fee_id: pg.Col[int] = pg.pk(default=pg.identity())
        task_kind_type_id: pg.Col[TaskKindType] = pg.discriminator(TaskKindType)

    class FlatFee(UnitFee, variant=TaskKindType.CLEANING):
        amount: pg.Col[int] = pg.col()

    assert FlatFee.__pg_columns__["amount"].pg_type == "int8"
    with pytest.raises(pg.SchemaLintError, match="amount"):

        class PercentFee(UnitFee, variant=TaskKindType.MAINTENANCE):
            amount: pg.Col[str] = pg.col()

    # Same type redeclaration on another STI variant is allowed & updates DTO cache (O12)
    before_create = pg.Create(UnitFee, task_kind_type_id=TaskKindType.CLEANING, amount=10).to_dict()
    assert before_create["amount"] == 10

    class BonusFee(UnitFee, variant=TaskKindType.MAINTENANCE):
        amount: pg.Col[int] = pg.col()
        bonus_code: pg.Col[str | None] = pg.col()

    assert BonusFee is not None
    after_create = pg.Create(
        UnitFee, task_kind_type_id=TaskKindType.MAINTENANCE, amount=10, bonus_code="VIP"
    ).to_dict()
    assert after_create["bonus_code"] == "VIP"
    assert pg.Patch(UnitFee, bonus_code="X").to_values() == {"bonus_code": "X"}


def test_unsupported_constraint_object_is_named_in_the_error() -> None:
    with pytest.raises(TypeError, match="not-a-constraint"):

        class UnitBrokenConstraint(pg.Table, schema="public"):
            unit_broken_constraint_id: pg.Col[int] = pg.pk(default=pg.identity())
            label: pg.Col[str] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return cast(tuple[pg.Unique, ...], ("not-a-constraint",))

    with pytest.raises(pg.SchemaLintError, match="must be declared as a `@classmethod`"):
        type(
            "ClassAttrConstraint",
            (pg.Table,),
            {
                "__annotations__": {
                    "class_attr_constraint_id": pg.Col[int],
                    "label": pg.Col[str],
                },
                "class_attr_constraint_id": pg.pk(default=pg.identity()),
                "label": pg.col(),
                "__constraints__": (),
            },
            schema="public",
        )


def test_table_rejects_indexes_hook_and_bare_constraint_class_attributes() -> None:
    with pytest.raises(
        pg.SchemaLintError, match=r"`__indexes__` is not supported.*__constraints__"
    ):

        class TableWithIndexesHook(pg.Table, schema="public"):
            table_with_indexes_hook_id: pg.Col[int] = pg.pk(default=pg.identity())
            code: pg.Col[str] = pg.col()

            @classmethod
            def __indexes__(cls) -> tuple[pg.Index, ...]:
                return (pg.Index(cls.code),)

    bad_constraints: tuple[pg.TableConstraint, ...] = (
        pg.Unique(DoorEvent.door_event_id),
        pg.Index(DoorEvent.door_event_id),
        pg.Check(DoorEvent.door_event_id > 0),
        pg.ForeignKey(
            (DoorEvent.door_event_id,),
            (DoorEvent.door_event_id,),
            on_delete=pg.enums.OnDelete.CASCADE,
        ),
        pg.PrimaryKey(DoorEvent.door_event_id),
        pg.TemporalPrimaryKey(DoorEvent.door_event_id, DoorEvent.door_event_id),
        pg.TemporalUnique(DoorEvent.door_event_id, DoorEvent.door_event_id),
        pg.PartitionBy(strategy=pg.enums.PartitionStrategy.RANGE, columns=("created_at",)),
    )
    for bad in bad_constraints:
        with pytest.raises(pg.SchemaLintError, match=r"cannot be assigned.*__constraints__"):
            type(
                f"Bare{type(bad).__name__}Table",
                (pg.Table,),
                {
                    "__annotations__": {f"bare_{type(bad).__name__.lower()}_table_id": pg.Col[int]},
                    f"bare_{type(bad).__name__.lower()}_table_id": pg.pk(default=pg.identity()),
                    "stray_constraint": bad,
                },
                schema="public",
            )

    with pytest.raises(pg.SchemaLintError, match=r"Unique cannot be assigned.*__constraints__"):

        class TableWithConstraintTupleAttr(pg.Table, schema="public"):
            table_with_constraint_tuple_attr_id: pg.Col[int] = pg.pk(default=pg.identity())
            code: pg.Col[str] = pg.col()
            constraints = (pg.Unique(DoorEvent.door_event_id),)


def test_constraint_referencing_foreign_or_string_column_fails() -> None:
    with pytest.raises(pg.SchemaLintError, match="does not belong"):

        class UnitBadConstraintCol(pg.Table, schema="public"):
            unit_bad_constraint_col_id: pg.Col[int] = pg.pk(default=pg.identity())
            email: pg.Col[str] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Unique(DoorEvent.door_event_id),)

    bad_ref: Any = "email"
    with pytest.raises(TypeError, match="expects Col descriptors"):

        class UnitStrConstraintCol(pg.Table, schema="public"):
            unit_str_constraint_col_id: pg.Col[int] = pg.pk(default=pg.identity())
            email: pg.Col[str] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Unique(bad_ref),)

    with pytest.raises(TypeError, match="referenced columns must be Col"):

        class UnitStrFkRef(pg.Table, schema="public"):
            unit_str_fk_ref_id: pg.Col[int] = pg.pk(default=pg.identity())
            email: pg.Col[str] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (
                    pg.ForeignKey((cls.email,), (bad_ref,), on_delete=pg.enums.OnDelete.NO_ACTION),
                )

    with pytest.raises(pg.SchemaLintError, match="duplicate PartitionBy"):

        class UnitDupPart(pg.Table, schema="public"):
            unit_dup_part_id: pg.Col[int] = pg.pk()
            ts: pg.Col[int] = pg.pk()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.PartitionBy.range(cls.ts), pg.PartitionBy.range(cls.ts))

    with pytest.raises(pg.SchemaLintError, match="unknown column"):

        class UnitBadPartCol(pg.Table, schema="public"):
            unit_bad_part_col_id: pg.Col[int] = pg.pk()
            ts: pg.Col[int] = pg.pk()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.PartitionBy.range(DoorEvent.door_event_id),)

    with pytest.raises(TypeError, match=r"pg\.Generated"):

        class UnitBadGenItem(pg.Table, schema="public"):
            unit_bad_gen_item_id: pg.Col[int] = pg.pk()
            x: pg.Col[int] = pg.generated()

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return cast(tuple[pg.Generated, ...], ("bad",))

    with pytest.raises(pg.SchemaLintError, match="not declared with"):

        class UnitGenNonGenCol(pg.Table, schema="public"):
            unit_gen_non_gen_col_id: pg.Col[int] = pg.pk()
            x: pg.Col[int] = pg.col()

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (pg.Generated(cls.x, cls.x + 1),)

    with pytest.raises(pg.SchemaLintError, match="duplicate expression"):

        class UnitDupGen(pg.Table, schema="public"):
            unit_dup_gen_id: pg.Col[int] = pg.pk()
            a: pg.Col[int] = pg.col()
            x: pg.Col[int] = pg.generated()

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (pg.Generated(cls.x, cls.a + 1), pg.Generated(cls.x, cls.a + 2))

    with pytest.raises(pg.SchemaLintError, match="has no entry"):

        class UnitMissingGen(pg.Table, schema="public"):
            unit_missing_gen_id: pg.Col[int] = pg.pk()
            x: pg.Col[int] = pg.generated()


def test_dump_json_custom_type_and_literal_type_inference() -> None:
    from dataclasses import dataclass
    from datetime import date, time, timedelta
    from decimal import Decimal
    from ipaddress import IPv4Address, IPv4Interface, IPv6Address, IPv6Interface
    from uuid import UUID

    from pydantic import BaseModel

    class _Item(BaseModel):
        name: str

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _DcItem:
        x: int

    payload: dict[str, pg.PgValue] = {
        "d": date(2026, 1, 2),
        "t": time(3, 4, 5),
        "u": UUID("00000000-0000-0000-0000-000000000001"),
        "dec": Decimal("12.34"),
        "ip": IPv4Address("127.0.0.1"),
        "enum": PaymentMethodType.CARD,
        "model": _Item(name="hi"),
        "dc": _DcItem(x=9),
    }
    compiled_json = pg.compile(
        pg.select_expr(
            pg.lit(payload, pg_type="jsonb"),
            pg.lit(_Item(name="top"), pg_type="jsonb"),
            pg.lit(_DcItem(x=3), pg_type="json"),
        )
    )
    assert compiled_json.param_types == ("JSONB", "JSONB", "JSON")

    with pytest.raises(TypeError, match="not JSON serializable"):
        pg.compile(pg.select_expr(pg.lit(cast(pg.PgValue, {"bad": object()}), pg_type="jsonb")))

    with pytest.raises(ValueError, match="Out of range float"):
        pg.compile(pg.select_expr(pg.lit({"bad": float("nan")}, pg_type="jsonb")))

    with pytest.raises(pg.SchemaLintError, match="non-empty"):

        class UnitBadCustom(pg.Table, schema="public"):
            unit_bad_custom_id: pg.Col[int] = pg.pk(default=pg.identity())
            c: pg.Col[Annotated[str, pg.CustomType(pg_type="  ")]] = pg.col()

    # O7: pg.lit infers date, time, timedelta, IPv4/IPv6, dict/list -> jsonb
    compiled_lits = pg.compile(
        pg.select_expr(
            pg.lit(date(2026, 1, 1)),
            pg.lit(time(12, 0)),
            pg.lit(timedelta(seconds=5)),
            pg.lit(IPv4Address("127.0.0.1")),
            pg.lit(IPv6Address("::1")),
            pg.lit(IPv4Interface("10.0.0.1/24")),
            pg.lit(IPv6Interface("::1/128")),
            pg.lit({"k": 1}),
            pg.lit([1, 2]),
        )
    )
    assert compiled_lits.param_types == (
        "DATE",
        "TIME",
        "INTERVAL",
        "INET",
        "INET",
        "INET",
        "INET",
        "JSONB",
        "JSONB",
    )

    cte = pg.cte("c", pg.select(Region).columns(Region.region_id))
    assert (
        "JOIN"
        in pg.compile(
            pg.select(Region)
            .join_cte(cte, Region.region_id, cte.col("region_id"))
            .columns(Region.name)
        ).sql
    )


def test_registry_freeze_locks_sti_and_cti_against_late_registration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for tbl in (Payment, RoomFixture, Bath, DoorEventDefault):
        monkeypatch.setattr(tbl, "__pg_frozen__", tbl.__pg_frozen__)

    reg = pg.Registry(PaymentMethodType, CardPayment, Payment).register(
        RoomFixture, Bath, DoorEventDefault
    )
    frozen = reg.freeze()
    assert isinstance(frozen, pgt.FrozenRegistry)
    assert frozen.get("payment", schema="desk") is Payment
    assert frozen.get("bath", schema="ops") is Bath
    assert len(frozen.ir_specs) == 4  # DoorEventDefault is read_only so omitted from DDL IR
    assert "<svg" in frozen.to_svg_erd()

    with pytest.raises(KeyError, match="missing_tbl"):
        frozen.get("missing_tbl")

    # Late STI variant & CTI subtype registration MUST fail loudly after freeze()
    with pytest.raises(pg.SchemaLintError, match="frozen table"):

        class RegVarB(Payment, variant=PaymentMethodType.CARD):
            val_b: pg.Col[int] = pg.col()

    with pytest.raises(pg.SchemaLintError, match="frozen table"):

        class RegCtiSub2(RoomFixture, joined=True):
            other: pg.Col[str] = pg.col()

    # Registering after freeze, abstract mixin, or duplicate physical table name rejected
    with pytest.raises(pg.SchemaLintError, match="already-frozen"):
        reg.register(Region)
    with pytest.raises(pg.SchemaLintError, match="concrete"):
        pg.Registry().register(SecurityDeskLog)

    monkeypatch.setattr(Dormitory, "__pg_table__", Region.__pg_table__)
    with pytest.raises(pg.SchemaLintError, match="Duplicate physical table"):
        pg.Registry(Region, Dormitory).freeze()


def test_strict_naming_and_anti_duplication_guardrails(monkeypatch: pytest.MonkeyPatch) -> None:
    # G1a: Explicit name= override forbidden
    with pytest.raises(pg.SchemaLintError, match="name="):

        class Overridden(pg.Table, name="custom_name", schema="public"):
            custom_name_id: pg.Col[int] = pg.pk()

    # G1b: Non-TypeTable ending in Type forbidden (plain & CTI)
    with pytest.raises(pg.SchemaLintError, match="TypeTable"):

        class WidgetType(pg.Table, schema="public"):
            widget_type_id: pg.Col[int] = pg.pk()

    with pytest.raises(pg.SchemaLintError, match="TypeTable"):

        class ChildType(Region, joined=True):
            extra: pg.Col[str] = pg.col()

    # G1c: TypeTable NOT ending in Type forbidden
    with pytest.raises(pg.SchemaLintError, match="must end with `Type`"):

        class MissingSuffix(pg.TypeTable, schema="public"):
            X = 1

    # G6a: Reserved `_pgdorm` schema forbidden for user tables
    with pytest.raises(pg.SchemaLintError, match="reserved"):

        class UserLedger(pg.Table, schema="_pgdorm"):
            user_ledger_id: pg.Col[int] = pg.pk()

    # G5: CTI subtype colliding with parent's table name
    with pytest.raises(pg.SchemaLintError, match="cannot share physical table"):
        type(
            "Region",
            (Region,),
            {"__annotations__": {"extra": pg.Col[str]}, "extra": pg.col()},
            joined=True,
        )

    # Duplicate index and constraint definitions on a single table
    with pytest.raises(pg.SchemaLintError, match="Duplicate index name"):

        class DupIdxTbl(pg.Table, schema="public"):
            dup_idx_tbl_id: pg.Col[int] = pg.pk()
            a: pg.Col[str] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Index(cls.a), pg.Index(cls.a))

    with pytest.raises(pg.SchemaLintError, match="Duplicate constraint name"):

        class DupConTbl(pg.Table, schema="public"):
            dup_con_tbl_id: pg.Col[int] = pg.pk()
            a: pg.Col[str] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Unique(cls.a), pg.Unique(cls.a))

    # Different tables receive distinct auto-hashed index names
    assert Room.__pg_resolved_indexes__[0].name != FrontDeskNote.__pg_resolved_indexes__[0].name
    assert pg.to_svg_erd(Room, FrontDeskNote).startswith("<svg")

    # Cross-table schema-wide collision guard still fires if two tables share a resolved index name
    monkeypatch.setattr(FrontDeskNote, "__pg_resolved_indexes__", Room.__pg_resolved_indexes__)
    with pytest.raises(pg.SchemaLintError, match="Duplicate index name"):
        pg.to_svg_erd(Room, FrontDeskNote)
    monkeypatch.undo()

    # Auto-FK index is distinct and deterministic
    for tbl in (Region, Dormitory):
        monkeypatch.setattr(tbl, "__pg_frozen__", tbl.__pg_frozen__)
    pg.Registry(Region, Dormitory).freeze()

    # G6b: Duplicate TypeTable in the same schema (same physical table name)
    monkeypatch.setattr(RoomCategoryType, "__pg_table__", SpeciesType.__pg_table__)
    with pytest.raises(pg.SchemaLintError, match="Duplicate physical table"):
        pgm.snapshot_from_tables(SpeciesType, RoomCategoryType, schema="core")


def test_to_svg_erd_focus_draws_excerpt_with_faded_neighbours() -> None:
    svg = pg.to_svg_erd(Region, Dormitory, SecurityShift, focus=(Dormitory,))
    assert "ERD excerpt: dormitory" in svg
    assert 'class="ghost"' in svg
    assert ">parent_region_id<" not in svg
    assert "security_shift" not in svg


def test_order_tables_for_ddl_topo_sorts_deduplicates_sti_and_rejects_cycles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pgdorm.model import ResolvedForeignKey, order_tables_for_ddl

    # Arbitrary input order + STI variant deduplication:
    ordered, deferred = order_tables_for_ddl(
        (CleaningTask, Task, Room, Dormitory, TaskKindType, Region),
        default_schema="core",
    )
    assert set(ordered) == {TaskKindType, Region, Dormitory, Room, Task, CleaningTask}
    assert ordered.index(Region) < ordered.index(Dormitory) < ordered.index(Room)
    assert ordered.index(Room) < ordered.index(Task) < ordered.index(CleaningTask)
    assert ordered.index(TaskKindType) < ordered.index(Task)
    assert deferred == ()
    sti_ordered, _ = order_tables_for_ddl(
        (CardPayment, Payment, PaymentMethodType),
        default_schema="desk",
    )
    assert sti_ordered == (PaymentMethodType, Payment)
    with pytest.raises(TypeError, match="abstract mixin"):
        order_tables_for_ddl((SecurityDeskLog,))

    # External FK / CTI parent not in the passed set is ignored cleanly:
    assert order_tables_for_ddl((Dormitory,)) == ((Dormitory,), ())
    assert order_tables_for_ddl((CleaningTask,)) == ((CleaningTask,), ())

    # Synthetic mutual FK cycle is broken deterministically via deferred_fks:
    cycle_fk = ResolvedForeignKey(
        name="fk_region_dormitory_id__dormitory",
        columns=("region_id",),
        ref_schema="core",
        ref_table="dormitory",
        ref_columns=("dormitory_id",),
    )
    monkeypatch.setattr(Region, "__pg_resolved_fks__", (cycle_fk,))
    cyc_ordered, cyc_deferred = order_tables_for_ddl((Region, Dormitory))
    assert cyc_ordered == (Region, Dormitory)
    assert cyc_deferred == ((Region, cycle_fk),)


def test_sti_variant_propagates_fks_indexes_checks_and_validates_conflicts() -> None:
    class StiFkRoot(pg.Table, schema="public"):
        sti_fk_root_id: pg.Col[int] = pg.pk()
        booking_channel_type_id: pg.Col[BookingChannelType] = pg.discriminator(BookingChannelType)

    class StiFkVarA(StiFkRoot, variant=BookingChannelType.DIRECT):
        species_type_id: pg.Col[SpeciesType]
        shared_code: pg.Col[str]
        tag_code: pg.Col[str] = pg.col(index=True)

    # Variant B declares the same TypeTable FK (deduplicated), adds an FK to `shared_code`,
    # redeclares `tag_code` with `index=True` (deduplicated), and adds variant-scoped Check/Unique:
    class StiFkVarB(StiFkRoot, variant=BookingChannelType.HERD_OTA):
        species_type_id: pg.Col[SpeciesType]
        shared_code: pg.Col[str] = pg.fk(Region.code, on_delete=pg.enums.OnDelete.NO_ACTION)
        tag_code: pg.Col[str] = pg.col(index=True)
        employee_code: pg.Col[str] = pg.col(unique=True)
        wing: pg.Col[str]
        level: pg.Col[int] = pg.col(index=True)

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.Check(cls.level > 0),
                pg.Unique(cls.wing, cls.level),
            )

    fk_targets = {(fk.columns, fk.ref_table) for fk in StiFkRoot.__pg_resolved_fks__}
    assert (("booking_channel_type_id",), "booking_channel_type") in fk_targets
    assert (("species_type_id",), "species_type") in fk_targets
    assert (("shared_code",), "region") in fk_targets
    assert len(StiFkRoot.__pg_resolved_fks__) == 3
    assert any(ix.columns == ("tag_code",) for ix in StiFkRoot.__pg_resolved_indexes__)
    assert [ck.expr_sql for ck in StiFkRoot.__pg_resolved_checks__] == [
        "booking_channel_type_id <> 2 OR (level > 0)"
    ]
    scoped = {ix.columns: ix.where_sql for ix in StiFkRoot.__pg_resolved_indexes__ if ix.unique}
    assert scoped == {
        ("employee_code",): "booking_channel_type_id = 2",
        ("wing", "level"): "booking_channel_type_id = 2",
    }
    assert not StiFkRoot.__pg_columns__["employee_code"].unique
    assert any(
        ix.columns == ("level",) and not ix.unique for ix in StiFkRoot.__pg_resolved_indexes__
    )

    # Conflicting FK on a shared STI column raises SchemaLintError:
    with pytest.raises(pg.SchemaLintError, match="conflicting foreign key target"):

        class ConflictVarC(StiFkRoot, variant=BookingChannelType.TRAVEL_DESK):
            shared_code: pg.Col[str] = pg.fk(Dormitory.code, on_delete=pg.enums.OnDelete.NO_ACTION)


def test_explicit_fks_require_on_delete_and_type_table_auto_fk_defaults_restrict() -> None:
    with pytest.raises(TypeError, match="on_delete"):
        pg.fk(Region)  # ty: ignore[missing-argument]

    with pytest.raises(TypeError, match="on_delete"):
        pg.self_fk()  # ty: ignore[missing-argument]

    with pytest.raises(TypeError, match="on_delete"):
        pg.ForeignKey(  # ty: ignore[missing-argument]
            (Region.region_id,), (Region.region_id,)
        )

    species_fk = next(fk for fk in Guest.__pg_resolved_fks__ if fk.columns == ("species_type_id",))
    assert species_fk.on_delete == "restrict"


def test_fk_column_naming_accepts_exact_and_role_prefixed_and_rejects_others() -> None:
    assert any(fk.columns == ("parent_region_id",) for fk in Region.__pg_resolved_fks__)
    assert any(fk.columns == ("primary_guest_id",) for fk in Booking.__pg_resolved_fks__)

    with pytest.raises(pg.SchemaLintError, match="must be named 'region_id' or '<role>_region_id'"):

        class BadEntityFk(pg.Table, schema="public"):
            bad_entity_fk_id: pg.Col[int] = pg.pk()
            owner_id: pg.Col[int] = pg.fk(Region, on_delete=pg.enums.OnDelete.RESTRICT)

    with pytest.raises(
        pg.SchemaLintError, match="must be named 'bad_self_fk_id' or '<role>_bad_self_fk_id'"
    ):

        class BadSelfFk(pg.Table, schema="public"):
            bad_self_fk_id: pg.Col[int] = pg.pk()
            parent_id: pg.Col[int | None] = pg.self_fk(
                on_delete=pg.enums.OnDelete.SET_NULL, default=None
            )

    with pytest.raises(
        pg.SchemaLintError,
        match="must be named 'species_type_id' or '<role>_species_type_id'",
    ):

        class BadTypeFk(pg.Table, schema="public"):
            bad_type_fk_id: pg.Col[int] = pg.pk()
            species_id: pg.Col[SpeciesType]


def test_fk_naming_rule_exempts_read_only_and_temp_tables_in_every_fk_form() -> None:
    """External (read-only) and staging (temp) shapes keep their names, whatever the FK form."""

    class LegacyStayMemo(pg.Table, read_only=True, schema="public"):
        legacy_stay_memo_id: pg.Col[int] = pg.pk()
        author: pg.Col[int]
        reply_to: pg.Col[int | None] = pg.self_fk(
            on_delete=pg.enums.OnDelete.NO_ACTION, default=None
        )

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.ForeignKey(
                    (cls.author,),
                    (Guest.guest_id,),
                    on_delete=pg.enums.OnDelete.NO_ACTION,
                ),
            )

    class StageStayMemoType(pg.Table, temp=True):
        author: pg.Col[int]

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.ForeignKey(
                    (cls.author,),
                    (Guest.guest_id,),
                    on_delete=pg.enums.OnDelete.NO_ACTION,
                ),
            )

    assert {fk.columns for fk in LegacyStayMemo.__pg_resolved_fks__} == {
        ("author",),
        ("reply_to",),
    }
    assert [fk.columns for fk in StageStayMemoType.__pg_resolved_fks__] == [("author",)]


def test_nullable_unique_requires_unique_nulls_and_emits_nulls_not_distinct() -> None:
    import pgdorm.migrate as pgm

    class GoodUniqueNulls(pg.Table, schema="public"):
        good_unique_nulls_id: pg.Col[int] = pg.pk()
        code: pg.Col[str] = pg.col(unique=True)
        ext_distinct: pg.Col[str | None] = pg.col(
            unique=True, nulls=pg.enums.UniqueNulls.DISTINCT, default=None
        )
        ext_nnd: pg.Col[str | None] = pg.col(
            unique=True, nulls=pg.enums.UniqueNulls.NOT_DISTINCT, default=None
        )
        tenant_code: pg.Col[str]
        deleted_at: pg.Col[str | None] = pg.col(default=None)

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.Unique(cls.tenant_code, cls.deleted_at, nulls=pg.enums.UniqueNulls.NOT_DISTINCT),
                pg.Index(
                    cls.tenant_code,
                    cls.ext_distinct,
                    unique=True,
                    nulls=pg.enums.UniqueNulls.NOT_DISTINCT,
                ),
                pg.Index(
                    cls.tenant_code,
                    cls.ext_nnd,
                    unique=True,
                    where=cls.ext_nnd.is_not_null(),
                ),
            )

    snap = pgm.snapshot_from_tables(GoodUniqueNulls, schema="public")
    ops = pgm.diff_snapshots(pgm.SchemaSnapshot(schema="public", tables={}), snap)
    plan = pgm.compile_plan(ops, schema="public")
    ddls = [s.sql for s in plan.steps if s.sql is not None]
    assert any("UNIQUE NULLS NOT DISTINCT (ext_nnd)" in s for s in ddls)
    assert any("UNIQUE (ext_distinct)" in s for s in ddls)
    assert any("UNIQUE NULLS NOT DISTINCT (tenant_code, deleted_at)" in s for s in ddls)
    assert any("CREATE UNIQUE INDEX" in s and "NULLS NOT DISTINCT" in s for s in ddls)

    with pytest.raises(pg.SchemaLintError, match="UNIQUE on nullable column"):

        class MissingNullsCol(pg.Table, schema="public"):
            missing_nulls_col_id: pg.Col[int] = pg.pk()
            ext: pg.Col[str | None] = pg.col(unique=True, default=None)

    with pytest.raises(pg.SchemaLintError, match="only valid when `unique=True`"):

        class NullsWithoutUnique(pg.Table, schema="public"):
            nulls_without_unique_id: pg.Col[int] = pg.pk()
            ext: pg.Col[str | None] = pg.col(nulls=pg.enums.UniqueNulls.DISTINCT, default=None)

    with pytest.raises(pg.SchemaLintError, match="redundant when all UNIQUE columns are NOT NULL"):

        class RedundantNullsNotNull(pg.Table, schema="public"):
            redundant_nulls_not_null_id: pg.Col[int] = pg.pk()
            code: pg.Col[str] = pg.col(unique=True, nulls=pg.enums.UniqueNulls.DISTINCT)

    with pytest.raises(pg.SchemaLintError, match="UNIQUE on nullable column"):

        class MissingNullsTableUnique(pg.Table, schema="public"):
            missing_nulls_table_unique_id: pg.Col[int] = pg.pk()
            a: pg.Col[str]
            b: pg.Col[str | None] = pg.col(default=None)

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Unique(cls.a, cls.b),)

    with pytest.raises(pg.SchemaLintError, match="UNIQUE on nullable column"):

        class MissingNullsUniqueIndex(pg.Table, schema="public"):
            missing_nulls_unique_index_id: pg.Col[int] = pg.pk()
            a: pg.Col[str]
            b: pg.Col[str | None] = pg.col(default=None)

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Index(cls.a, cls.b, unique=True),)


def test_pg18_keywords_and_non_snake_identifiers_rejected() -> None:
    with pytest.raises(pg.SchemaLintError, match="cannot use PostgreSQL keyword 'order'"):

        class Order(pg.Table, schema="public"):
            order_id: pg.Col[int] = pg.pk()

    with pytest.raises(pg.SchemaLintError, match="cannot use PostgreSQL keyword 'user'"):

        class User(pg.Table, schema="public"):
            user_id: pg.Col[int] = pg.pk()

    with pytest.raises(pg.SchemaLintError, match="cannot use PostgreSQL keyword 'time'"):

        class BadTimeCol(pg.Table, schema="public"):
            bad_time_col_id: pg.Col[int] = pg.pk()
            time: pg.Col[str]

    with pytest.raises(pg.SchemaLintError, match="cannot use PostgreSQL keyword 'values'"):

        class BadValuesCol(pg.Table, schema="public"):
            bad_values_col_id: pg.Col[int] = pg.pk()
            values: pg.Col[str]

    with pytest.raises(pg.SchemaLintError, match="lowercase snake_case"):

        class BadUpperCol(pg.Table, schema="public"):
            bad_upper_col_id: pg.Col[int] = pg.pk()
            CamelCol: pg.Col[str]


def test_schema_set_collision_check_sees_partial_auto_fk_index_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    region_snap = pgm.snapshot_from_tables(Region, schema="public").tables["region"]
    partial_name = next(i.name for i in region_snap.indexes if i.where_sql is not None)

    monkeypatch.setattr(
        Dormitory,
        "__pg_resolved_indexes__",
        (dataclasses.replace(Room.__pg_resolved_indexes__[0], name=partial_name),),
    )
    with pytest.raises(pg.SchemaLintError, match=f"Duplicate index name '{partial_name}'"):
        pg.model.validate_schema_set([Region, Dormitory])


def test_explicit_schema_required_on_concrete_tables_and_type_tables() -> None:
    with pytest.raises(pg.SchemaLintError, match=r'explicit `schema="\.\.\."` is required'):

        class NoSchemaTable(pg.Table):
            no_schema_table_id: pg.Col[int] = pg.pk()

    with pytest.raises(pg.SchemaLintError, match=r'explicit `schema="\.\.\."` is required'):

        class NoSchemaType(pg.TypeTable):
            A = 1

    with pytest.raises(pg.SchemaLintError, match=r'explicit `schema="\.\.\."` is required'):

        class BlankSchemaTable(pg.Table, schema="   "):
            blank_schema_table_id: pg.Col[int] = pg.pk()

    assert Region.__pg_schema__ == "core"
    assert StageGuestFeed.__pg_schema__ is None


def test_schema_validation_guardrails_and_sti_dispatch() -> None:
    @dataclasses.dataclass
    class _MutBox:
        items: list[int]

    with pytest.raises(pg.SchemaLintError, match="TemporalPrimaryKey"):
        pg.TemporalPrimaryKey(RoomAssignment.stay)

    with pytest.raises(pg.SchemaLintError, match="opclass"):
        pg.Index(Region.code, opclass="text_pattern_ops) WHERE (1=1")

    with pytest.raises(pg.SchemaLintError, match="secret=True"):

        class SecDef(pg.Table, schema="public"):
            sec_def_id: pg.Col[int] = pg.pk()
            tok: pg.Col[str] = pg.col(secret=True, default="plain")

    with pytest.raises(pg.SchemaLintError, match="Mutable default"):

        class MutDef(pg.Table, schema="public"):
            mut_def_id: pg.Col[int] = pg.pk()
            buf: pg.Col[bytes] = pg.col(default=bytearray(b"x"))

    with pytest.raises(pg.SchemaLintError, match="Mutable default"):

        class MutDcDef(pg.Table, schema="public"):
            mut_dc_def_id: pg.Col[int] = pg.pk()
            box: pg.Col[pg.Jsonb[_MutBox]] = pg.col(default=_MutBox(items=[]))

    with pytest.raises(pg.SchemaLintError, match="at least one column"):

        class EmptyPart(pg.Table, schema="public"):
            empty_part_id: pg.Col[int] = pg.pk()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.PartitionBy.range(),)

    with pytest.raises(pg.SchemaLintError, match="single table"):

        class CrossFk(pg.Table, schema="public"):
            cross_fk_id: pg.Col[int] = pg.pk()
            region_id: pg.Col[int]
            guest_id: pg.Col[int]

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (
                    pg.ForeignKey(
                        (cls.region_id, cls.guest_id),
                        (Region.region_id, Guest.guest_id),
                        on_delete=pg.enums.OnDelete.CASCADE,
                    ),
                )

    with pytest.raises(pg.SchemaLintError, match="63-byte"):

        class LongCol(pg.Table, schema="public"):
            long_col_id: pg.Col[int] = pg.pk()
            aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa_one: pg.Col[str]
            aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa_two: pg.Col[str]

    with pytest.raises(pg.SchemaLintError, match="Duplicate constraint name"):

        class LongArr(pg.Table, schema="public"):
            long_arr_id: pg.Col[int] = pg.pk()
            matrix_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa_one: pg.Col[list[list[int]]]
            matrix_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa_two: pg.Col[list[list[int]]]

    with pytest.raises(pg.SchemaLintError, match="nullable"):

        class NullPk(pg.Table, schema="public"):
            null_pk_id: pg.Col[int | None] = pg.pk()

    with pytest.raises(pg.SchemaLintError, match="TemporalPrimaryKey"):

        class DualPk(pg.Table, schema="public"):
            dual_pk_id: pg.Col[int] = pg.pk()
            room_id: pg.Col[int]
            stay: pg.Col[pg.Range[date]]

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.TemporalPrimaryKey(cls.room_id, cls.stay),)

    with pytest.raises(pg.SchemaLintError, match=r"more than one pg\.discriminator"):

        class DualDisc(pg.Table, schema="public"):
            dual_disc_id: pg.Col[int] = pg.pk()
            species_type_id: pg.Col[SpeciesType] = pg.discriminator(SpeciesType)
            payment_method_type_id: pg.Col[PaymentMethodType] = pg.discriminator(PaymentMethodType)

    with pytest.raises(pg.SchemaLintError, match="joined=True"):

        class TempCti(Task, joined=True, temp=True):
            extra: pg.Col[str]

    with pytest.raises(ValueError, match="requires payment_method_type_id"):
        CardPayment(
            booking_id=1,
            amount=Decimal("5.00"),
            card_last4="4242",
            payment_method_type_id=PaymentMethodType.VOUCHER,  # ty: ignore[unknown-argument]
        )

    # STI root Create.to_model() dispatches to concrete variant subclass
    sti_model = pg.Create(
        Payment,
        booking_id=1,
        amount=Decimal("10.00"),
        payment_method_type_id=PaymentMethodType.CARD,
        card_last4="4242",
    ).to_model()
    assert isinstance(sti_model, CardPayment)
    assert sti_model.card_last4 == "4242"

    # STI variant unique pg.Index propagation (both plain and partial)
    with pytest.raises(pg.SchemaLintError, match="Duplicate"):  # noqa: PT012

        class StiUniqRoot(pg.Table, schema="public"):
            sti_uniq_root_id: pg.Col[int] = pg.pk()
            species_type_id: pg.Col[SpeciesType] = pg.discriminator(SpeciesType)

        class StiUniqVar(StiUniqRoot, variant=SpeciesType.SAVANNA):
            tag: pg.Col[str]

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (
                    pg.Index(cls.tag, unique=True),
                    pg.Index(cls.tag, unique=True, where=cls.tag != ""),
                )

        assert any(ix.unique and ix.where_sql for ix in StiUniqRoot.__pg_resolved_indexes__)
        raise pg.SchemaLintError("Duplicate")

    # Static SELECT SQL compilation with WHERE, HAVING, GROUP BY, ORDER BY, LIMIT, OFFSET
    q_full = (
        pg.select(Region)
        .columns(Region.code, pg.count(Region.region_id).alias("n"))
        .where(Region.code != "EU")
        .group_by(Region.code)
        .having(pg.count(Region.region_id) > 0)
        .order_by(Region.code.asc())
        .limit(5)
        .offset(1, reason="unit")
    )
    sql_full = pg.model.compile_static_select_sql(q_full, pg.compile)
    assert "WHERE region.code <> 'EU'" in sql_full
    assert "HAVING count(" in sql_full
    assert "region_id) > 0" in sql_full
    assert "\nLIMIT 5\nOFFSET 1" in sql_full
    sql_sti = pg.model.compile_static_select_sql(
        pg.select(CardPayment).where(CardPayment.amount > Decimal("1.00")), pg.compile
    )
    assert "AND (payment.amount > 1.00)" in sql_sti
    assert "\nLIMIT 1" in pg.model.compile_static_select_sql(pg.select(Region).limit(1), pg.compile)
