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
from pgdorm import typing as pgt
from pgdorm.model import resolve_pg_type
from tests.test_support.abstract_types import (
    AbstractBareTypeBase,
    AbstractSchemaTypeBase,
    AbstractUpperTypeBase,
    BareChildType,
    InheritedLookupType,
    OverriddenLookupType,
    kebab_code,
    upper_code,
)
from tests.test_support.dorm import (
    DORM_CORE_TABLES,
    BankTransfer,
    Bath,
    Booking,
    BookingChannelType,
    BookingStatusType,
    CardPayment,
    CleaningTask,
    Code,
    DoorEvent,
    DoorEventDefault,
    Dormitory,
    FrontDeskNote,
    Guest,
    Payment,
    PaymentMethodType,
    Region,
    Room,
    RoomCategoryType,
    RoomFixture,
    SecurityAlert,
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
    _assert_type_table_lint_error("duplicate seeded code", codes={1: "dup", 2: "dup"})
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
    class UnboundCode(IntEnum):
        X = 1

    assert SpeciesType.SAVANNA.pk is SpeciesType.SAVANNA
    assert SpeciesType.SAVANNA.code == "savanna"
    assert SpeciesType.__constraints__() == ()
    assert SpeciesType.__generated__() == ()
    aliased = SpeciesType.alias("st")
    assert aliased.pk.table_alias == "st"
    assert aliased.code.table_alias == "st"
    with pytest.raises(ValueError, match="non-empty"):
        SpeciesType.alias("")

    # 1. Auto-FK sugar wires FK automatically for bare Col[TypeTable], default=, and nullable;
    #    column-first modifiers, self_fk target_col, Index sort orders, and UniqueNulls all resolve.
    assert Guest.__pg_columns__["species_type_id"].fk is not None
    assert Guest.__pg_columns__["species_type_id"].fk.ref_table == "species_type"

    class SubSecurityLog(SecurityDeskLog, abstract=True):
        _private: ClassVar[int] = 1
        shift_code: pg.Col[Code] = pg.col(default="DAY")

    class SubSecurityLog2(SubSecurityLog, abstract=True):
        pass

    class SchemaRuleSample(SubSecurityLog2, schema="public"):
        schema_rule_sample_id: pg.Col[int] = pg.pk()
        shift_code: pg.Col[Code] = pg.col(default="NIGHT")
        species_type_id: pg.Col[SpeciesType | None] = pg.col(default=None)
        primary_species_type_id: pg.Col[SpeciesType] = pg.col(default=SpeciesType.SAVANNA)
        unbound: pg.Col[UnboundCode] = pg.col(default=UnboundCode.X)
        email: pg.Col[Annotated[str, pg.MaxLen(120)]] = pg.col(unique=True)
        balance: pg.Col[Annotated[Decimal, pg.Numeric(10, 2)]] = pg.col(default=Decimal("0.00"))
        ratio: pg.Col[Annotated[Decimal, pg.Numeric(6)]] = pg.col(default=Decimal(1))
        fallback_schema_rule_sample_id: pg.Col[int | None] = pg.self_fk(
            target_col="schema_rule_sample_id",
            deferrable=True,
            initially_deferred=True,
            default=None,
            on_delete=pg.enums.OnDelete.NO_ACTION,
        )
        ext_distinct: pg.Col[str | None] = pg.col(
            unique=True, nulls=pg.enums.UniqueNulls.DISTINCT, default=None
        )
        ext_nnd: pg.Col[str | None] = pg.col(
            unique=True, nulls=pg.enums.UniqueNulls.NOT_DISTINCT, default=None
        )
        tenant_code: pg.Col[str] = pg.col(default="t1")
        rank: pg.Col[int | None] = pg.col(default=None)

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.ForeignKey(
                    (cls.species_type_id,),
                    (SpeciesType.pk,),
                    on_delete=pg.enums.OnDelete.NO_ACTION,
                ),
                pg.Unique(
                    cls.tenant_code, cls.ext_distinct, nulls=pg.enums.UniqueNulls.NOT_DISTINCT
                ),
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
                pg.Index(cls.tenant_code, pg.Index.desc(cls.email)),
                pg.Index(
                    pg.Index.asc(cls.tenant_code, nulls_first=True),
                    pg.Index.desc(cls.rank, nulls_last=True),
                ),
                pg.Index(pg.Index.asc(cls.tenant_code)),
                pg.Index(pg.Index.desc(cls.email, nulls_last=True)),
            )

    assert SchemaRuleSample.__pg_columns__["species_type_id"].fk is not None
    assert SchemaRuleSample.__pg_columns__["primary_species_type_id"].fk is not None
    assert SchemaRuleSample.__pg_columns__["unbound"].fk is None
    assert len(SchemaRuleSample.__pg_resolved_fks__) == 4
    assert SchemaRuleSample.email.pg_type == "varchar(120)"
    assert SchemaRuleSample.balance.pg_type == "numeric(10,2)"
    assert SchemaRuleSample.ratio.pg_type == "numeric(6)"
    ir = SchemaRuleSample._to_ir_spec()
    by_name = {c.name: c for c in ir.columns}
    assert by_name["ext_nnd"].unique is True
    assert by_name["ext_nnd"].nulls_not_distinct is True
    assert by_name["ext_distinct"].unique is True
    assert by_name["ext_distinct"].nulls_not_distinct is False
    assert any(
        u.columns == ("tenant_code", "ext_distinct") and u.nulls_not_distinct
        for u in ir.unique_constraints
    )
    assert any(ix.unique and ix.nulls_not_distinct for ix in ir.indexes)
    ord_tuples = {ix.column_orders for ix in SchemaRuleSample.__pg_resolved_indexes__}
    assert ("", "DESC") in ord_tuples
    assert ("ASC NULLS FIRST", "DESC NULLS LAST") in ord_tuples
    assert ("DESC NULLS LAST",) in ord_tuples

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


def test_constraint_lint_errors() -> None:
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


def test_sti_multi_empty_variant_and_table_pk_refs() -> None:
    assert (
        CardPayment(booking_id=1, amount=Decimal("10.00"), card_last4="4242").payment_method_type_id
        is PaymentMethodType.CARD
    )
    assert (
        BankTransfer(booking_id=1, amount=Decimal("10.00"), iban="DE00").payment_method_type_id
        is PaymentMethodType.TRANSFER
    )
    assert Payment._to_ir_spec().checks
    assert DoorEvent.door_event_id.primary_key
    assert DoorEvent.scanned_at.primary_key
    assert DoorEvent.scanned_at.partition_key


def test_abstract_mixin_diamond_and_private_fields() -> None:
    assert {"security_alert_id", "logged_by", "shift_code"} <= set(SecurityAlert.__pg_columns__)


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

    assert resolve_pg_type(pg.Col[UuidColEnum], col_origin=pg.Col).pg_type == "uuid"
    guest_dto = pg.Create(Guest, email="a@herd.org", first_name="Ada", last_name="Herd").to_dict()
    assert "guest_id" not in guest_dto
    assert "public_id" not in guest_dto
    assert pg.Patch(Region, name=pg.UNSET).dirty_mask == 0
    assert pg.Patch(Payment, amount=Decimal("10.00")).to_dict() == {"amount": Decimal("10.00")}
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


def test_unsupported_constraint_object_is_named_in_the_error() -> None:
    with pytest.raises(TypeError, match="not-a-constraint"):

        class UnitBrokenConstraint(pg.Table, schema="public"):
            unit_broken_constraint_id: pg.Col[int] = pg.pk()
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
                "class_attr_constraint_id": pg.pk(),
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
            table_with_indexes_hook_id: pg.Col[int] = pg.pk()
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
        pg.TemporalUnique(DoorEvent.door_event_id, DoorEvent.door_event_id),
        pg.PartitionBy(strategy=pg.enums.PartitionStrategy.RANGE, columns=("created_at",)),
    )
    with pytest.raises(pg.SchemaLintError, match="at least two columns"):
        pg.TemporalUnique(DoorEvent.door_event_id)
    with pytest.raises(pg.SchemaLintError, match="valid non-empty SQL expression"):
        pg.ServerDefault(sql="'ok', smuggled_col text DEFAULT 'x'")
    assert pg.ServerDefault(is_identity=True).sql is None
    for bad in bad_constraints:
        with pytest.raises(pg.SchemaLintError, match=r"cannot be assigned.*__constraints__"):
            type(
                f"Bare{type(bad).__name__}Table",
                (pg.Table,),
                {
                    "__annotations__": {f"bare_{type(bad).__name__.lower()}_table_id": pg.Col[int]},
                    f"bare_{type(bad).__name__.lower()}_table_id": pg.pk(),
                    "stray_constraint": bad,
                },
                schema="public",
            )

    with pytest.raises(pg.SchemaLintError, match=r"Unique cannot be assigned.*__constraints__"):

        class TableWithConstraintTupleAttr(pg.Table, schema="public"):
            table_with_constraint_tuple_attr_id: pg.Col[int] = pg.pk()
            code: pg.Col[str] = pg.col()
            constraints = (pg.Unique(DoorEvent.door_event_id),)


def test_constraint_referencing_foreign_or_string_column_fails() -> None:
    with pytest.raises(pg.SchemaLintError, match="does not belong"):

        class UnitBadConstraintCol(pg.Table, schema="public"):
            unit_bad_constraint_col_id: pg.Col[int] = pg.pk()
            email: pg.Col[str] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Unique(DoorEvent.door_event_id),)

    bad_ref: Any = "email"
    with pytest.raises(TypeError, match="expects Col descriptors"):

        class UnitStrConstraintCol(pg.Table, schema="public"):
            unit_str_constraint_col_id: pg.Col[int] = pg.pk()
            email: pg.Col[str] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Unique(bad_ref),)

    with pytest.raises(TypeError, match="referenced columns must be Col"):

        class UnitStrFkRef(pg.Table, schema="public"):
            unit_str_fk_ref_id: pg.Col[int] = pg.pk()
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
    from datetime import time, timedelta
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
            unit_bad_custom_id: pg.Col[int] = pg.pk()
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
            .join_cte(cte, Region.region_id, cte[Region.region_id])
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

    # Late STI variant registration MUST fail loudly after freeze()
    with pytest.raises(pg.SchemaLintError, match="frozen table"):

        class RegVarB(Payment, variant=PaymentMethodType.CARD):
            val_b: pg.Col[int] = pg.col()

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

    # G1b: Non-TypeTable ending in Type forbidden
    with pytest.raises(pg.SchemaLintError, match="TypeTable"):

        class WidgetType(pg.Table, schema="public"):
            widget_type_id: pg.Col[int] = pg.pk()

    # G1c: TypeTable NOT ending in Type forbidden
    with pytest.raises(pg.SchemaLintError, match="must end with `Type`"):

        class MissingSuffix(pg.TypeTable, schema="public"):
            X = 1

    # G6a: Reserved `_pgdorm` schema forbidden for user tables
    with pytest.raises(pg.SchemaLintError, match="reserved"):

        class UserLedger(pg.Table, schema="_pgdorm"):
            user_ledger_id: pg.Col[int] = pg.pk()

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
        pg.model.validate_schema_set([SpeciesType, RoomCategoryType])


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
    assert set(ordered) == {TaskKindType, Region, Dormitory, Room, Task}
    assert ordered.index(Region) < ordered.index(Dormitory) < ordered.index(Room)
    assert ordered.index(Room) < ordered.index(Task)
    assert ordered.index(TaskKindType) < ordered.index(Task)
    assert deferred == ()
    sti_ordered, _ = order_tables_for_ddl(
        (CardPayment, Payment, PaymentMethodType),
        default_schema="desk",
    )
    assert sti_ordered == (PaymentMethodType, Payment)
    with pytest.raises(TypeError, match="abstract mixin"):
        order_tables_for_ddl((SecurityDeskLog,))

    # External FK parent not in the passed set is ignored cleanly:
    assert order_tables_for_ddl((Dormitory,)) == ((Dormitory,), ())
    assert order_tables_for_ddl((CleaningTask,)) == ((Task,), ())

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
        booking_status_type_id: pg.Col[BookingStatusType] = pg.discriminator(BookingStatusType)
        note: pg.Col[Annotated[str, "arbitrary_meta"]] = pg.col(default="x")

    # Discriminated root with zero STI variants exercises build_inheritance_checks empty path.
    assert StiFkRoot._to_ir_spec().checks == ()

    class StiEmptyVar(StiFkRoot, variant=BookingStatusType.PENDING):
        pass

    assert StiEmptyVar().booking_status_type_id is BookingStatusType.PENDING

    class StiFkVarA(StiFkRoot, variant=BookingStatusType.CONFIRMED):
        species_type_id: pg.Col[SpeciesType]
        shared_code: pg.Col[Code]
        tag_code: pg.Col[str] = pg.col(index=True)
        amount: pg.Col[int] = pg.col()

    assert StiFkVarA.__pg_columns__["amount"].pg_type == "int8"
    with pytest.raises(pg.SchemaLintError, match="amount"):

        class ConflictTypeVar(StiFkRoot, variant=BookingStatusType.CANCELLED):
            amount: pg.Col[str] = pg.col()

    before_create = pg.Create(
        StiFkRoot, booking_status_type_id=BookingStatusType.CONFIRMED, amount=10
    ).to_dict()
    assert before_create["amount"] == 10

    # Variant B declares the same TypeTable FK (deduplicated), adds an FK to `shared_code`,
    # redeclares `tag_code` with `index=True` (deduplicated), redeclares `amount` (same type,
    # refreshing DTO cache), overrides `note`, and adds variant-scoped Check/Unique:
    class StiFkVarB(StiFkRoot, variant=BookingStatusType.CHECKED_IN):
        note: pg.Col[str] = pg.col()
        species_type_id: pg.Col[SpeciesType]
        shared_code: pg.Col[Code] = pg.fk(Region.code, on_delete=pg.enums.OnDelete.NO_ACTION)
        tag_code: pg.Col[str] = pg.col(index=True)
        amount: pg.Col[int] = pg.col()
        bonus_code: pg.Col[str | None] = pg.col(default=None)
        employee_code: pg.Col[str] = pg.col(unique=True)
        wing: pg.Col[str]
        level: pg.Col[int] = pg.col(index=True)

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.Check(cls.level > 0),
                pg.Unique(cls.wing, cls.level),
                pg.Index(cls.wing, unique=True),
                pg.Index(cls.wing, unique=True, where=cls.wing != ""),
            )

    after_create = pg.Create(
        StiFkRoot,
        booking_status_type_id=BookingStatusType.CHECKED_IN,
        amount=10,
        bonus_code="VIP",
    ).to_dict()
    assert after_create["bonus_code"] == "VIP"
    assert pg.Patch(StiFkRoot, bonus_code="X").to_dict() == {"bonus_code": "X"}
    assert StiFkRoot._to_ir_spec().checks

    fk_targets = {(fk.columns, fk.ref_table) for fk in StiFkRoot.__pg_resolved_fks__}
    assert (("booking_status_type_id",), "booking_status_type") in fk_targets
    assert (("species_type_id",), "species_type") in fk_targets
    assert (("shared_code",), "region") in fk_targets
    assert len(StiFkRoot.__pg_resolved_fks__) == 3
    assert any(ix.columns == ("tag_code",) for ix in StiFkRoot.__pg_resolved_indexes__)
    assert [ck.expr_sql for ck in StiFkRoot.__pg_resolved_checks__] == [
        "booking_status_type_id <> 3 OR (level > 0)"
    ]
    scoped = [(ix.columns, ix.where_sql) for ix in StiFkRoot.__pg_resolved_indexes__ if ix.unique]
    assert ("employee_code", "booking_status_type_id = 3") in [
        (cols[0], where) for cols, where in scoped if len(cols) == 1
    ]
    assert (("wing", "level"), "booking_status_type_id = 3") in scoped
    assert (("wing",), "booking_status_type_id = 3") in scoped
    assert any(
        cols == ("wing",)
        and where is not None
        and "booking_status_type_id = 3" in where
        and "wing" in where
        for cols, where in scoped
    )
    assert not StiFkRoot.__pg_columns__["employee_code"].unique
    assert any(
        ix.columns == ("level",) and not ix.unique for ix in StiFkRoot.__pg_resolved_indexes__
    )

    # Conflicting FK on a shared STI column raises SchemaLintError:
    with pytest.raises(pg.SchemaLintError, match="conflicting foreign key target"):

        class ConflictVarC(StiFkRoot, variant=BookingStatusType.CHECKED_OUT):
            shared_code: pg.Col[Code] = pg.fk(Dormitory.code, on_delete=pg.enums.OnDelete.NO_ACTION)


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
    partial_name = pg.index_name(Region, Region.parent_region_id, partial=True)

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
    with pytest.raises(pg.SchemaLintError, match="opclass"):
        pg.Index.col(Region.code, opclass="text_pattern_ops) WHERE (1=1")

    with pytest.raises(pg.SchemaLintError, match="secret=True"):

        class SecDef(pg.Table, schema="public"):
            sec_def_id: pg.Col[int] = pg.pk()
            tok: pg.Col[str] = pg.col(secret=True, default="plain")

    with pytest.raises(pg.SchemaLintError, match="Mutable default"):

        class MutDef(pg.Table, schema="public"):
            mut_def_id: pg.Col[int] = pg.pk()
            buf: pg.Col[bytes] = pg.col(default=bytearray(b"x"))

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

    with pytest.raises(pg.SchemaLintError, match=r"more than one pg\.discriminator"):

        class DualDisc(pg.Table, schema="public"):
            dual_disc_id: pg.Col[int] = pg.pk()
            species_type_id: pg.Col[SpeciesType] = pg.discriminator(SpeciesType)
            payment_method_type_id: pg.Col[PaymentMethodType] = pg.discriminator(PaymentMethodType)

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


def test_abstract_type_table_inheritance_overrides_and_guardrails() -> None:
    assert AbstractSchemaTypeBase.__pg_abstract__ is True
    assert AbstractSchemaTypeBase.__pg_schema__ == "core"
    assert AbstractSchemaTypeBase.__pg_code_fn__ is None

    assert AbstractUpperTypeBase.__pg_abstract__ is True
    assert AbstractUpperTypeBase.__pg_schema__ == "core"
    assert AbstractUpperTypeBase.__pg_code_fn__ is upper_code

    assert AbstractBareTypeBase.__pg_abstract__ is True
    assert AbstractBareTypeBase.__pg_schema__ is None
    assert AbstractBareTypeBase.__pg_code_fn__ is None

    assert InheritedLookupType.__pg_abstract__ is False
    assert InheritedLookupType.__pg_schema__ == "core"
    assert InheritedLookupType.__pg_table__ == "inherited_lookup_type"
    assert InheritedLookupType.__pg_code_fn__ is upper_code
    assert InheritedLookupType.FRONT_DESK.code == "FRONT_DESK"
    assert InheritedLookupType.FRONT_DESK.display_label == "Front Desk"
    assert InheritedLookupType.FRONT_DESK.__pg_code_fn__ is upper_code

    assert OverriddenLookupType.__pg_abstract__ is False
    assert OverriddenLookupType.__pg_schema__ == "ops"
    assert OverriddenLookupType.__pg_code_fn__ is kebab_code
    assert OverriddenLookupType.LOW_PRIORITY.code == "low-priority"
    assert OverriddenLookupType.HIGH_PRIORITY.display_label == "High Priority"

    assert BareChildType.__pg_abstract__ is False
    assert BareChildType.__pg_schema__ == "desk"
    assert BareChildType.STANDARD.code == "standard"

    with pytest.raises(pg.SchemaLintError, match="concrete"):
        pg.Registry(AbstractSchemaTypeBase)

    reg = pg.Registry(InheritedLookupType, OverriddenLookupType, BareChildType)
    assert reg.tables == (InheritedLookupType, OverriddenLookupType, BareChildType)
    pg.model.validate_schema_set(
        [AbstractSchemaTypeBase, AbstractUpperTypeBase, AbstractBareTypeBase, *reg.tables]
    )

    with pytest.raises(pg.SchemaLintError, match="cannot define enum members"):

        class AbstractWithMembers(pg.TypeTable, schema="core", abstract=True):
            A = 1

    with pytest.raises(pg.SchemaLintError, match="cannot specify `codes=`"):

        class AbstractWithCodes(pg.TypeTable, schema="core", codes={1: "a"}, abstract=True):
            pass

    with pytest.raises(pg.SchemaLintError, match="reserved for pgdorm"):

        class AbstractReserved(pg.TypeTable, schema="_pgdorm", abstract=True):
            pass

    with pytest.raises(
        pg.SchemaLintError,
        match=r"cannot declare additional columns.*@property.*code_fn=.*pg\.Table",
    ):

        class AbstractWithCol(pg.TypeTable, schema="core", abstract=True):
            extra: pg.Col[str]

    with pytest.raises(pg.SchemaLintError, match=r'explicit `schema="\.\.\."` is required'):

        class MissingSchemaChildType(AbstractBareTypeBase):
            A = 1

    with pytest.raises(pg.SchemaLintError, match="must end with `Type`"):

        class MissingSuffixChild(AbstractSchemaTypeBase):
            A = 1

    with pytest.raises(pg.SchemaLintError, match="at least one member"):

        class EmptyChildType(AbstractSchemaTypeBase):
            pass


def test_guardrail_hints_and_unreferenced_id_column_lint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Sharpened untyped JSON/JSONB error directs users to typed pg.jsonb() and removes stale CTI.
    with pytest.raises(
        pg.SchemaLintError,
        match=r"Untyped JSON/JSONB.*Col\[MyModel\] = pg\.jsonb\(\).*normalized child tables",
    ) as json_exc:

        class JsonPayload(pg.Table, schema="public"):
            json_payload_id: pg.Col[int] = pg.pk()
            payload: pg.Col[dict[str, object]]

    assert "CTI" not in str(json_exc.value)

    # Full Dormitory schema passes cleanly.
    pg.model.validate_schema_set(DORM_CORE_TABLES)

    # Single unreferenced external *_id column on one permanent table is allowed.
    str_resolved = resolve_pg_type(pg.Col[str], col_origin=pg.Col)
    int_resolved = resolve_pg_type(pg.Col[int], col_origin=pg.Col)
    int4_resolved = resolve_pg_type(pg.Col[pg.Int4], col_origin=pg.Col)
    uuid_resolved = resolve_pg_type(pg.Col[UUID], col_origin=pg.Col)
    ext_col = pg.Col(name="external_vendor_id", resolved=str_resolved, owner=Region, spec=pg.col())
    monkeypatch.setitem(Region.__pg_columns__, "external_vendor_id", ext_col)
    pg.model.validate_schema_set([Region, Dormitory])

    # Repeating the same unreferenced *_id column across two permanent tables is rejected.
    ext_col_2 = pg.Col(
        name="external_vendor_id", resolved=str_resolved, owner=Dormitory, spec=pg.col()
    )
    monkeypatch.setitem(Dormitory.__pg_columns__, "external_vendor_id", ext_col_2)
    with pytest.raises(
        pg.SchemaLintError,
        match=r"Unreferenced `\*_id` column 'external_vendor_id' repeats across permanent tables",
    ):
        pg.model.validate_schema_set([Region, Dormitory])
    monkeypatch.undo()

    # Unreferenced *_id colliding with any permanent table PK (or TypeTable PK) is rejected
    # regardless of table registration order.
    unref_region_id = pg.Col(name="region_id", resolved=int_resolved, owner=Guest, spec=pg.col())
    monkeypatch.setitem(Guest.__pg_columns__, "region_id", unref_region_id)
    region_pk_match = (
        r"Guest\.region_id: unreferenced `\*_id` column matches primary key Region\.region_id"
    )
    with pytest.raises(pg.SchemaLintError, match=region_pk_match):
        pg.model.validate_schema_set([Region, Guest])
    with pytest.raises(pg.SchemaLintError, match=region_pk_match):
        pg.model.validate_schema_set([Guest, Region])
    monkeypatch.undo()

    unref_species_id = pg.Col(
        name="species_type_id", resolved=int4_resolved, owner=Region, spec=pg.col()
    )
    monkeypatch.setitem(Region.__pg_columns__, "species_type_id", unref_species_id)
    species_pk_match = (
        r"Region\.species_type_id: unreferenced `\*_id` column matches primary key "
        r"SpeciesType\.species_type_id"
    )
    with pytest.raises(pg.SchemaLintError, match=species_pk_match):
        pg.model.validate_schema_set([Region, SpeciesType])
    monkeypatch.undo()

    # Built-in pg.public_id() columns on multiple permanent tables are allowed.
    pub_col = pg.Col(name="public_id", resolved=uuid_resolved, owner=Region, spec=pg.public_id())
    monkeypatch.setitem(Region.__pg_columns__, "public_id", pub_col)
    pg.model.validate_schema_set([Guest, Region])
    monkeypatch.undo()

    # temp=True and read_only=True tables are exempt from unreferenced *_id collision/repeat checks.
    temp_region_id = pg.Col(
        name="region_id", resolved=int_resolved, owner=StageGuestFeed, spec=pg.col()
    )
    ro_region_id = pg.Col(
        name="region_id", resolved=int_resolved, owner=SecurityDeskLog, spec=pg.col()
    )
    monkeypatch.setitem(StageGuestFeed.__pg_columns__, "region_id", temp_region_id)
    monkeypatch.setitem(SecurityDeskLog.__pg_columns__, "region_id", ro_region_id)
    pg.model.validate_schema_set([Region, StageGuestFeed, SecurityDeskLog])


@pytest.mark.negative_guardrail
def test_generated_type_table_skips_auto_fk_and_rejects_virtual_constraints() -> None:
    class EntryType(pg.TypeTable, schema="app"):
        MESSAGE = 1
        COMMENT = 2

    class Entry(pg.Table, schema="app"):
        entry_id: pg.Col[int] = pg.pk()
        entry_type_id: pg.Col[EntryType] = pg.col()
        title: pg.Col[str] = pg.col()

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (pg.Unique(cls.entry_id, cls.entry_type_id),)

    class Message(pg.Table, schema="app"):
        message_id: pg.Col[int] = pg.pk()
        entry_id: pg.Col[int] = pg.col()
        entry_type_id: pg.Col[EntryType] = pg.generated(mode=pg.enums.GeneratedMode.STORED)
        body: pg.Col[str] = pg.col()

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

    # Generated TypeTable column skips auto single-column FK & constant B-tree index.
    assert Message.entry_type_id.fk is None
    assert len(Message.__pg_resolved_fks__) == 1
    assert Message.__pg_resolved_fks__[0].columns == ("entry_id", "entry_type_id")
    assert Message.__pg_resolved_fks__[0].ref_table == "entry"
    assert Message.__pg_resolved_indexes__ == ()

    # Unambiguous join: Entry -> Message -> EntryType compiles cleanly without JoinLintError.
    compiled = pg.compile(pg.select(Entry).left_join(Message).join(EntryType))
    assert "LEFT JOIN app.message" in compiled.sql
    assert "JOIN app.entry_type" in compiled.sql

    # Default VIRTUAL generated TypeTable column also skips auto FK without failing.
    class VirtualNote(pg.Table, schema="app"):
        virtual_note_id: pg.Col[int] = pg.pk()
        entry_type_id: pg.Col[EntryType] = pg.generated()

        @classmethod
        def __generated__(cls) -> tuple[pg.Generated, ...]:
            return (pg.Generated(cls.entry_type_id, pg.lit(EntryType.COMMENT)),)

    assert VirtualNote.entry_type_id.fk is None
    assert VirtualNote.__pg_resolved_fks__ == ()

    # PG 18 fail-fast lints: VIRTUAL generated columns cannot be targeted by constraints/indexes.
    with pytest.raises(pg.SchemaLintError, match=r"VIRTUAL.*GeneratedMode\.STORED"):

        class VirtualFkChild(pg.Table, schema="app"):
            virtual_fk_child_id: pg.Col[int] = pg.pk()
            entry_id: pg.Col[int] = pg.col()
            entry_type_id: pg.Col[EntryType] = pg.generated()

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (pg.Generated(cls.entry_type_id, pg.lit(EntryType.MESSAGE)),)

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (
                    pg.ForeignKey(
                        (cls.entry_id, cls.entry_type_id),
                        (Entry.entry_id, Entry.entry_type_id),
                        on_delete=pg.enums.OnDelete.CASCADE,
                    ),
                )

    with pytest.raises(pg.SchemaLintError, match=r"VIRTUAL.*GeneratedMode\.STORED"):

        class VirtualRefParentFk(pg.Table, schema="app"):
            virtual_ref_parent_fk_id: pg.Col[int] = pg.pk()
            entry_type_id: pg.Col[EntryType] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (
                    pg.ForeignKey(
                        (cls.entry_type_id,),
                        (VirtualNote.entry_type_id,),
                        on_delete=pg.enums.OnDelete.RESTRICT,
                    ),
                )

    with pytest.raises(pg.SchemaLintError, match=r"VIRTUAL.*GeneratedMode\.STORED"):

        class VirtualUniqueTable(pg.Table, schema="app"):
            virtual_unique_table_id: pg.Col[int] = pg.pk()
            a: pg.Col[int] = pg.col()
            v: pg.Col[int] = pg.generated()

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (pg.Generated(cls.v, cls.a + 1),)

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Unique(cls.v),)

    with pytest.raises(pg.SchemaLintError, match=r"VIRTUAL.*GeneratedMode\.STORED"):

        class VirtualIndexTable(pg.Table, schema="app"):
            virtual_index_table_id: pg.Col[int] = pg.pk()
            a: pg.Col[int] = pg.col()
            v: pg.Col[int] = pg.generated()

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (pg.Generated(cls.v, cls.a + 1),)

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Index(cls.v),)

    with pytest.raises(pg.SchemaLintError, match=r"VIRTUAL.*GeneratedMode\.STORED"):

        class VirtualExprIndexTable(pg.Table, schema="app"):
            virtual_expr_index_table_id: pg.Col[int] = pg.pk()
            raw: pg.Col[str] = pg.col()
            v: pg.Col[str] = pg.generated()

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (pg.Generated(cls.v, pg.func("lower", cls.raw, returns=str)),)

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Index(pg.func("lower", cls.v, returns=str)),)

    with pytest.raises(pg.SchemaLintError, match=r"VIRTUAL.*GeneratedMode\.STORED"):

        class VirtualInlineUniqueTable(pg.Table, schema="app"):
            virtual_inline_unique_table_id: pg.Col[int] = pg.pk()
            a: pg.Col[int] = pg.col()
            v: pg.Col[int] = dataclasses.replace(pg.generated(), unique=True)

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (pg.Generated(cls.v, cls.a + 1),)

    with pytest.raises(pg.SchemaLintError, match=r"VIRTUAL.*GeneratedMode\.STORED"):

        class VirtualInlineIndexTable(pg.Table, schema="app"):
            virtual_inline_index_table_id: pg.Col[int] = pg.pk()
            a: pg.Col[int] = pg.col()
            v: pg.Col[int] = dataclasses.replace(pg.generated(), index=True)

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (pg.Generated(cls.v, cls.a + 1),)

    with pytest.raises(pg.SchemaLintError, match=r"VIRTUAL.*GeneratedMode\.STORED"):

        class VirtualTemporalUniqueTable(pg.Table, schema="app"):
            virtual_temporal_unique_table_id: pg.Col[int] = pg.pk()
            k: pg.Col[int] = pg.generated()
            span: pg.Col[pg.Range[date]] = pg.col()

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (pg.Generated(cls.k, pg.lit(1)),)

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.TemporalUnique(cls.k, cls.span),)

    with pytest.raises(pg.SchemaLintError, match=r"VIRTUAL.*GeneratedMode\.STORED"):

        class VirtualExcludeTable(pg.Table, schema="app"):
            virtual_exclude_table_id: pg.Col[int] = pg.pk()
            k: pg.Col[int] = pg.generated()

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (pg.Generated(cls.k, pg.lit(1)),)

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Exclude((cls.k, "=")),)

    with pytest.raises(pg.SchemaLintError, match=r"VIRTUAL.*GeneratedMode\.STORED"):

        class VirtualPartialIndexPredTable(pg.Table, schema="app"):
            virtual_partial_index_pred_table_id: pg.Col[int] = pg.pk()
            a: pg.Col[int] = pg.col()
            v: pg.Col[int] = pg.generated()

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (pg.Generated(cls.v, cls.a + 1),)

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Index(cls.a, where=cls.v > 0),)

    with pytest.raises(pg.SchemaLintError, match=r"VIRTUAL.*GeneratedMode\.STORED"):

        class VirtualPartialIndexBareBoolTable(pg.Table, schema="app"):
            virtual_partial_index_bare_bool_table_id: pg.Col[int] = pg.pk()
            a: pg.Col[int] = pg.col()
            is_active: pg.Col[bool] = pg.generated()

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (pg.Generated(cls.is_active, cls.a > 0),)

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Index(cls.a, where=cls.is_active),)

    with pytest.raises(pg.SchemaLintError, match=r"VIRTUAL.*GeneratedMode\.STORED"):

        class VirtualPartialIndexCompoundTable(pg.Table, schema="app"):
            virtual_partial_index_compound_table_id: pg.Col[int] = pg.pk()
            a: pg.Col[int] = pg.col()
            v: pg.Col[int] = pg.generated()

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (pg.Generated(cls.v, cls.a * 2),)

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Index(cls.a, where=(cls.a > 0) & (cls.v < 100)),)

    with pytest.raises(pg.SchemaLintError, match=r"VIRTUAL.*GeneratedMode\.STORED"):

        class VirtualPartialExcludeTable(pg.Table, schema="app"):
            virtual_partial_exclude_table_id: pg.Col[int] = pg.pk()
            a: pg.Col[int] = pg.col()
            is_active: pg.Col[bool] = pg.generated()

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (pg.Generated(cls.is_active, cls.a > 0),)

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Exclude((cls.a, "="), where=cls.is_active),)

    # Positive case: STORED generated columns are allowed inside partial Index and Exclude `where=`.
    class StoredPartialPredTable(pg.Table, schema="app"):
        stored_partial_pred_table_id: pg.Col[int] = pg.pk()
        a: pg.Col[int] = pg.col()
        is_active: pg.Col[bool] = pg.generated(mode=pg.enums.GeneratedMode.STORED)

        @classmethod
        def __generated__(cls) -> tuple[pg.Generated, ...]:
            return (pg.Generated(cls.is_active, cls.a > 0),)

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.Index(cls.a, where=cls.is_active),
                pg.Exclude((cls.a, "="), where=cls.is_active),
            )

    assert len(StoredPartialPredTable.__pg_resolved_indexes__) == 1
    assert StoredPartialPredTable.__pg_resolved_indexes__[0].where_sql == "is_active"
    assert len(StoredPartialPredTable.__pg_resolved_excludes__) == 1
    assert StoredPartialPredTable.__pg_resolved_excludes__[0].where_sql == "is_active"
