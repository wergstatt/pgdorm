import dataclasses
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from enum import Enum, IntEnum
from typing import Annotated, Any, ClassVar
from uuid import UUID

import pytest
from pydantic import TypeAdapter

import pgdorm as pgd
from pgdorm.enums import GeneratedMode, OnCommit, OnDelete
from pgdorm.model import auto_ck_ident, resolve_pg_type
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
    BankTransfer,
    BookingChannelType,
    CardPayment,
    Code,
    DoorEvent,
    Guest,
    Payment,
    PaymentMethodType,
    Region,
    SecurityAlert,
    SecurityDeskLog,
    SpeciesType,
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
        pytest.param(EmptyEnum, pgd.errors.SchemaLintError, "at least one member", id="empty-enum"),
        pytest.param(StrEnum, pgd.errors.SchemaLintError, "uses string values", id="str-enum"),
        pytest.param(FloatEnum, TypeError, "Unsupported Enum", id="float-enum"),
        pytest.param(int | str, TypeError, "Unsupported union", id="multi-union"),
        pytest.param(
            pgd.types.Range[str], TypeError, "Unsupported PostgreSQL Range", id="range-str"
        ),
        pytest.param(object, TypeError, "Unsupported Python type", id="object"),
    ],
)
def test_invalid_column_annotations_rejected(
    bad_type: Any, exc_cls: type[Exception], match: str
) -> None:
    with pytest.raises(exc_cls, match=match):
        type(
            "BadColTable",
            (pgd.Table,),
            {
                "__annotations__": {"bad_col_table_id": pgd.Col[int], "bad": pgd.Col[bad_type]},
                "bad_col_table_id": pgd.pk(),
                "bad": pgd.col(),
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
    with pytest.raises(pgd.errors.SchemaLintError, match=match):
        types.new_class(cls_name, (pgd.TypeTable,), kw, lambda ns: ns.update(ns_vals))


def test_type_table_lint_errors() -> None:
    _assert_type_table_lint_error("at least one member", members={})
    _assert_type_table_lint_error("duplicate seeded code", code_fn=lambda _m: "same")
    _assert_type_table_lint_error("duplicate seeded code", codes={1: "dup", 2: "dup"})
    _assert_type_table_lint_error("empty/invalid code", code_fn=lambda _m: "")
    _assert_type_table_lint_error(
        "explicit `name=` table overrides are forbidden", name="custom_tt"
    )
    _assert_type_table_lint_error("subclasses IntEnum directly", enum=TaskKindType)
    _assert_type_table_lint_error("reserved for pgdorm", schema="_pgdm")
    _assert_type_table_lint_error(
        "cannot declare additional columns", annotations={"extra": pgd.Col[float]}
    )
    _assert_type_table_lint_error("collides with reserved attribute", members={"code": 1})
    with pytest.raises(pgd.errors.SchemaLintError, match="only valid on"):
        type("BadTbl", (pgd.Table,), {}, enum=TaskKindType)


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

    with pytest.raises(pgd.errors.SchemaLintError, match="concrete"):
        pgd.Registry(AbstractSchemaTypeBase)

    reg = pgd.Registry(InheritedLookupType, OverriddenLookupType, BareChildType)
    assert reg.tables == (InheritedLookupType, OverriddenLookupType, BareChildType)
    pgd.model.validate_schema_set(
        [AbstractSchemaTypeBase, AbstractUpperTypeBase, AbstractBareTypeBase, *reg.tables]
    )

    import types

    for match, base, ns, kw in (
        (
            "cannot define enum members",
            pgd.TypeTable,
            {"A": 1},
            {"schema": "core", "abstract": True},
        ),
        (
            "cannot specify `codes=`",
            pgd.TypeTable,
            {},
            {"schema": "core", "codes": {1: "a"}, "abstract": True},
        ),
        ("reserved for pgdorm", pgd.TypeTable, {}, {"schema": "_pgdm", "abstract": True}),
        (
            r"cannot declare additional columns.*@property.*code_fn=.*pg\.Table",
            pgd.TypeTable,
            {"__annotations__": {"extra": pgd.Col[str]}},
            {"schema": "core", "abstract": True},
        ),
        (r'explicit `schema="\.\.\."` is required', AbstractBareTypeBase, {"A": 1}, {}),
        ("must end with `Type`", AbstractSchemaTypeBase, {"A": 1}, {}),
    ):
        with pytest.raises(pgd.errors.SchemaLintError, match=match):
            types.new_class("BadAbsTt", (base,), kw, lambda d, ns=ns: d.update(ns))
    with pytest.raises(pgd.errors.SchemaLintError, match="at least one member"):
        types.new_class("EmptyChildType", (AbstractSchemaTypeBase,))


def _assert_disc_lint_error(
    match: str, ann: Any, target: Any, *, col_name: str | None = None
) -> None:
    cname = col_name or (target.name if hasattr(target, "name") else f"{target.__pg_table__}_id")
    with pytest.raises(pgd.errors.SchemaLintError, match=match):
        type(
            "BadDisc",
            (pgd.Table,),
            {
                "__annotations__": {"bad_disc_id": pgd.Col[int], cname: pgd.Col[ann]},
                "bad_disc_id": pgd.pk(),
                cname: pgd.discriminator(target),
            },
            schema="public",
        )


_RAW_STR_COL: Any = "kind"


_GUEST_ANY: Any = Guest


_PAYMENT_ANY: Any = Payment


_PATCH_REGION_ANY: Any = pgd.Patch(Region)


def test_discriminator_and_variant_lint_errors() -> None:
    with pytest.raises(pgd.errors.SchemaLintError, match="string discriminators are forbidden"):
        pgd.discriminator(_RAW_STR_COL)
    with pytest.raises(pgd.errors.SchemaLintError, match=r"belong to a pg\.TypeTable"):
        pgd.discriminator(Region.region_id)
    with pytest.raises(pgd.errors.SchemaLintError, match="primary key column"):
        pgd.discriminator(TaskKindType.code)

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
        pgd.types.Int2,
        BookingChannelType,
    )
    _assert_disc_lint_error(
        r"must be annotated with Col\[BookingChannelType\]",
        float,
        BookingChannelType,
    )
    with pytest.raises(pgd.errors.SchemaLintError, match="must be a member of"):
        type("BadVar", (Payment,), {}, variant=99)
    with pytest.raises(pgd.errors.SchemaLintError, match="discriminator"):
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
        shift_code: pgd.Col[Code] = pgd.col(default="DAY")

    class SubSecurityLog2(SubSecurityLog, abstract=True):
        pass

    class SchemaRuleSample(SubSecurityLog2, schema="public"):
        schema_rule_sample_id: pgd.Col[int] = pgd.pk()
        shift_code: pgd.Col[Code] = pgd.col(default="NIGHT")
        species_type_id: pgd.Col[SpeciesType | None] = pgd.col(default=None)
        primary_species_type_id: pgd.Col[SpeciesType] = pgd.col(default=SpeciesType.SAVANNA)
        stored_species_type_id: pgd.Col[SpeciesType] = pgd.generated(
            mode=pgd.enums.GeneratedMode.STORED
        )
        unbound: pgd.Col[UnboundCode] = pgd.col(default=UnboundCode.X)
        email: pgd.Col[Annotated[str, pgd.types.MaxLen(120)]] = pgd.col(unique=True)
        balance: pgd.Col[Annotated[Decimal, pgd.types.Numeric(10, 2)]] = pgd.col(
            default=Decimal("0.00")
        )
        ratio: pgd.Col[Annotated[Decimal, pgd.types.Numeric(6)]] = pgd.col(default=Decimal(1))
        fallback_schema_rule_sample_id: pgd.Col[int | None] = pgd.self_fk(
            target_col="schema_rule_sample_id",
            defer=pgd.enums.DeferMode.DEFERRED,
            default=None,
            on_delete=pgd.enums.OnDelete.NO_ACTION,
        )
        ext_distinct: pgd.Col[str | None] = pgd.col(
            unique=pgd.enums.UniqueNulls.DISTINCT, default=None
        )
        ext_nnd: pgd.Col[str | None] = pgd.col(
            unique=pgd.enums.UniqueNulls.NOT_DISTINCT, default=None
        )
        tenant_code: pgd.Col[str] = pgd.col(default="t1")
        rank: pgd.Col[int | None] = pgd.col(default=None)

        @classmethod
        def __generated__(cls) -> tuple[pgd.Generated, ...]:
            return (pgd.Generated(cls.stored_species_type_id, pgd.lit(SpeciesType.SAVANNA)),)

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (
                pgd.ForeignKey(
                    (cls.stored_species_type_id,),
                    (SpeciesType.pk,),
                    on_delete=pgd.enums.OnDelete.NO_ACTION,
                ),
                pgd.Unique(
                    cls.tenant_code, cls.ext_distinct, nulls=pgd.enums.UniqueNulls.NOT_DISTINCT
                ),
                pgd.Index(
                    cls.tenant_code,
                    cls.ext_distinct,
                    unique=pgd.enums.UniqueNulls.NOT_DISTINCT,
                ),
                pgd.Index(
                    cls.tenant_code,
                    cls.ext_nnd,
                    unique=True,
                    where=cls.ext_nnd.is_not_null(),
                ),
                pgd.Index(cls.tenant_code, pgd.Index.desc(cls.email)),
                pgd.Index(
                    pgd.Index.asc(cls.tenant_code, nulls_first=True),
                    pgd.Index.desc(cls.rank, nulls_last=True),
                ),
                pgd.Index(pgd.Index.asc(cls.tenant_code)),
                pgd.Index(pgd.Index.desc(cls.email, nulls_last=True)),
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

    # 2-4b. TypeTable FK name/type/duplicate lint errors
    for match, col_name, ann, spec, con in (
        (
            "must be named 'species_type_id'",
            "species_id",
            SpeciesType,
            pgd.fk(SpeciesType, on_delete=OnDelete.NO_ACTION),
            None,
        ),
        ("must be named 'species_type_id'", "species", SpeciesType, pgd.col(), None),
        (
            r"must be annotated with Col\[SpeciesType\]",
            "species_type_id",
            pgd.types.Int4,
            pgd.fk(SpeciesType, on_delete=OnDelete.NO_ACTION),
            None,
        ),
        (
            "must be named 'species_type_id'",
            "species_id",
            pgd.types.Int4,
            pgd.col(),
            lambda c: (
                pgd.ForeignKey((c.species_id,), (SpeciesType.pk,), on_delete=OnDelete.NO_ACTION),
            ),
        ),
        (
            r"must be annotated with Col\[SpeciesType\]",
            "species_type_id",
            pgd.types.Int4,
            pgd.col(),
            lambda c: (
                pgd.ForeignKey(
                    (c.species_type_id,), (SpeciesType.pk,), on_delete=OnDelete.NO_ACTION
                ),
            ),
        ),
        (
            "Duplicate constraint name",
            "species_type_id",
            SpeciesType,
            pgd.col(),
            lambda c: (
                pgd.ForeignKey(
                    (c.species_type_id,), (SpeciesType.pk,), on_delete=OnDelete.RESTRICT
                ),
            ),
        ),
    ):
        ns_tt: dict[str, Any] = {
            "__annotations__": {"bad_tt_fk_id": pgd.Col[int], col_name: pgd.Col[ann]},
            "bad_tt_fk_id": pgd.pk(),
            col_name: spec,
        }
        if con is not None:
            ns_tt["__constraints__"] = classmethod(con)
        with pytest.raises(pgd.errors.SchemaLintError, match=match):
            type("BadTtFk", (pgd.Table,), ns_tt, schema="public")

    # 5. Runtime DML on TypeTable is forbidden.
    tt_any: Any = SpeciesType
    with pytest.raises(pgd.errors.UnsafeDmlError, match="read-only TypeTable"):
        pgd.insert(tt_any)
    with pytest.raises(pgd.errors.UnsafeDmlError, match="read-only TypeTable"):
        pgd.update(tt_any)
    with pytest.raises(pgd.errors.UnsafeDmlError, match="read-only TypeTable"):
        pgd.delete(tt_any)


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
        (
            lambda: _GUEST_ANY(email="a@h", first_name="A", last_name="B", full_name="X"),
            ValueError,
            "generated column",
        ),
        (
            lambda: _PAYMENT_ANY(payment_method_type_id=PaymentMethodType.CARD),
            TypeError,
            "missing required argument",
        ),
        (lambda: Payment.alias(""), ValueError, "non-empty string"),
        (
            lambda: pgd.Create(SecurityDeskLog, logged_by="x", shift_code="S1"),
            TypeError,
            "abstract mixin",
        ),
        (lambda: pgd.Patch(SecurityDeskLog), TypeError, "abstract mixin"),
        (
            lambda: pgd.Create(Region, code="EU", name="Europe").nonexistent_field,
            AttributeError,
            "nonexistent_field",
        ),
        (lambda: pgd.Create(Region, code="EU", name="Europe", bogus=1), AttributeError, "bogus"),
        (lambda: pgd.Create(Region, code="EU", name=None), TypeError, "NOT NULL"),
        (lambda: pgd.Create(Region, code="EU").to_model(), TypeError, "missing required"),
        (lambda: pgd.Patch(Region).nonexistent_field, AttributeError, "nonexistent_field"),
        (lambda: pgd.Patch(Region, bogus=1), AttributeError, "bogus"),
        (lambda: pgd.Patch(Region).set(Payment.booking_id, 1), TypeError, "does not belong to"),
        (lambda: _PATCH_REGION_ANY.set(Region.name, None), TypeError, "NOT NULL"),
        (lambda: TypeAdapter(pgd.Create), TypeError, r"Create\[T\]"),
        (lambda: TypeAdapter(pgd.Patch), TypeError, r"Patch\[T\]"),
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

    assert resolve_pg_type(pgd.Col[UuidColEnum], col_origin=pgd.Col).pg_type == "uuid"
    guest_dto = pgd.Create(Guest, email="a@herd.org", first_name="Ada", last_name="Herd").to_dict()
    assert "guest_id" not in guest_dto
    assert "public_id" not in guest_dto
    assert pgd.Patch(Region, name=pgd.UNSET).dirty_mask == 0
    assert pgd.Patch(Payment, amount=Decimal("10.00")).to_dict() == {"amount": Decimal("10.00")}
    assert (
        "card_last4"
        in pgd.Create(
            CardPayment, booking_id=1, amount=Decimal("5.00"), card_last4="4242"
        ).to_dict()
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
    assert "SELECT" in pgd.compile(pgd.select(SpeciesType).order_by(SpeciesType.pk.asc())).sql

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


@pytest.mark.negative_guardrail
def test_failed_sti_variant_does_not_leak_onto_parent_and_allows_repeat_calls() -> None:
    from datetime import date

    class StiLeakKindType(pgd.TypeTable, schema="public"):
        ALPHA = 1
        BETA = 2

    class StiLeakRoot(pgd.Table, schema="public"):
        sti_leak_root_id: pgd.Col[int] = pgd.pk()
        sti_leak_kind_type_id: pgd.Col[StiLeakKindType] = pgd.discriminator(StiLeakKindType)

    base_cols = tuple(StiLeakRoot.__pg_column_order__)

    # Repeating failed variant definitions (Exclude, RLS, TemporalUnique, bad default_filter)
    # in one process must never leak variant registrations or columns onto the STI root.
    for _ in range(2):
        with pytest.raises(
            pgd.errors.SchemaLintError, match=r"STI variant .* cannot declare Exclude"
        ):

            class BadStiExclude(StiLeakRoot, variant=StiLeakKindType.ALPHA):
                span: pgd.Col[pgd.types.Range[date]] = pgd.col()

                @classmethod
                def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                    return (pgd.Exclude((cls.span, "&&")),)

        with pytest.raises(pgd.errors.SchemaLintError, match=r"STI variant .* cannot enable RLS"):

            class BadStiRls(StiLeakRoot, variant=StiLeakKindType.ALPHA, rls=True):
                extra_note: pgd.Col[str] = pgd.col()

        with pytest.raises(pgd.errors.SchemaLintError, match=r"__default_filter__ must return"):

            class BadStiFilter(StiLeakRoot, variant=StiLeakKindType.ALPHA):
                extra_flag: pgd.Col[str] = pgd.col()

                @classmethod
                def __default_filter__(cls) -> Any:
                    return 123

    assert StiLeakRoot.__pg_variants__ == {}
    assert StiLeakRoot.__pg_variant_own_cols__ == {}
    assert StiLeakRoot.__pg_variant_required_cols__ == {}
    assert StiLeakRoot.__pg_column_order__ == base_cols
    for leaked in ("span", "extra_note", "extra_flag"):
        assert leaked not in StiLeakRoot.__pg_columns__
        assert not hasattr(StiLeakRoot, f"_col_{leaked}")

    # A valid variant for the same enum member can still register cleanly afterward.
    class ValidStiAlpha(StiLeakRoot, variant=StiLeakKindType.ALPHA):
        valid_note: pgd.Col[str] = pgd.col()

    assert StiLeakRoot.__pg_variants__[StiLeakKindType.ALPHA] is ValidStiAlpha
    assert StiLeakRoot.__pg_variant_own_cols__[StiLeakKindType.ALPHA] == ("valid_note",)
    assert "valid_note" in StiLeakRoot.__pg_columns__


def test_sti_variant_checks_exact_sql_and_names() -> None:
    expected_sqls = (
        '"payment_method_type_id" <> 1 OR '
        '("card_last4" IS NOT NULL AND "iban" IS NULL AND "voucher_code" IS NULL)',
        '"payment_method_type_id" <> 2 OR '
        '("iban" IS NOT NULL AND "card_last4" IS NULL AND "voucher_code" IS NULL)',
        '"payment_method_type_id" <> 3 OR '
        '("voucher_code" IS NOT NULL AND "card_last4" IS NULL AND "iban" IS NULL)',
        '"payment_method_type_id" IN (1, 2, 3)',
    )
    checks = Payment._to_ir_spec().checks
    assert tuple((ck.name, ck.expr_sql) for ck in checks) == tuple(
        (auto_ck_ident("payment", sql), sql) for sql in expected_sqls
    )


@pytest.mark.negative_guardrail
def test_runtime_pk_identity_auto_fk_and_partitioned_pk_invariants() -> None:
    # Runtime _maybe_default_pk_identity + _maybe_auto_type_table_fk across table modes
    class RuntimePkFkTable(pgd.Table, schema="public"):
        runtime_pk_fk_table_id: pgd.Col[int] = dataclasses.replace(pgd.pk(), identity=False)
        species_type_id: pgd.Col[SpeciesType] = pgd.col()
        alt_species_type_id: pgd.Col[SpeciesType] = pgd.fk(SpeciesType, on_delete=OnDelete.CASCADE)
        stored_species_type_id: pgd.Col[SpeciesType] = pgd.generated(mode=GeneratedMode.STORED)

        @classmethod
        def __generated__(cls) -> tuple[pgd.Generated, ...]:
            return (pgd.Generated(cls.stored_species_type_id, pgd.lit(SpeciesType.SAVANNA)),)

    assert RuntimePkFkTable.runtime_pk_fk_table_id.identity is True
    assert RuntimePkFkTable.species_type_id.fk is not None
    assert RuntimePkFkTable.species_type_id.fk.on_delete is OnDelete.RESTRICT
    assert RuntimePkFkTable.species_type_id.fk.ref_schema == "core"
    assert RuntimePkFkTable.species_type_id.fk.ref_table == "species_type"
    assert RuntimePkFkTable.species_type_id.fk.ref_column == "species_type_id"
    assert RuntimePkFkTable.alt_species_type_id.fk is not None
    assert RuntimePkFkTable.alt_species_type_id.fk.on_delete is OnDelete.CASCADE
    assert RuntimePkFkTable.stored_species_type_id.fk is None

    class RuntimeTempSkip(pgd.Table, temp=OnCommit.DROP):
        runtime_temp_skip_id: pgd.Col[int] = dataclasses.replace(pgd.pk(), identity=False)
        species_type_id: pgd.Col[SpeciesType] = pgd.col()

    assert RuntimeTempSkip.runtime_temp_skip_id.identity is True
    assert RuntimeTempSkip.species_type_id.fk is None

    class RuntimeTempStrPk(pgd.Table, temp=OnCommit.DROP):
        code: pgd.Col[str] = pgd.pk()
        label: pgd.Col[str] = pgd.col()

    assert RuntimeTempStrPk.code.identity is False
    assert RuntimeTempStrPk.code.server_managed is False
    with pytest.raises(TypeError, match="missing required argument 'code'"):
        RuntimeTempStrPk(label="a")

    class RuntimeTempCompPk(pgd.Table, temp=OnCommit.DROP):
        a: pgd.Col[int] = pgd.pk()
        b: pgd.Col[int] = pgd.pk()
        label: pgd.Col[str] = pgd.col()

    assert RuntimeTempCompPk.a.identity is False
    assert RuntimeTempCompPk.a.server_managed is False
    assert RuntimeTempCompPk.b.identity is False
    assert RuntimeTempCompPk.b.server_managed is False
    with pytest.raises(TypeError, match="missing required argument 'a'"):
        RuntimeTempCompPk(b=2, label="x")

    class RuntimePartOk(pgd.Table, schema="public"):
        runtime_part_ok_id: pgd.Col[int] = pgd.pk()
        bucket: pgd.Col[int] = pgd.partition_key()

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (pgd.PartitionBy.range(cls.bucket),)

    assert RuntimePartOk.runtime_part_ok_id.identity is True
    assert RuntimePartOk.bucket.identity is False

    # _validate_own_bigint_identity_pk: int4 with identity=True fails; int8 without identity fails
    with pytest.raises(pgd.errors.SchemaLintError, match="BIGINT GENERATED BY DEFAULT AS IDENTITY"):

        class Int4IdentityPk(pgd.Table, schema="public"):
            int4_identity_pk_id: pgd.Col[pgd.types.Int4] = dataclasses.replace(
                pgd.pk(), identity=True
            )

    with pytest.raises(pgd.errors.SchemaLintError, match="BIGINT GENERATED BY DEFAULT AS IDENTITY"):

        class PartNonBigintPk(pgd.Table, schema="public"):
            part_non_bigint_pk_id: pgd.Col[pgd.types.Int4] = pgd.pk()
            bucket: pgd.Col[int] = pgd.partition_key()

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (pgd.PartitionBy.range(cls.bucket),)

    with pytest.raises(pgd.errors.SchemaLintError, match="must declare primary key"):

        class PartMissingKeyInPk(pgd.Table, schema="public"):
            part_missing_key_in_pk_id: pgd.Col[int] = pgd.pk()
            bucket: pgd.Col[int] = pgd.col()

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (pgd.PartitionBy.range(cls.bucket),)


@pytest.mark.negative_guardrail
def test_sti_inherited_constraints_dedup_and_variant_hook_guardrails() -> None:
    from tests.test_support.model_schema_fixtures import (
        StiKindType,
        StiRootFive,
        StiRootOne,
    )

    # 1 variant vs 5 variants on identical roots yield identical unique & index counts
    assert len(StiRootOne.__pg_resolved_uniques__) == 1
    assert len(StiRootFive.__pg_resolved_uniques__) == 1
    assert [u.columns for u in StiRootOne.__pg_resolved_uniques__] == [("code",)]
    assert [u.columns for u in StiRootFive.__pg_resolved_uniques__] == [("code",)]
    assert [ix.columns for ix in StiRootOne.__pg_resolved_indexes__] == [
        ("rank",),
        ("sti_kind_type_id",),
    ]
    assert [ix.columns for ix in StiRootFive.__pg_resolved_indexes__] == [
        ("rank",),
        ("sti_kind_type_id",),
    ]
    # Root check + StiFiveV2 extra_val check + StiFiveV3 variant-mixin check (zero duplicates)
    five_checks = [ck.expr_sql for ck in StiRootFive.__pg_resolved_checks__]
    assert len(five_checks) == 3
    assert any("extra_val > 0" in sql for sql in five_checks)
    assert any("mixin_score >= 0" in sql for sql in five_checks)

    # Variant returning Policy from __constraints__ raises SchemaLintError
    with pytest.raises(pgd.errors.SchemaLintError, match=r"Policy.*cannot be returned"):

        class BadVariantPolicyConstraint(StiRootOne, variant=StiKindType.K2):
            @classmethod
            def __constraints__(cls) -> tuple[object, ...]:  # ty: ignore[incompatible-method-override]
                return (pgd.Policy("p", using=cls.rank >= 0),)

    # Variant declaring __policies__ directly raises SchemaLintError
    with pytest.raises(pgd.errors.SchemaLintError, match=r"cannot define `__policies__`"):

        class BadVariantPoliciesHook(StiRootOne, variant=StiKindType.K3):
            @classmethod
            def __policies__(cls) -> tuple[pgd.Policy, ...]:
                return (pgd.Policy("p", using=cls.rank >= 0),)

    # Variant declaring __generated__ directly raises SchemaLintError
    with pytest.raises(pgd.errors.SchemaLintError, match=r"cannot define `__generated__`"):

        class BadVariantGeneratedHook(StiRootOne, variant=StiKindType.K4):
            @classmethod
            def __generated__(cls) -> tuple[pgd.Generated, ...]:
                return ()

    # Variant inheriting __policies__ from a variant-only mixin also raises SchemaLintError
    class BadPolicyVariantMixin(pgd.Table, abstract=True):
        @classmethod
        def __policies__(cls) -> tuple[pgd.Policy, ...]:
            return ()

    with pytest.raises(pgd.errors.SchemaLintError, match=r"cannot define `__policies__`"):

        class BadVariantMixinPolicies(StiRootOne, BadPolicyVariantMixin, variant=StiKindType.K5):
            pass
