"""Remaining targeted branch-coverage unit tests for `pgdorm.model`."""

import importlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Annotated, Any

import pytest
from pydantic import Field, TypeAdapter, ValidationError

import pgdorm as pgd
from pgdorm.enums import IndexMethod, IndexOrder, OnDelete
from pgdorm.model import (
    Create,
    Exclude,
    Extension,
    ForeignKey,
    Index,
    IndexAccessMethod,
    PartitionBounds,
    Range,
    Registry,
    SchemaLintError,
    SetNull,
    TemporalUnique,
    TypeDecorator,
)
from tests.test_support.dorm import (
    Booking,
    CardPayment,
    Dormitory,
    Guest,
    Payment,
    Region,
    Room,
    Species,
)
from tests.test_support.model_fixtures import ClickPayload, ViewPayload

pytestmark = pytest.mark.unit


def _mod(name: str) -> Any:
    return importlib.import_module(f"pgdorm.model.{name}")


@dataclass(frozen=True, kw_only=True, slots=True)
class _MiniDc:
    k: int


class _ArrDec(TypeDecorator[list[str], list[str]]):
    impl = "text[]"


class _BadImplDec(TypeDecorator[str, str]):
    impl = "not a pg type!!!"


@pytest.mark.negative_guardrail
@pytest.mark.parametrize(
    ("fn", "exc", "match"),
    [
        (
            lambda: _mod("_expr._expr_domain")._as_node_item(
                type("_BadNode", (), {"_as_expr_node": lambda _self: 123})()
            ),
            TypeError,
            "PARTITION BY",
        ),
        (
            lambda: _mod("_expr._expr_domain")._as_order_item(
                type("_BadOrd", (), {"asc": lambda _self: 123})()
            ),
            TypeError,
            "ORDER BY",
        ),
        (lambda: _mod("_expr._expr_domain")._normalize_partition_by(42), TypeError, "PARTITION BY"),
        (lambda: _mod("_expr._expr_domain")._normalize_order_by(42), TypeError, "ORDER BY"),
        (lambda: IndexAccessMethod("hnsw", extension="bad"), TypeError, "Extension"),  # ty: ignore[invalid-argument-type]
        (lambda: Index.asc("bad"), TypeError, ""),  # ty: ignore[invalid-argument-type]
        (lambda: Index.desc("bad"), TypeError, ""),  # ty: ignore[invalid-argument-type]
        (lambda: TemporalUnique(Guest.email, range="bad"), TypeError, ""),  # ty: ignore[unknown-argument]
        (lambda: TemporalUnique(Guest.email, "bad"), TypeError, ""),  # ty: ignore[invalid-argument-type]
        (
            lambda: ForeignKey(
                (Booking.primary_guest_id,),
                (Guest.guest_id,),
                on_delete=SetNull("bad"),  # ty: ignore[invalid-argument-type]
            ),
            TypeError,
            "",
        ),
        (
            lambda: ForeignKey(("bad",), (Guest.guest_id,), on_delete=OnDelete.RESTRICT),  # ty: ignore[invalid-argument-type]
            TypeError,
            "",
        ),
        (
            lambda: ForeignKey((Booking.primary_guest_id,), ("bad",), on_delete=OnDelete.RESTRICT),  # ty: ignore[invalid-argument-type]
            TypeError,
            "",
        ),
        (lambda: PartitionBounds.range((1,), ()), ValueError, "empty"),
        (
            lambda: _mod("_rules._partitions")._format_range_bound((), allow_naive=False),
            ValueError,
            "empty",
        ),
        (
            lambda: _mod("_rules._resolve")._apply_partition_by(
                Guest,
                pgd.PartitionBy(
                    strategy=pgd.enums.PartitionStrategy.RANGE, columns=("no_such_col",)
                ),
                Guest.__pg_columns__,
                _mod("_rules._resolve")._ResolveBag(),
            ),
            SchemaLintError,
            "",
        ),
        (
            lambda: cast_any(Guest.first_name).contains(123),
            TypeError,
            r"contains\(\) expects a str substring",
        ),
        (
            lambda: cast_any(Room.amenities).contains(["wifi"], case_sensitive=False),
            TypeError,
            r"contains\(\) expects a str substring",
        ),
        (lambda: pgd.InfixOp("&&", returns=bool, extension="bad"), TypeError, "Extension"),  # ty: ignore[invalid-argument-type]
        (
            lambda: _mod("_rules._table_info").table_info(object()),
            TypeError,
            "Expected a pgdorm Table",
        ),
        (
            lambda: _mod("_expr._types").resolve_pg_type(Annotated[str, _BadImplDec()]),
            SchemaLintError,
            r"Invalid TypeDecorator\.impl",
        ),
        (
            lambda: _mod("_schema._type_table")._build_member_lookup(
                Species, [type("_M", (), {"name": "code", "value": 1})()]
            ),
            SchemaLintError,
            "collides with reserved attribute",
        ),
    ],
)
def test_remaining_model_validation_errors(
    fn: Callable[[], object], exc: type[BaseException], match: str
) -> None:
    with pytest.raises(exc, match=match or None):
        fn()


def cast_any(val: object) -> Any:
    return val


@pytest.mark.negative_guardrail
def test_remaining_model_branches() -> None:
    ast_m, ddl_m, fts_m = _mod("_expr._ast"), _mod("_expr._ddl_sql"), _mod("_expr._fts_builders")
    arith_m, idents_m, setting_m = (
        _mod("_expr._expr_ops"),
        _mod("_expr._idents"),
        _mod("_expr._setting"),
    )
    col_m, ext_m, fk_m, ir_m, res_m, val_m = (
        _mod("_fields._col"),
        _mod("_rules._ext"),
        _mod("_rules._fk_lint"),
        _mod("_rules._ir"),
        _mod("_rules._resolve"),
        _mod("_rules._validate"),
    )
    sti_m, tt_m, tb_m, erd_m, pyd_m = (
        _mod("_schema._sti"),
        _mod("_schema._type_table"),
        _mod("_schema._table_build"),
        _mod("_schema._erd"),
        _mod("_schema._pydantic"),
    )

    assert (
        "ts_headline"
        in fts_m.ts_headline(
            Guest.first_name, fts_m.plainto_tsquery("a"), config="english", options="MaxWords=5"
        ).to_ddl_sql()
    )
    assert (
        "ts_headline"
        in fts_m.ts_headline(Guest.first_name, fts_m.plainto_tsquery("a")).to_ddl_sql()
    )
    assert "concat" in fts_m.concat_template(t"{Guest.first_name}").to_ddl_sql()
    assert "concat" in fts_m.concat_template(t"hi {Guest.first_name}").to_ddl_sql()
    c_a = ast_m.ColNode(table="t", name="a", pg_type="int8")
    assert "LIKE" in ddl_m.to_ddl_sql(
        ast_m.LikeNode(expr=c_a, pattern=ast_m.LitNode(value="x", pg_type="text"))
    )
    assert len(ddl_m._walk_nodes(ast_m.UnaryOpNode(op="-", operand=c_a))) == 2
    assert "@>" in Booking.stay.contains(Range(date(2026, 1, 1), date(2026, 1, 2))).to_ddl_sql()
    assert arith_m.to_expr_node(_MiniDc(k=1), expected_pg_type=None)[0].pg_type == "jsonb"
    assert all(
        arith_m.to_expr_node(v, expected_pg_type=None)[0].pg_type is None
        for v in ({"x": 1}, [1, 2])
    )
    assert "LIKE" in cast_any(pgd.func("lower", Guest.first_name)).contains("abc").to_ddl_sql()
    assert (
        "@>"
        in cast_any(pgd.func("coalesce", Room.amenities, Room.amenities))
        .contains(["a"])
        .to_ddl_sql()
    )
    assert setting_m.SlotBinder(type_decorator=_ArrDec(), is_array=True).elementwise is False

    assert col_m.BoundCol.to(Guest.email, "a").value == "a"
    col_no_bind = col_m.Col(
        name="x",
        resolved=_mod("_expr._types").ResolvedType(
            pg_type="text", py_type=str, nullable=False, type_decorator=object()
        ),
        spec=_mod("_expr._defaults")._FieldSpec(is_jsonb=True),
        owner=Guest,
    )
    assert (col_no_bind._bind_value("v"), col_no_bind._validate_col_value(None)) == ("v", None)
    g_inst = Guest(email="a@b.c", first_name="A", last_name="B")
    col_no_bind._slot_name, col_no_bind._bit = "_col_email", 0
    col_no_bind.__set__(g_inst, "z")
    assert pgd.discriminator(Species.pk).discriminator_target is Species

    assert len(ext_m._flatten_table_args((Region, Registry(Dormitory), [Room], 42))) == 4
    assert ext_m._flatten_table_args((type("_BadReg", (), {"tables": 123})(),)) == []
    fk_m.reject_virtual_in_expr(
        ast_m.ColNode(table="guest", name="missing"), Guest.__pg_columns__, context="t"
    )
    fk_m.check_col_owner(CardPayment, Payment.amount, context="t")
    fake_fk = ir_m.ResolvedForeignKey(
        name="fk_g",
        columns=("email",),
        ref_schema="desk",
        ref_table="guest",
        ref_columns=("email",),
        on_delete=OnDelete.RESTRICT,
    )
    fk_m._ensure_period_gist_index(
        "guest",
        fake_fk,
        [ir_m.ResolvedIndex(name="ix_g", columns=("email",), using=IndexMethod.GIST)],
        {"ix_g"},
    )
    fk_m._ensure_period_gist_index(
        "guest", fake_fk, [], {idents_m.auto_ix_ident("guest", ("email",), using="gist")}
    )
    fk_m._append_btree_auto_fk_index(
        "guest",
        fake_fk,
        Guest.__pg_columns__,
        {idents_m.auto_ix_ident("guest", ("email",))},
        set(),
        [],
    )
    exts_out: list[Extension] = []
    res_m._resolve_exclude_item(
        Booking,
        Exclude(
            (Booking.stay, pgd.InfixOp("&&", returns=bool, extension=Extension("btree_gist"))),
            using=IndexMethod.GIST,
        ),
        Booking.__pg_columns__,
        "booking",
        exts_out,
    )
    res_m._resolve_exclude_item(
        Booking,
        Exclude((Booking.stay, pgd.InfixOp("&&", returns=bool)), using=IndexMethod.GIST),
        Booking.__pg_columns__,
        "booking",
        exts_out,
    )
    assert exts_out == [Extension("btree_gist")]
    res_m._dispatch_constraint(Guest, object(), Guest.__pg_columns__, "guest", res_m._ResolveBag())
    val_m.validate_schema_set(
        (
            type(
                "_Tmp",
                (),
                {
                    "__pg_schema__": None,
                    "__pg_table__": "t",
                    "__pg_meta__": _mod("_rules._table_info").TableInfo(
                        is_table=True, schema=None, table="t"
                    ),
                },
            ),
        )
    )

    assert sti_m._build_single_variant_check("t", '"d"', 1, (), set(), []) is None
    sti_m._append_variant_fk(
        sti_m._VariantMergeAcc(
            tbl_name="t",
            disc_col="d",
            disc_val=1,
            new_root_cols={},
            fk_updates=[],
            new_fks=[],
            new_logical_fks=[],
            new_indexes=[],
            new_extensions=[],
        ),
        "x",
        col_no_bind,
    )
    assert (
        sti_m._resolve_variant_fk(
            "booking",
            ForeignKey((Booking.primary_guest_id,), (Guest.guest_id,), on_delete=OnDelete.RESTRICT),
        ).ref_table
        == "guest"
    )

    class _FakeVariant:
        @classmethod
        def __constraints__(cls) -> tuple[object, ...]:
            return (
                ForeignKey(
                    (Booking.primary_guest_id,), (Guest.guest_id,), on_delete=OnDelete.RESTRICT
                ),
            )

    class _BareConVariant:
        @classmethod
        def __constraints__(cls) -> tuple[object, ...]:
            return (pgd.TableConstraint(),)

    assert len(sti_m._collect_variant_constraints(_FakeVariant, Booking, "d", 1)[2]) == 1
    assert sti_m._collect_variant_constraints(_BareConVariant, Booking, "d", 1) == ([], [], [], [])
    bad_var = type("_BadVar", (), {"__constraints__": classmethod(lambda _c: ("bad",))})
    with pytest.raises(TypeError, match="Unsupported constraint"):
        sti_m._collect_variant_constraints(bad_var, Booking, "d", 1)
    assert Species.alias("sp_b").species_type_id.table_alias == "sp_b"
    assert tt_m._compute_member_codes(Species, None, {1: "c1", "FOREST": "c2"})[1] == "c1"

    class _AbsTt(pgd.TypeTable, abstract=True, schema="public", code_fn=str.lower):
        pass

    with pytest.raises(TypeError, match="abstract TypeTable"):
        _AbsTt._to_ir_spec()
    for body_fn, exc, match in [
        (
            lambda: type("_BadTt", (cast_any(pgd.TypeTable),), {"code": 1}, schema="public"),
            SchemaLintError,
            "",
        ),
        (
            lambda: type(
                "_BadCon",
                (pgd.Table,),
                {
                    "__annotations__": {"bad_con_id": pgd.Col[int]},
                    "bad_con_id": pgd.pk(),
                    "__constraints__": lambda _self: (),
                },
                schema="public",
            ),
            SchemaLintError,
            "",
        ),
        (
            lambda: type(
                "_BadKw",
                (pgd.Table,),
                {"__annotations__": {"bad_kw_id": pgd.Col[int]}, "bad_kw_id": pgd.pk()},
                schema="public",
                bogus_kw=1,
            ),
            TypeError,
            "unexpected Table keyword",
        ),
        (
            lambda: type(
                "_BadVar",
                (pgd.Table,),
                {"__annotations__": {"bad_var_id": pgd.Col[int]}, "bad_var_id": pgd.pk()},
                schema="public",
                variant=Species.SAVANNA,
            ),
            SchemaLintError,
            "variant=",
        ),
    ]:
        with pytest.raises(exc, match=match or None):
            body_fn()

    assert (
        erd_m._render_edges(
            [(("core", "region"), ("core", "region")), (("core", "missing"), ("core", "region"))],
            {},
        )
        == []
    )
    assert (
        type(
            Create(
                Payment, booking_id=1, amount=Decimal("1.00"), payment_method_type_id=999
            ).to_model()
        )
        is Payment
    )
    tb_m._reject_inline_constraint_or_policy("T", "x", ())
    tb_m._reject_inline_constraint_or_policy("T", "x", (1, 2))
    with pytest.raises(SchemaLintError, match="__default_filter__"):
        tb_m.resolve_default_filters(
            type("_BadFilter", (), {"__default_filter__": lambda _self: None})
        )
    assert _mod("_schema._meta_build").extract_inherited_meta((Guest, Guest)).order == list(
        Guest.__pg_column_order__
    )

    ti_m = _mod("_rules._table_info")
    empty_root = type(
        "_EmptyStiRoot",
        (),
        {
            "__pg_meta__": ti_m.TableInfo(
                is_table=True,
                table="empty_sti",
                inheritance=ir_m.DiscriminatedRootInfo(discriminator_col="d", type_table=Species),
                variants={Species.SAVANNA: object},
                variant_own_cols={Species.SAVANNA: ()},
                variant_required_cols={Species.SAVANNA: ()},
            )
        },
    )
    assert len(sti_m.build_sti_inheritance_checks(empty_root)) == 1
    dup_ix = ir_m.ResolvedIndex(name="ix_dup", columns=("email",))
    assert len(sti_m._merge_unique_indexes((dup_ix,), [dup_ix])) == 1
    assert len(sti_m._merge_unique_fks((fake_fk,), [fake_fk])) == 1
    assert pyd_m._serialize_slot_val(pgd.types.Point(1, 2)) == "(1.0,2.0)"
    assert pyd_m._serialize_slot_val([pgd.types.Point(1, 2)]) == ["(1.0,2.0)"]
    assert (
        type(
            pyd_m._instantiate_validated_table(
                Payment, {"booking_id": 1, "amount": Decimal("1.00"), "payment_method_type_id": 999}
            )
        )
        is Payment
    )
    assert tt_m._resolve_tt_class_options("T", (object, _AbsTt, _AbsTt), {})[0] == "public"


@pytest.mark.negative_guardrail
def test_schema_rls_nullable_unique_typetable_sti_and_registry_guardrails() -> None:
    with pytest.raises(SchemaLintError, match=r"force_rls=True.*requires.*rls=True"):
        type(
            "BadForceRls",
            (pgd.Table,),
            {"__annotations__": {"bad_force_rls_id": pgd.Col[int]}, "bad_force_rls_id": pgd.pk()},
            schema="core",
            rls=False,
            force_rls=True,
        )
    with pytest.raises(SchemaLintError, match="UNIQUE on nullable column"):

        class SubstringUniqueTrap(pgd.Table, schema="core"):
            substring_unique_trap_id: pgd.Col[int] = pgd.pk()
            email: pgd.Col[str | None] = pgd.col(default=None)
            backup_email: pgd.Col[str | None] = pgd.col(default=None)

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (pgd.Index(cls.email, unique=True, where=cls.backup_email.is_not_null()),)

    class ConjunctionUniqueOk(pgd.Table, schema="core"):
        conjunction_unique_ok_id: pgd.Col[int] = pgd.pk()
        email: pgd.Col[str | None] = pgd.col(default=None)
        active: pgd.Col[bool] = pgd.col(default=True)

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (
                pgd.Index(
                    cls.email, unique=True, where=cls.email.is_not_null() & cls.active.is_true()
                ),
            )

    assert len(ConjunctionUniqueOk.__pg_meta__.resolved_indexes) == 1
    for kw, match in [
        ({"schema": "core", "bogus": True}, "unexpected TypeTable keyword"),
        ({"schema": 123}, "`schema=` must be a str"),
        ({"schema": "core", "code_fn": 123}, "`code_fn=` must be callable"),
        ({"schema": "core", "codes": 123}, "`codes=` must be a Mapping"),
        ({"schema": "core", "comment": 123}, "comment must be str or None"),
    ]:
        with pytest.raises(TypeError, match=match):
            type("BadTt", (cast_any(pgd.TypeTable),), {"A": 1}, **kw)

    type _NullableEvent = Annotated[ClickPayload | ViewPayload | None, Field(discriminator="kind")]
    res_disc = pgd.model.resolve_jsonb_type(pgd.Col[_NullableEvent], col_origin=pgd.Col)
    dec: Any = res_disc.type_decorator
    assert res_disc.nullable is True
    assert isinstance(dec.validate_value({"kind": "click", "target": "btn"}), ClickPayload)
    with pytest.raises(ValidationError):
        dec.validate_value({"kind": "unknown"})

    class StiKindType(pgd.TypeTable, schema="core"):
        ONE, TWO, THREE = 1, 2, 3

    class StiRoot(pgd.Table, schema="core"):
        sti_root_id: pgd.Col[int] = pgd.pk()
        sti_kind_type_id: pgd.Col[StiKindType] = pgd.discriminator(StiKindType)

    custom_am = pgd.IndexAccessMethod("custom_trgm", extension=pgd.Extension("pg_trgm"))

    class StiVarOne(StiRoot, variant=StiKindType.ONE):
        guest_id: pgd.Col[int | None] = pgd.col(default=None)
        code: pgd.Col[str | None] = pgd.col(default=None)
        inline_code: pgd.Col[str | None] = pgd.col(
            default=None, unique=pgd.enums.UniqueNulls.NOT_DISTINCT
        )
        handle: pgd.Col[
            Annotated[str, pgd.types.CustomType("citext", extension=pgd.Extension("citext"))] | None
        ] = pgd.col(default=None)

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (
                pgd.Check(cls.sti_root_id > 0, enforced=False, name="ck_var_one_pos"),
                pgd.Unique(cls.code, nulls=pgd.enums.UniqueNulls.NOT_DISTINCT, name="uq_svar_code"),
                pgd.Index(cls.code, unique=pgd.enums.UniqueNulls.NOT_DISTINCT, name="ix_svar_code"),
                pgd.Index(cls.code, using=custom_am, name="ix_svar_am"),
                pgd.Index(
                    cls.code, using=pgd.IndexAccessMethod("plain_am"), name="ix_svar_plain_am"
                ),
                pgd.Index(
                    pgd.Index.desc(cls.guest_id),
                    pgd.func("abs", cls.sti_root_id),
                    name="ix_var_one_guest",
                ),
            )

    ix = {i.name: i for i in StiRoot.__pg_meta__.resolved_indexes}
    assert any(
        c.name == "ck_var_one_pos" and not c.enforced for c in StiRoot.__pg_meta__.resolved_checks
    )
    assert (
        ix["ix_var_one_guest"].columns,
        ix["ix_var_one_guest"].column_orders,
        ix["ix_var_one_guest"].exprs,
    ) == (
        ("guest_id", "abs(sti_root_id)"),
        (IndexOrder.DESC, IndexOrder.ASC),
        (None, "abs(sti_root_id)"),
    )
    assert ix["uq_svar_code"].nulls_not_distinct
    assert ix["ix_svar_code"].nulls_not_distinct
    assert ix["ix_svar_am"].using == "custom_trgm"
    assert ix["ix_svar_plain_am"].using == "plain_am"
    assert next(
        i for i in StiRoot.__pg_meta__.resolved_indexes if i.columns == ("inline_code",)
    ).nulls_not_distinct
    assert {e.name for e in StiRoot.__pg_meta__.extensions} == {"citext", "pg_trgm"}
    assert StiVarOne.__pg_meta__.extensions == StiRoot.__pg_meta__.extensions
    assert StiRoot.__pg_meta__.columns["guest_id"].fk is None
    with pytest.raises(SchemaLintError, match="cannot declare Exclude"):

        class StiVarTwoBad(StiRoot, variant=StiKindType.TWO):
            guest_id: pgd.Col[int] = pgd.fk(Guest, on_delete=OnDelete.CASCADE)

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (pgd.Exclude((cls.guest_id, "=")),)

    assert StiRoot.__pg_meta__.columns["guest_id"].fk is None

    class StiVarThree(StiRoot, variant=StiKindType.THREE):
        guest_id: pgd.Col[int] = pgd.fk(Guest, on_delete=OnDelete.CASCADE)

    assert StiRoot.__pg_meta__.columns["guest_id"].fk is not None
    assert StiVarThree.__pg_meta__.extensions == StiRoot.__pg_meta__.extensions

    dup_a = type(
        "SharedTbl",
        (pgd.Table,),
        {"__annotations__": {"shared_tbl_id": pgd.Col[int]}, "shared_tbl_id": pgd.pk()},
        schema="alpha",
    )
    dup_b = type(
        "SharedTbl",
        (pgd.Table,),
        {"__annotations__": {"shared_tbl_id": pgd.Col[int]}, "shared_tbl_id": pgd.pk()},
        schema="beta",
    )
    other_a = type(
        "OtherAlpha",
        (pgd.Table,),
        {"__annotations__": {"other_alpha_id": pgd.Col[int]}, "other_alpha_id": pgd.pk()},
        schema="alpha",
    )
    reg_amb = Registry(dup_a, other_a, dup_b)
    freg_amb = reg_amb.freeze()
    assert (
        reg_amb.schemas(),
        Registry().schemas(),
        Registry().schemas(default_schema="app"),
        freg_amb.schemas(),
    ) == (("alpha", "beta"), (), ("app",), ("alpha", "beta"))
    assert freg_amb.get("shared_tbl", schema="alpha") is dup_a
    assert freg_amb.get("shared_tbl", schema="beta") is dup_b
    with pytest.raises(ValueError, match="Ambiguous table name"):
        freg_amb.get("shared_tbl")


@pytest.mark.negative_guardrail
def test_model_range_builtins_63_byte_collision_and_null_guard() -> None:
    builtins_m, pg_type_m, pyd_m = (
        _mod("_expr._builtins"),
        _mod("_expr._pg_values"),
        _mod("_schema._pydantic"),
    )
    idents_m, val_m, fk_lint_m = (
        _mod("_expr._idents"),
        _mod("_rules._validate"),
        _mod("_rules._fk_lint"),
    )
    assert pg_type_m.is_forbidden_json_pg_type("custom:jsonb") is True
    assert pg_type_m.is_forbidden_json_pg_type("custom:citext") is False
    assert len(builtins_m.builtin_functions()) > 0
    assert "set_config" in builtins_m.session_mutating_builtins()
    empty_r: Range[int] = Range(empty=True)
    ta: TypeAdapter[Range[int]] = TypeAdapter(Range[int])
    bounded = ta.validate_python({"lower": 1, "upper": 5, "lower_inc": True, "upper_inc": False})
    assert (
        repr(empty_r),
        hash(empty_r),
        empty_r == "not-a-range",
        ta.validate_python({"empty": True}),
        bounded,
    ) == ("Range(empty=True)", hash(Range(empty=True)), False, empty_r, Range(1, 5))
    expected_dump = {"lower": 1, "upper": 5, "lower_inc": True, "upper_inc": False, "empty": False}
    assert ta.dump_python(bounded) == expected_dump
    assert pyd_m._serialize_slot_val(Range(1, 5)) == expected_dump
    val_m.validate_schema_set([Guest, Guest])

    prefix = "VeryLongPostgreSQLTableNameCollisionPrefixExceedingSixtyThreeBytes"
    cls_a = type(
        f"{prefix}Alpha",
        (pgd.Table,),
        {
            "__annotations__": {f"{idents_m.to_snake_case(f'{prefix}Alpha')}_id": pgd.Col[int]},
            f"{idents_m.to_snake_case(f'{prefix}Alpha')}_id": pgd.pk(),
        },
        schema="core",
    )
    cls_b = type(
        f"{prefix}Beta",
        (pgd.Table,),
        {
            "__annotations__": {f"{idents_m.to_snake_case(f'{prefix}Beta')}_id": pgd.Col[int]},
            f"{idents_m.to_snake_case(f'{prefix}Beta')}_id": pgd.pk(),
        },
        schema="core",
    )
    with pytest.raises(SchemaLintError, match="63-byte table name collision"):
        val_m.validate_schema_set([cls_a, cls_b])

    assert (
        fk_lint_m._not_null_guarded_cols(Guest.phone.is_null().node),
        fk_lint_m._not_null_guarded_cols((Guest.phone == "x").node),
        fk_lint_m._not_null_guarded_cols(Guest.phone.is_not_null().node),
    ) == (frozenset(), frozenset(), frozenset({"phone"}))
    with pytest.raises(SchemaLintError, match="UNIQUE on nullable column"):

        class BadNullGuard(pgd.Table, schema="core"):
            bad_null_guard_id: pgd.Col[int] = pgd.pk()
            nick: pgd.Col[str | None] = pgd.col(default=None)

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (pgd.Index(cls.nick, unique=True, where=cls.nick.is_null()),)
