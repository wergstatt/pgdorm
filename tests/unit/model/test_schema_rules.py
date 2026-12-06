import dataclasses
from collections.abc import Callable
from datetime import datetime
from enum import Enum, IntEnum
from typing import Annotated, Any, ClassVar, cast
from uuid import UUID

import pytest
from pydantic import TypeAdapter

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm import typing as pgt
from tests.test_support.dorm import Region


class EmptyEnum(Enum):
    pass


class StrEnum(Enum):
    A = "a"


class FloatEnum(Enum):
    A = 1.5


class GoodType(pg.TypeTable, schema="public"):
    A = 1
    B = 2


Kind = GoodType


class IntKindType(pg.TypeTable, schema="public"):
    X = 1


OtherKind = IntKindType


class MultiKindType(pg.TypeTable, schema="public"):
    A = 1
    B = 2
    C = 3


class Plain(pg.Table, schema="public"):
    _meta_tag: ClassVar[str] = "plain"
    plain_id: pg.Col[int] = pg.pk()
    label: pg.Col[str] = pg.col()


class GoodSti(pg.Table, schema="public"):
    good_sti_id: pg.Col[int] = pg.pk(default=pg.identity())
    good_type_id: pg.Col[GoodType] = pg.discriminator(GoodType)
    amount: pg.Col[int] = pg.col()
    doubled: pg.Col[int] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)

    @classmethod
    def __generated__(cls) -> tuple[pg.Generated, ...]:
        return (pg.Generated(cls.doubled, cls.amount * 2),)


class MultiSti(pg.Table, schema="public"):
    multi_sti_id: pg.Col[int] = pg.pk(default=pg.identity())
    multi_kind_type_id: pg.Col[MultiKindType] = pg.discriminator(MultiKindType)
    note: pg.Col[Annotated[str, "arbitrary_meta"]] = pg.col()


class MultiVarA(MultiSti, variant=MultiKindType.A):
    extra: pg.Col[str | None] = pg.col(default=None)


class MultiVarB(MultiSti, variant=MultiKindType.B):
    note: pg.Col[str] = pg.col()
    extra: pg.Col[str | None] = pg.col(default=None)


class MultiVarC(MultiSti, variant=MultiKindType.C):
    other: pg.Col[str | None] = pg.col(default=None)


class CompositePkParent(pg.Table, temp=True):
    a_id: pg.Col[int] = pg.col()
    b_id: pg.Col[int] = pg.col()

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.PrimaryKey(cls.a_id, cls.b_id),)


class AbsMixin(pg.Table, abstract=True):
    tag: pg.Col[str] = pg.col()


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


def _decl_type_table(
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
    types.new_class(cls_name, (pg.TypeTable,), kw, lambda ns: ns.update(ns_vals))


@pytest.mark.parametrize(
    ("decl", "match"),
    [
        pytest.param(
            lambda: _decl_type_table(members={}),
            "at least one member",
            id="empty-enum",
        ),
        pytest.param(
            lambda: _decl_type_table(code_fn=lambda _m: "same"),
            "duplicate seeded code",
            id="dup-code",
        ),
        pytest.param(
            lambda: _decl_type_table(code_fn=lambda _m: ""),
            "empty/invalid code",
            id="empty-code",
        ),
        pytest.param(
            lambda: _decl_type_table(name="custom_tt"),
            "explicit `name=` table overrides are forbidden",
            id="name-override",
        ),
        pytest.param(
            lambda: _decl_type_table(enum=GoodType),
            "subclasses IntEnum directly",
            id="legacy-enum-kw",
        ),
        pytest.param(
            lambda: _decl_type_table(schema="_pgdorm"),
            "reserved for pgdorm",
            id="reserved-schema",
        ),
        pytest.param(
            lambda: _decl_type_table(annotations={"extra": pg.Col[float]}),
            "cannot declare additional columns",
            id="extra-columns",
        ),
        pytest.param(
            lambda: _decl_type_table(members={"code": 1}),
            "collides with reserved attribute",
            id="reserved-member",
        ),
        pytest.param(
            lambda: type("BadTbl", (pg.Table,), {}, enum=GoodType),
            "only valid on",
            id="non-type-table-enum",
        ),
    ],
)
def test_type_table_lint_errors(decl: Callable[[], None], match: str) -> None:
    with pytest.raises(pg.SchemaLintError, match=match):
        decl()


def _decl_disc_table(ann: Any, target: Any, *, col_name: str | None = None) -> None:
    cname = col_name or (target.name if hasattr(target, "name") else f"{target.__pg_table__}_id")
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
_GOOD_STI_ANY: Any = GoodSti
_PATCH_PLAIN_ANY: Any = pg.Patch(Plain)


@pytest.mark.parametrize(
    ("decl", "match"),
    [
        pytest.param(
            lambda: pg.discriminator(_RAW_STR_COL),
            "string discriminators are forbidden",
            id="raw-str",
        ),
        pytest.param(
            lambda: pg.discriminator(Plain.plain_id),
            r"belong to a pg\.TypeTable",
            id="non-type-table",
        ),
        pytest.param(
            lambda: pg.discriminator(GoodType.code), "primary key column", id="non-pk-col"
        ),
        pytest.param(
            lambda: _decl_disc_table(GoodType | None, GoodType),
            "cannot be nullable",
            id="nullable-disc",
        ),
        pytest.param(
            lambda: _decl_disc_table(str, GoodType),
            "cannot be a string type",
            id="str-disc",
        ),
        pytest.param(
            lambda: _decl_disc_table(IntKindType, IntKindType, col_name="disc_id"),
            "must be named 'int_kind_type_id'",
            id="wrong-disc-name",
        ),
        pytest.param(
            lambda: _decl_disc_table(MultiKindType, IntKindType),
            r"must be annotated with Col\[IntKindType\]",
            id="wrong-enum",
        ),
        pytest.param(
            lambda: _decl_disc_table(pg.Int2, IntKindType),
            r"must be annotated with Col\[IntKindType\]",
            id="wrong-width",
        ),
        pytest.param(
            lambda: _decl_disc_table(float, IntKindType),
            r"must be annotated with Col\[IntKindType\]",
            id="wrong-scalar",
        ),
        pytest.param(
            lambda: type("BadVar", (GoodSti,), {}, variant=99),
            "must be a member of",
            id="invalid-variant",
        ),
        pytest.param(
            lambda: type("BadSti", (Plain,), {}, variant=OtherKind.X),
            "discriminator",
            id="no-parent-disc",
        ),
    ],
)
def test_discriminator_and_variant_lint_errors(decl: Callable[[], Any], match: str) -> None:
    with pytest.raises(pg.SchemaLintError, match=match):
        decl()


def test_type_table_fk_forced_name_enum_and_auto_fk_sugar() -> None:
    class StatusCodeType(pg.TypeTable, codes={2: "done"}, schema="public"):
        OPEN = 1
        CLOSED = 2

    class UnboundCode(IntEnum):
        X = 1

    assert StatusCodeType.OPEN.pk is StatusCodeType.OPEN
    assert StatusCodeType.OPEN.code == "open"
    assert StatusCodeType.CLOSED.code == "done"
    assert StatusCodeType.__constraints__() == ()
    assert StatusCodeType.__generated__() == ()
    aliased = StatusCodeType.alias("st")
    assert aliased.pk.table_alias == "st"
    assert aliased.code.table_alias == "st"
    with pytest.raises(ValueError, match="non-empty"):
        StatusCodeType.alias("")

    # 1. Auto-FK sugar wires FK automatically for bare Col[TypeTable], default=, and nullable.
    class TicketAuto(pg.Table, schema="public"):
        ticket_auto_id: pg.Col[int] = pg.pk(default=pg.identity())
        status_code_type_id: pg.Col[StatusCodeType]
        unbound: pg.Col[UnboundCode] = pg.col(default=UnboundCode.X)

    assert TicketAuto.__pg_columns__["status_code_type_id"].fk is not None
    assert TicketAuto.__pg_columns__["status_code_type_id"].fk.ref_table == "status_code_type"
    assert TicketAuto.__pg_columns__["unbound"].fk is None

    class TicketNullableAuto(pg.Table, schema="public"):
        ticket_nullable_auto_id: pg.Col[int] = pg.pk(default=pg.identity())
        status_code_type_id: pg.Col[StatusCodeType | None] = pg.col(default=None)

    assert TicketNullableAuto.__pg_columns__["status_code_type_id"].fk is not None

    # 2. Wrong column name rejected for both explicit pg.fk(...) and auto-FK sugar.
    with pytest.raises(pg.SchemaLintError, match="must be named 'status_code_type_id'"):

        class BadFkName(pg.Table, schema="public"):
            bad_fk_name_id: pg.Col[int] = pg.pk()
            status_id: pg.Col[StatusCodeType] = pg.fk(
                StatusCodeType, on_delete=pg.enums.OnDelete.NO_ACTION
            )

    with pytest.raises(pg.SchemaLintError, match="must be named 'status_code_type_id'"):

        class BadAutoName(pg.Table, schema="public"):
            bad_auto_name_id: pg.Col[int] = pg.pk()
            status: pg.Col[StatusCodeType]

    # 3. Raw integer annotation rejected on TypeTable FK.
    with pytest.raises(pg.SchemaLintError, match=r"must be annotated with Col\[StatusCodeType\]"):

        class BadRawInt(pg.Table, schema="public"):
            bad_raw_int_id: pg.Col[int] = pg.pk()
            status_code_type_id: pg.Col[pg.Int4] = pg.fk(
                StatusCodeType, on_delete=pg.enums.OnDelete.NO_ACTION
            )

    # 4. Table-level pg.ForeignKey targeting a TypeTable enforces exact name and Enum type.
    with pytest.raises(pg.SchemaLintError, match="must be named 'status_code_type_id'"):

        class BadTableFkName(pg.Table, schema="public"):
            bad_table_fk_name_id: pg.Col[int] = pg.pk()
            status_id: pg.Col[pg.Int4] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (
                    pg.ForeignKey(
                        (cls.status_id,),
                        (StatusCodeType.pk,),
                        on_delete=pg.enums.OnDelete.NO_ACTION,
                    ),
                )

    with pytest.raises(pg.SchemaLintError, match=r"must be annotated with Col\[StatusCodeType\]"):

        class BadTableFkCol(pg.Table, schema="public"):
            bad_table_fk_col_id: pg.Col[int] = pg.pk()
            status_code_type_id: pg.Col[pg.Int4] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (
                    pg.ForeignKey(
                        (cls.status_code_type_id,),
                        (StatusCodeType.pk,),
                        on_delete=pg.enums.OnDelete.NO_ACTION,
                    ),
                )

    # 5. Runtime DML on TypeTable is forbidden.
    tt_any: Any = StatusCodeType
    with pytest.raises(pg.UnsafeDmlError, match="read-only TypeTable"):
        pg.insert(tt_any)
    with pytest.raises(pg.UnsafeDmlError, match="read-only TypeTable"):
        pg.update(tt_any)
    with pytest.raises(pg.UnsafeDmlError, match="read-only TypeTable"):
        pg.delete(tt_any)

    class GoodTableFk(pg.Table, schema="public"):
        good_table_fk_id: pg.Col[int] = pg.pk()
        status_code_type_id: pg.Col[StatusCodeType] = pg.col()

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.ForeignKey(
                    (cls.status_code_type_id,),
                    (StatusCodeType.pk,),
                    on_delete=pg.enums.OnDelete.NO_ACTION,
                ),
            )

    assert len(GoodTableFk.__pg_resolved_fks__) == 2  # auto-FK + explicit ForeignKey


@pytest.mark.parametrize(
    ("decl", "exc_cls", "match"),
    [
        pytest.param(
            lambda: type("BadCtiRoot", (pg.Table,), {}, joined=True),
            pg.SchemaLintError,
            "must subclass a concrete Table",
            id="cti-no-parent",
        ),
        pytest.param(
            lambda: type("BadCtiFromSti", (MultiVarA,), {}, joined=True),
            pg.SchemaLintError,
            "cannot inherit from STI variant",
            id="cti-from-sti",
        ),
        pytest.param(
            lambda: type("BadCtiComp", (CompositePkParent,), {}, joined=True),
            pg.SchemaLintError,
            "single-column primary key",
            id="cti-composite-pk",
        ),
        pytest.param(
            lambda: type(
                "BadCtiPk",
                (Plain,),
                {"__annotations__": {"extra_id": pg.Col[int]}, "extra_id": pg.pk()},
                joined=True,
            ),
            pg.SchemaLintError,
            "cannot declare another PK",
            id="cti-own-pk",
        ),
        pytest.param(
            lambda: type(
                "BadFkEmpty",
                (pg.Table,),
                {
                    "__annotations__": {"bad_fk_empty_id": pg.Col[int]},
                    "bad_fk_empty_id": pg.pk(),
                    "__constraints__": classmethod(
                        lambda cls: (
                            pg.ForeignKey(
                                local_refs=(cls.bad_fk_empty_id,),
                                ref_cols=(),
                                on_delete=pg.enums.OnDelete.NO_ACTION,
                            ),
                        )
                    ),
                },
                schema="public",
            ),
            ValueError,
            "referenced columns",
            id="fk-empty-refs",
        ),
        pytest.param(
            lambda: type(
                "BadFkLen",
                (pg.Table,),
                {
                    "__annotations__": {"bad_fk_len_id": pg.Col[int], "a": pg.Col[int]},
                    "bad_fk_len_id": pg.pk(),
                    "a": pg.col(),
                    "__constraints__": classmethod(
                        lambda cls: (
                            pg.ForeignKey(
                                local_refs=(cls.bad_fk_len_id, cls.a),
                                ref_cols=(Plain.plain_id,),
                                on_delete=pg.enums.OnDelete.NO_ACTION,
                            ),
                        )
                    ),
                },
                schema="public",
            ),
            ValueError,
            "matching non-empty",
            id="fk-count-mismatch",
        ),
    ],
)
def test_cti_and_constraint_lint_errors(
    decl: Callable[[], Any], exc_cls: type[Exception], match: str
) -> None:
    with pytest.raises(exc_cls, match=match):
        decl()


def test_sti_multi_empty_variant_cti_defaults_and_table_pk_refs() -> None:
    assert MultiVarA(note="a").multi_kind_type_id is MultiKindType.A
    assert MultiVarB(note="b").multi_kind_type_id is MultiKindType.B
    multi_sti_snap = pgm.snapshot_from_tables(MultiKindType, MultiSti, MultiVarA, schema="public")
    assert multi_sti_snap.tables["multi_sti"].checks

    class EmptySti(pg.Table, schema="public"):
        empty_sti_id: pg.Col[int] = pg.pk(default=pg.identity())
        int_kind_type_id: pg.Col[IntKindType] = pg.discriminator(IntKindType)

    class EmptyVar(EmptySti, variant=IntKindType.X):
        pass

    assert EmptyVar().int_kind_type_id is IntKindType.X
    assert (
        pgm.snapshot_from_tables(IntKindType, EmptySti, schema="public").tables["empty_sti"].checks
    )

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
    assert CompositePkParent.a_id.primary_key
    assert CompositePkParent.b_id.primary_key

    plain_five: Any = 5

    class GoodCti(Plain, joined=True):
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
            lambda: _GOOD_STI_ANY(good_type_id=Kind.A, amount=5, doubled=10),
            ValueError,
            "generated column",
            id="assign-generated",
        ),
        pytest.param(
            lambda: _GOOD_STI_ANY(good_type_id=Kind.A),
            TypeError,
            "missing required argument",
            id="missing-required",
        ),
        pytest.param(
            lambda: GoodSti.alias(""),
            ValueError,
            "non-empty string",
            id="empty-alias",
        ),
        pytest.param(
            lambda: pg.Create(AbsMixin, tag="x"),
            TypeError,
            "abstract mixin",
            id="create-abstract",
        ),
        pytest.param(
            lambda: pg.Patch(AbsMixin),
            TypeError,
            "abstract mixin",
            id="patch-abstract",
        ),
        pytest.param(
            lambda: pg.Create(Plain, plain_id=1, label="hi").nonexistent_field,
            AttributeError,
            "nonexistent_field",
            id="create-bad-getattr",
        ),
        pytest.param(
            lambda: pg.Create(Plain, plain_id=1, label="hi", bogus=1),
            AttributeError,
            "bogus",
            id="create-unknown-kwarg",
        ),
        pytest.param(
            lambda: pg.Create(Plain, plain_id=1, label=None),
            TypeError,
            "NOT NULL",
            id="create-null-for-not-null",
        ),
        pytest.param(
            lambda: pg.Create(Plain, plain_id=1).to_model(),
            TypeError,
            "missing required",
            id="create-missing-required",
        ),
        pytest.param(
            lambda: pg.Patch(Plain).nonexistent_field,
            AttributeError,
            "nonexistent_field",
            id="patch-bad-getattr",
        ),
        pytest.param(
            lambda: pg.Patch(Plain, bogus=1),
            AttributeError,
            "bogus",
            id="patch-unknown-kwarg",
        ),
        pytest.param(
            lambda: pg.Patch(Plain).set(GoodSti.amount, 1),
            TypeError,
            "does not belong to",
            id="patch-wrong-table-col",
        ),
        pytest.param(
            lambda: _PATCH_PLAIN_ANY.set(Plain.label, None),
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
    class UuidPkModel(pg.Table, schema="public"):
        uuid_pk_model_id: pg.Col[UUID] = pg.pk(default=pg.uuidv7(client_generated=True))
        title: pg.Col[str] = pg.col()

    assert "uuid_pk_model_id" not in pg.Create(UuidPkModel, title="ok").to_dict()
    assert pg.Patch(Plain, label=pg.UNSET).dirty_mask == 0
    assert pg.Patch(MultiSti, note="ok").to_values() == {"note": "ok"}
    assert "note" in pg.Create(MultiVarA, note="hi").to_dict()

    inst_sti = TypeAdapter(MultiSti).validate_python(
        {
            "multi_sti_id": 1,
            "multi_kind_type_id": MultiKindType.A,
            "note": "n",
            "extra": "e",
            "other": None,
        }
    )
    assert isinstance(inst_sti, MultiVarA)
    assert isinstance(MultiVarC(note="x"), MultiVarC)
    assert "SELECT" in pg.compile(pg.select(GoodType).order_by(GoodType.pk.asc())).sql

    class UuidColEnum(Enum):
        U1 = UUID("00000000-0000-0000-0000-000000000001")

    class UuidColHolder(pg.Table, schema="public"):
        uuid_col_holder_id: pg.Col[int] = pg.pk()
        tag: pg.Col[UuidColEnum]

    assert UuidColHolder.__pg_columns__["tag"].pg_type == "uuid"

    class WithGenPyd(pg.Table, schema="public"):
        with_gen_pyd_id: pg.Col[int] = pg.pk(default=pg.identity())
        a: pg.Col[int] = pg.col()
        b: pg.Col[int] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)

        @classmethod
        def __generated__(cls) -> tuple[pg.Generated, ...]:
            return (pg.Generated(cls.b, cls.a * 2),)

    g_inst = TypeAdapter(WithGenPyd).validate_python({"with_gen_pyd_id": 1, "a": 5})
    assert g_inst.a == 5
    assert g_inst.b is None


def test_table_init_rejects_unknown_keyword_arguments() -> None:
    kwargs: dict[str, Any] = {"plain_id": 1, "label": "ok", "lbael_typo": True}
    with pytest.raises(TypeError, match="lbael_typo"):
        Plain(**kwargs)


def test_sti_variants_with_conflicting_column_types_are_rejected() -> None:
    class UnitFee(pg.Table, schema="public"):
        unit_fee_id: pg.Col[int] = pg.pk(default=pg.identity())
        good_type_id: pg.Col[Kind] = pg.discriminator(GoodType)

    class FlatFee(UnitFee, variant=Kind.A):
        amount: pg.Col[int] = pg.col()

    assert FlatFee.__pg_columns__["amount"].pg_type == "int8"
    with pytest.raises(pg.SchemaLintError, match="amount"):

        class PercentFee(UnitFee, variant=Kind.B):
            amount: pg.Col[str] = pg.col()

    # Same type redeclaration on another STI variant is allowed & updates DTO cache (O12)
    before_create = pg.Create(UnitFee, good_type_id=Kind.A, amount=10).to_dict()
    assert before_create["amount"] == 10

    class BonusFee(UnitFee, variant=Kind.B):
        amount: pg.Col[int] = pg.col()
        bonus_code: pg.Col[str | None] = pg.col()

    assert BonusFee is not None
    after_create = pg.Create(UnitFee, good_type_id=Kind.B, amount=10, bonus_code="VIP").to_dict()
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


def test_constraint_referencing_foreign_or_string_column_fails() -> None:
    with pytest.raises(pg.SchemaLintError, match="does not belong"):

        class UnitBadConstraintCol(pg.Table, schema="public"):
            unit_bad_constraint_col_id: pg.Col[int] = pg.pk(default=pg.identity())
            email: pg.Col[str] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Unique(CompositePkParent.a_id),)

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
                return (pg.PartitionBy.range(CompositePkParent.a_id),)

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
        "enum": MultiKindType.A,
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

    cte = pg.cte("c", pg.select(Plain).columns(Plain.plain_id))
    assert (
        "JOIN"
        in pg.compile(
            pg.select(Plain).join_cte(cte, Plain.plain_id, cte.col("plain_id")).columns(Plain.label)
        ).sql
    )


def test_registry_freeze_locks_sti_and_cti_against_late_registration() -> None:
    class RegRoot(pg.Table, schema="public"):
        reg_root_id: pg.Col[int] = pg.pk(default=pg.identity())
        good_type_id: pg.Col[Kind] = pg.discriminator(GoodType)

    class RegVarA(RegRoot, variant=Kind.A):
        val_a: pg.Col[int] = pg.col()

    class RegCtiBase(pg.Table, schema="public"):
        reg_cti_base_id: pg.Col[int] = pg.pk(default=pg.identity())
        name: pg.Col[str] = pg.col()

    class RegCtiSub(RegCtiBase, joined=True):
        extra: pg.Col[str] = pg.col()

    class RegRo(pg.Table, read_only=True, schema="public"):
        id: pg.Col[int] = pg.col()

    class RegAbs(pg.Table, abstract=True):
        x: pg.Col[int] = pg.col()

    reg = pg.Registry(GoodType, RegVarA, RegRoot).register(RegCtiBase, RegCtiSub, RegRo)
    frozen = reg.freeze()
    assert isinstance(frozen, pgt.FrozenRegistry)
    assert frozen.get("reg_root", schema="public") is RegRoot
    assert frozen.get("reg_cti_sub", schema="public") is RegCtiSub
    assert len(frozen.ir_specs) == 4  # RegRo is read_only so omitted from DDL IR
    assert "<svg" in frozen.to_svg_erd()

    with pytest.raises(KeyError, match="missing_tbl"):
        frozen.get("missing_tbl")

    # Late STI variant & CTI subtype registration MUST fail loudly after freeze()
    with pytest.raises(pg.SchemaLintError, match="frozen table"):

        class RegVarB(RegRoot, variant=Kind.B):
            val_b: pg.Col[int] = pg.col()

    with pytest.raises(pg.SchemaLintError, match="frozen table"):

        class RegCtiSub2(RegCtiBase, joined=True):
            other: pg.Col[str] = pg.col()

    # Registering after freeze, abstract mixin, or duplicate physical table name rejected
    with pytest.raises(pg.SchemaLintError, match="already-frozen"):
        reg.register(Plain)
    with pytest.raises(pg.SchemaLintError, match="concrete"):
        pg.Registry().register(RegAbs)

    class ScopeA:
        class RegDup(pg.Table, schema="public"):
            reg_dup_id: pg.Col[int] = pg.pk(default=pg.identity())

    class ScopeB:
        class RegDup(pg.Table, schema="public"):
            reg_dup_id: pg.Col[int] = pg.pk(default=pg.identity())

    with pytest.raises(pg.SchemaLintError, match="Duplicate physical table"):
        pg.Registry(ScopeA.RegDup, ScopeB.RegDup).freeze()


def test_strict_naming_and_anti_duplication_guardrails() -> None:
    # G1a: Explicit name= override forbidden
    with pytest.raises(pg.SchemaLintError, match="name="):

        class Overridden(pg.Table, name="custom_name", schema="public"):
            custom_name_id: pg.Col[int] = pg.pk()

    # G1b: Non-TypeTable ending in Type forbidden (plain & CTI)
    with pytest.raises(pg.SchemaLintError, match="TypeTable"):

        class WidgetType(pg.Table, schema="public"):
            widget_type_id: pg.Col[int] = pg.pk()

    with pytest.raises(pg.SchemaLintError, match="TypeTable"):

        class ChildType(Plain, joined=True):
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
    class SameName:
        class Node(pg.Table, schema="public"):
            node_id: pg.Col[int] = pg.pk()

    with pytest.raises(pg.SchemaLintError, match="cannot share physical table"):

        class Node(SameName.Node, joined=True):
            extra: pg.Col[str] = pg.col()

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

    # Same column names on different tables receive distinct auto-hashed index names
    class IdxTableOne(pg.Table, schema="public"):
        idx_table_one_id: pg.Col[int] = pg.pk()
        code: pg.Col[str] = pg.col()

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (pg.Index(cls.code),)

    class IdxTableTwo(pg.Table, schema="public"):
        idx_table_two_id: pg.Col[int] = pg.pk()
        code: pg.Col[str] = pg.col()

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (pg.Index(cls.code),)

    assert (
        IdxTableOne.__pg_resolved_indexes__[0].name != IdxTableTwo.__pg_resolved_indexes__[0].name
    )
    assert pg.to_svg_erd(IdxTableOne, IdxTableTwo).startswith("<svg")

    # Cross-table schema-wide collision guard still fires if two tables share a resolved index name
    IdxTableTwo.__pg_resolved_indexes__ = IdxTableOne.__pg_resolved_indexes__
    with pytest.raises(pg.SchemaLintError, match="Duplicate index name"):
        pg.to_svg_erd(IdxTableOne, IdxTableTwo)

    # Auto-FK index is distinct and deterministic
    class FkTarget(pg.Table, schema="public"):
        fk_target_id: pg.Col[int] = pg.pk()

    class FkChild(pg.Table, schema="public"):
        fk_child_id: pg.Col[int] = pg.pk()
        fk_target_id: pg.Col[int] = pg.fk(
            FkTarget.fk_target_id, on_delete=pg.enums.OnDelete.NO_ACTION
        )

    pg.Registry(FkTarget, FkChild).freeze()

    # G6b: Duplicate TypeTable in the same schema (same physical table name)
    class DupNs1:
        class DupSameType(pg.TypeTable, schema="public"):
            X = 1

    class DupNs2:
        class DupSameType(pg.TypeTable, schema="public"):
            X = 1

    with pytest.raises(pg.SchemaLintError, match="Duplicate physical table"):
        pgm.snapshot_from_tables(DupNs1.DupSameType, DupNs2.DupSameType, schema="public")


def test_to_svg_erd_focus_draws_excerpt_with_faded_neighbours() -> None:
    class ErdShelf(pg.Table, schema="public"):
        erd_shelf_id: pg.Col[int] = pg.pk()
        label: pg.Col[str] = pg.col()

    class ErdBook(pg.Table, schema="public"):
        erd_book_id: pg.Col[int] = pg.pk()
        erd_shelf_id: pg.Col[int] = pg.fk(
            ErdShelf.erd_shelf_id, on_delete=pg.enums.OnDelete.NO_ACTION
        )

    class ErdLoose(pg.Table, schema="public"):
        erd_loose_id: pg.Col[int] = pg.pk()

    svg = pg.to_svg_erd(ErdShelf, ErdBook, ErdLoose, focus=(ErdBook,))
    assert "ERD excerpt: erd_book" in svg
    assert 'class="ghost"' in svg
    assert ">label<" not in svg
    assert "erd_loose" not in svg


def test_order_tables_for_ddl_topo_sorts_deduplicates_sti_and_rejects_cycles() -> None:
    from pgdorm.model import ResolvedForeignKey, order_tables_for_ddl

    class TopoMixin(pg.Table, abstract=True):
        note: pg.Col[str | None] = pg.col(default=None)

    class TopoRoot(TopoMixin, schema="public"):
        topo_root_id: pg.Col[int] = pg.pk()
        parent_topo_root_id: pg.Col[int | None] = pg.self_fk(
            default=None, on_delete=pg.enums.OnDelete.NO_ACTION
        )
        good_type_id: pg.Col[GoodType] = pg.discriminator(GoodType)

    class TopoVariant(TopoRoot, variant=GoodType.A):
        extra: pg.Col[str | None] = pg.col(default=None)

    class TopoChild(pg.Table, schema="public"):
        topo_child_id: pg.Col[int] = pg.pk()
        topo_root_id: pg.Col[int] = pg.fk(
            TopoRoot.topo_root_id, on_delete=pg.enums.OnDelete.NO_ACTION
        )
        good_type_id: pg.Col[GoodType]

    class TopoJoined(TopoChild, joined=True):
        detail: pg.Col[str]

    class TopoExternal(pg.Table, schema="public"):
        topo_external_id: pg.Col[int] = pg.pk()
        topo_root_id: pg.Col[int] = pg.fk(
            TopoRoot.topo_root_id, on_delete=pg.enums.OnDelete.NO_ACTION
        )

    # Arbitrary input order + STI variant deduplication:
    ordered, deferred = order_tables_for_ddl(
        (TopoJoined, TopoChild, TopoVariant, TopoRoot, GoodType),
        default_schema="public",
    )
    assert ordered == (GoodType, TopoRoot, TopoChild, TopoJoined)
    assert deferred == ()
    with pytest.raises(TypeError, match="abstract mixin"):
        order_tables_for_ddl((TopoMixin,))

    # External FK target not in the passed set is ignored cleanly:
    assert order_tables_for_ddl((TopoExternal,)) == ((TopoExternal,), ())

    # Synthetic mutual FK cycle is broken deterministically via deferred_fks:
    class CycleA(pg.Table, schema="public"):
        cycle_a_id: pg.Col[int] = pg.pk()
        cycle_b_id: pg.Col[int | None] = pg.col(default=None)

    class CycleB(pg.Table, schema="public"):
        cycle_b_id: pg.Col[int] = pg.pk()
        cycle_a_id: pg.Col[int] = pg.fk(CycleA.cycle_a_id, on_delete=pg.enums.OnDelete.NO_ACTION)

    cycle_fk = ResolvedForeignKey(
        name="fk_cycle_a_cycle_b_id__cycle_b",
        columns=("cycle_b_id",),
        ref_schema="public",
        ref_table="cycle_b",
        ref_columns=("cycle_b_id",),
    )
    CycleA.__pg_resolved_fks__ = (cycle_fk,)
    cyc_ordered, cyc_deferred = order_tables_for_ddl((CycleA, CycleB))
    assert cyc_ordered == (CycleA, CycleB)
    assert cyc_deferred == ((CycleA, cycle_fk),)


def test_sti_variant_propagates_fks_indexes_and_validates_conflicts() -> None:
    class StiSubKindType(pg.TypeTable, schema="public"):
        LOW = 1
        HIGH = 2

    class StiRefOne(pg.Table, schema="public"):
        sti_ref_one_id: pg.Col[int] = pg.pk()

    class StiRefTwo(pg.Table, schema="public"):
        sti_ref_two_id: pg.Col[int] = pg.pk()
        sti_ref_one_id: pg.Col[int] = pg.col(unique=True)

    class StiFkRoot(pg.Table, schema="public"):
        sti_fk_root_id: pg.Col[int] = pg.pk()
        good_type_id: pg.Col[GoodType] = pg.discriminator(GoodType)

    class StiFkVarA(StiFkRoot, variant=GoodType.A):
        sti_sub_kind_type_id: pg.Col[StiSubKindType]
        shared_sti_ref_one_id: pg.Col[int]
        tag_code: pg.Col[str] = pg.col(index=True)

    # Variant B declares the same TypeTable FK (deduplicated), adds an FK to `shared_sti_ref_one_id`
    # and redeclares `tag_code` with `index=True` (deduplicated index name):
    class StiFkVarB(StiFkRoot, variant=GoodType.B):
        sti_sub_kind_type_id: pg.Col[StiSubKindType]
        shared_sti_ref_one_id: pg.Col[int] = pg.fk(
            StiRefOne.sti_ref_one_id, on_delete=pg.enums.OnDelete.NO_ACTION
        )
        tag_code: pg.Col[str] = pg.col(index=True)

    fk_targets = {(fk.columns, fk.ref_table) for fk in StiFkRoot.__pg_resolved_fks__}
    assert (("good_type_id",), "good_type") in fk_targets
    assert (("sti_sub_kind_type_id",), "sti_sub_kind_type") in fk_targets
    assert (("shared_sti_ref_one_id",), "sti_ref_one") in fk_targets
    assert len(StiFkRoot.__pg_resolved_fks__) == 3
    assert any(ix.columns == ("tag_code",) for ix in StiFkRoot.__pg_resolved_indexes__)

    # Conflicting FK on a shared STI column raises SchemaLintError:
    class ConflictingKindType(pg.TypeTable, schema="public"):
        X = 1
        Y = 2

    class ConflictRoot(pg.Table, schema="public"):
        conflict_root_id: pg.Col[int] = pg.pk()
        conflicting_kind_type_id: pg.Col[ConflictingKindType] = pg.discriminator(
            ConflictingKindType
        )

    class ConflictVarX(ConflictRoot, variant=ConflictingKindType.X):
        sti_ref_one_id: pg.Col[int] = pg.fk(
            StiRefOne.sti_ref_one_id, on_delete=pg.enums.OnDelete.NO_ACTION
        )

    with pytest.raises(pg.SchemaLintError, match="conflicting foreign key target"):

        class ConflictVarY(ConflictRoot, variant=ConflictingKindType.Y):
            sti_ref_one_id: pg.Col[int] = pg.fk(
                StiRefTwo.sti_ref_one_id, on_delete=pg.enums.OnDelete.NO_ACTION
            )


def test_sti_variant_checks_and_uniques_are_scoped_to_variant_rows() -> None:
    class BadgeKindType(pg.TypeTable, schema="public"):
        GUEST = 1
        STAFF = 2

    class Badge(pg.Table, schema="public"):
        badge_id: pg.Col[int] = pg.pk()
        badge_kind_type_id: pg.Col[BadgeKindType] = pg.discriminator(BadgeKindType)

    class StaffBadge(Badge, variant=BadgeKindType.STAFF):
        employee_code: pg.Col[str] = pg.col(unique=True)
        wing: pg.Col[str]
        level: pg.Col[int] = pg.col(index=True)

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.Check(cls.level > 0),
                pg.Unique(cls.wing, cls.level),
            )

    assert [ck.expr_sql for ck in Badge.__pg_resolved_checks__] == [
        "badge_kind_type_id <> 2 OR (level > 0)"
    ]
    scoped = {ix.columns: ix.where_sql for ix in Badge.__pg_resolved_indexes__ if ix.unique}
    assert scoped == {
        ("employee_code",): "badge_kind_type_id = 2",
        ("wing", "level"): "badge_kind_type_id = 2",
    }
    assert not Badge.__pg_columns__["employee_code"].unique
    assert any(ix.columns == ("level",) and not ix.unique for ix in Badge.__pg_resolved_indexes__)


def test_explicit_fks_require_on_delete_and_type_table_auto_fk_defaults_restrict() -> None:
    class TargetNode(pg.Table, schema="public"):
        target_node_id: pg.Col[int] = pg.pk()

    with pytest.raises(TypeError, match="on_delete"):
        pg.fk(TargetNode)  # ty: ignore[missing-argument]

    with pytest.raises(TypeError, match="on_delete"):
        pg.self_fk()  # ty: ignore[missing-argument]

    with pytest.raises(TypeError, match="on_delete"):
        pg.ForeignKey(  # ty: ignore[missing-argument]
            (TargetNode.target_node_id,), (TargetNode.target_node_id,)
        )

    class AutoTypeHolder(pg.Table, schema="public"):
        auto_type_holder_id: pg.Col[int] = pg.pk()
        good_type_id: pg.Col[GoodType]

    assert len(AutoTypeHolder.__pg_resolved_fks__) == 1
    assert AutoTypeHolder.__pg_resolved_fks__[0].on_delete == "restrict"


def test_fk_column_naming_accepts_exact_and_role_prefixed_and_rejects_others() -> None:
    class VoltageLevelType(pg.TypeTable, schema="public"):
        LV = 1
        MV = 2
        HV = 3

    class GridNode(pg.Table, schema="public"):
        grid_node_id: pg.Col[int] = pg.pk()
        parent_grid_node_id: pg.Col[int | None] = pg.self_fk(
            on_delete=pg.enums.OnDelete.SET_NULL, default=None
        )

    class GridTransformer(pg.Table, schema="public"):
        grid_transformer_id: pg.Col[int] = pg.pk()
        from_grid_node_id: pg.Col[int] = pg.fk(GridNode, on_delete=pg.enums.OnDelete.RESTRICT)
        to_grid_node_id: pg.Col[int] = pg.fk(GridNode, on_delete=pg.enums.OnDelete.RESTRICT)
        primary_voltage_level_type_id: pg.Col[VoltageLevelType]
        secondary_voltage_level_type_id: pg.Col[VoltageLevelType]

    assert len(GridTransformer.__pg_resolved_fks__) == 4
    assert {fk.columns[0] for fk in GridTransformer.__pg_resolved_fks__} == {
        "from_grid_node_id",
        "to_grid_node_id",
        "primary_voltage_level_type_id",
        "secondary_voltage_level_type_id",
    }

    with pytest.raises(
        pg.SchemaLintError, match="must be named 'grid_node_id' or '<role>_grid_node_id'"
    ):

        class BadEntityFk(pg.Table, schema="public"):
            bad_entity_fk_id: pg.Col[int] = pg.pk()
            owner_id: pg.Col[int] = pg.fk(GridNode, on_delete=pg.enums.OnDelete.RESTRICT)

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
        match="must be named 'voltage_level_type_id' or '<role>_voltage_level_type_id'",
    ):

        class BadTypeFk(pg.Table, schema="public"):
            bad_type_fk_id: pg.Col[int] = pg.pk()
            voltage_id: pg.Col[VoltageLevelType]


def test_fk_naming_rule_exempts_read_only_and_temp_tables_in_every_fk_form() -> None:
    """External (read-only) and staging (temp) shapes keep their names, whatever the FK form."""

    class LegacyGuest(pg.Table, schema="public"):
        legacy_guest_id: pg.Col[int] = pg.pk()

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
                    (LegacyGuest.legacy_guest_id,),
                    on_delete=pg.enums.OnDelete.NO_ACTION,
                ),
            )

    class StageStayMemo(pg.Table, temp=True):
        author: pg.Col[int]

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.ForeignKey(
                    (cls.author,),
                    (LegacyGuest.legacy_guest_id,),
                    on_delete=pg.enums.OnDelete.NO_ACTION,
                ),
            )

    assert {fk.columns for fk in LegacyStayMemo.__pg_resolved_fks__} == {
        ("author",),
        ("reply_to",),
    }
    assert [fk.columns for fk in StageStayMemo.__pg_resolved_fks__] == [("author",)]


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


def test_schema_set_collision_check_sees_partial_auto_fk_index_names() -> None:
    region_snap = pgm.snapshot_from_tables(Region, schema="public").tables["region"]
    partial_name = next(i.name for i in region_snap.indexes if i.where_sql is not None)

    class RegionShadow(pg.Table, schema="core"):
        region_shadow_id: pg.Col[int] = pg.pk()
        code: pg.Col[str] = pg.col()

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (pg.Index(cls.code),)

    RegionShadow.__pg_resolved_indexes__ = (
        dataclasses.replace(RegionShadow.__pg_resolved_indexes__[0], name=partial_name),
    )
    with pytest.raises(pg.SchemaLintError, match=f"Duplicate index name '{partial_name}'"):
        pg.model.validate_schema_set([Region, RegionShadow])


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

    from examples.schema import Region as DormRegion
    from examples.schema import StageGuestFeed as DormStage

    assert DormRegion.__pg_schema__ == "core"
    assert DormStage.__pg_schema__ is None
