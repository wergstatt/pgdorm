"""Remaining targeted branch-coverage unit tests for `pgdorm.model`."""

import importlib
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

import pytest

import pgdorm as pgd
from pgdorm.enums import IndexMethod, OnDelete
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

pytestmark = pytest.mark.unit


def _mod(name: str) -> Any:
    return importlib.import_module(f"pgdorm.model.{name}")


@pytest.mark.negative_guardrail
def test_remaining_model_branches() -> None:
    ast_m = _mod("_expr._ast")
    ddl_m = _mod("_expr._ddl_sql")
    fts_m = _mod("_expr._fts_builders")
    domain_m = _mod("_expr._expr_domain")
    arith_m = _mod("_expr._expr_ops")
    idents_m = _mod("_expr._idents")
    setting_m = _mod("_expr._setting")
    col_m = _mod("_fields._col")
    ext_m = _mod("_rules._ext")
    fk_m = _mod("_rules._fk_lint")
    ir_m = _mod("_rules._ir")
    res_m = _mod("_rules._resolve")
    val_m = _mod("_rules._validate")
    sti_m = _mod("_schema._sti")
    tt_m = _mod("_schema._type_table")
    tb_m = _mod("_schema._table_build")
    erd_m = _mod("_schema._erd")
    pyd_m = _mod("_schema._pydantic")

    # _expr/_fts_builders.ts_headline directly + empty/non-empty template strings
    hl_full = fts_m.ts_headline(
        Guest.first_name, fts_m.plainto_tsquery("a"), config="english", options="MaxWords=5"
    )
    assert "ts_headline" in hl_full.to_ddl_sql()
    hl_min = fts_m.ts_headline(Guest.first_name, fts_m.plainto_tsquery("a"))
    assert "ts_headline" in hl_min.to_ddl_sql()
    assert "concat" in fts_m.concat_template(t"{Guest.first_name}").to_ddl_sql()

    # _expr/_ddl_sql: LikeNode without escape + UnaryOpNode walk
    c_a = ast_m.ColNode(table="t", name="a", pg_type="int8")
    lit_s = ast_m.LitNode(value="x", pg_type="text")
    assert "LIKE" in ddl_m.to_ddl_sql(ast_m.LikeNode(expr=c_a, pattern=lit_s))
    assert len(ddl_m._walk_nodes(ast_m.UnaryOpNode(op="-", operand=c_a))) == 2

    # _expr/_expr_domain: bad _as_expr_node / bad asc / non-sequence inputs
    class _BadNodeObj:
        def _as_expr_node(self) -> object:
            return 123

        def asc(self) -> object:
            return 123

    with pytest.raises(TypeError, match="PARTITION BY"):
        domain_m._as_node_item(_BadNodeObj())
    with pytest.raises(TypeError, match="PARTITION BY"):
        domain_m._normalize_partition_by(42)
    with pytest.raises(TypeError, match="ORDER BY"):
        domain_m._as_order_item(_BadNodeObj())
    with pytest.raises(TypeError, match="ORDER BY"):
        domain_m._normalize_order_by(42)

    # _expr/_expr_ops, _expr_arith, _pg_markers, _setting
    assert "@>" in Booking.stay.contains(Range(date(2026, 1, 1), date(2026, 1, 2))).to_ddl_sql()
    assert arith_m.to_expr_node({"x": 1}, expected_pg_type=None)[0].pg_type == "jsonb"
    assert arith_m.to_expr_node([1, 2], expected_pg_type=None)[0].pg_type == "jsonb"
    with pytest.raises(TypeError, match="Extension"):
        IndexAccessMethod("hnsw", extension="bad")  # ty: ignore[invalid-argument-type]

    class _ArrDec(TypeDecorator[list[str], list[str]]):
        impl = "text[]"

    assert setting_m.SlotBinder(type_decorator=_ArrDec(), is_array=True).elementwise is False

    # _fields/_col, _specifiers
    assert col_m.BoundCol.to(Guest.email, "a").value == "a"
    types_m = _mod("_expr._types")
    defaults_m = _mod("_expr._defaults")
    col_no_bind = col_m.Col(
        name="x",
        resolved=types_m.ResolvedType(
            pg_type="text", py_type=str, nullable=False, type_decorator=object()
        ),
        spec=defaults_m._FieldSpec(is_jsonb=True),
        owner=Guest,
    )
    assert col_no_bind._bind_value("v") == "v"
    assert col_no_bind._validate_col_value(None) is None
    g_inst = Guest(email="a@b.c", first_name="A", last_name="B")
    col_no_bind._slot_name = "_col_email"
    col_no_bind._bit = 0
    col_no_bind.__set__(g_inst, "z")

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _MiniDc:
        k: int

    assert pgd.discriminator(Species.pk).discriminator_target is Species

    # _rules/_constraints, _partitions, _ext, _fk_lint, _resolve, _validate
    with pytest.raises(TypeError):
        Index.asc("bad")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError):
        Index.desc("bad")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError):
        TemporalUnique(Guest.email, range="bad")  # ty: ignore[unknown-argument]
    with pytest.raises(TypeError):
        ForeignKey((Booking.primary_guest_id,), (Guest.guest_id,), on_delete=SetNull("bad"))  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValueError, match="empty"):
        PartitionBounds.range((1,), ())
    assert len(ext_m._flatten_table_args((Region, Registry(Dormitory), [Room], 42))) == 4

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
        "guest",
        fake_fk,
        [],
        {idents_m.auto_ix_ident("guest", ("email",), using="gist")},
    )
    fk_m._append_btree_auto_fk_index(
        "guest",
        fake_fk,
        Guest.__pg_columns__,
        {idents_m.auto_ix_ident("guest", ("email",))},
        set(),
        [],
    )

    op_ext = pgd.InfixOp("&&", returns=bool, extension=Extension("btree_gist"))
    op_no_ext = pgd.InfixOp("&&", returns=bool)
    exts_out: list[Extension] = []
    res_m._resolve_exclude_item(
        Booking,
        Exclude((Booking.stay, op_ext), using=IndexMethod.GIST),
        Booking.__pg_columns__,
        "booking",
        exts_out,
    )
    res_m._resolve_exclude_item(
        Booking,
        Exclude((Booking.stay, op_no_ext), using=IndexMethod.GIST),
        Booking.__pg_columns__,
        "booking",
        exts_out,
    )
    assert exts_out == [Extension("btree_gist")]
    with pytest.raises(SchemaLintError):
        res_m._apply_partition_by(
            Guest,
            pgd.PartitionBy(strategy=pgd.enums.PartitionStrategy.RANGE, columns=("no_such_col",)),
            Guest.__pg_columns__,
            res_m._ResolveBag(),
        )
    res_m._dispatch_constraint(
        Guest,
        object(),
        Guest.__pg_columns__,
        "guest",
        res_m._ResolveBag(),
    )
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

    # _schema/_sti, _type_table, _table_build, _meta_opts, _meta_build, _erd, _pydantic, _dto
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
    vfk = sti_m._resolve_variant_fk(
        "booking",
        ForeignKey((Booking.primary_guest_id,), (Guest.guest_id,), on_delete=OnDelete.RESTRICT),
    )
    assert vfk.ref_table == "guest"

    class _FakeVariant:
        @classmethod
        def __constraints__(cls) -> tuple[object, ...]:
            return (
                ForeignKey(
                    (Booking.primary_guest_id,), (Guest.guest_id,), on_delete=OnDelete.RESTRICT
                ),
            )

    _, _, vfks, _ = sti_m._collect_variant_constraints(_FakeVariant, Booking, "d", 1)
    assert len(vfks) == 1

    class _BadVariant:
        @classmethod
        def __constraints__(cls) -> tuple[object, ...]:
            return ("not-a-constraint",)

    with pytest.raises(TypeError, match="Unsupported constraint"):
        sti_m._collect_variant_constraints(_BadVariant, Booking, "d", 1)

    sp_a = Species.alias("sp_b")
    assert sp_a.species_type_id.table_alias == "sp_b"
    assert tt_m._compute_member_codes(Species, None, {1: "c1", "FOREST": "c2"})[1] == "c1"
    with pytest.raises(SchemaLintError):

        class _BadTtMember(pgd.TypeTable, schema="public"):
            code = 1

    class _AbsTt(pgd.TypeTable, abstract=True, schema="public", code_fn=str.lower):
        pass

    with pytest.raises(TypeError, match="abstract TypeTable"):
        _AbsTt._to_ir_spec()
    with pytest.raises(SchemaLintError):

        class _BadConstraintsMethod(pgd.Table, schema="public"):
            bad_constraints_method_id: pgd.Col[int] = pgd.pk()

            def __constraints__(self) -> tuple[object, ...]:  # ty: ignore[incompatible-method-override]
                return ()

    with pytest.raises(TypeError, match="unexpected Table keyword"):

        class _BadKwTable(pgd.Table, schema="public", bogus_kw=1):
            bad_kw_table_id: pgd.Col[int] = pgd.pk()

    with pytest.raises(SchemaLintError, match="variant="):

        class _BadVariantRoot(pgd.Table, schema="public", variant=Species.SAVANNA):
            bad_variant_root_id: pgd.Col[int] = pgd.pk()

    assert (
        erd_m._render_edges(
            [
                (("core", "region"), ("core", "region")),
                (("core", "missing"), ("core", "region")),
            ],
            {},
        )
        == []
    )
    c_pay = Create(Payment, booking_id=1, amount=Decimal("1.00"), payment_method_type_id=999)
    assert type(c_pay.to_model()) is Payment

    # Final 9 statements / 16 branches across all 56 model/ files
    part_m = _mod("_rules._partitions")
    opts_m = _mod("_schema._meta_build")
    assert "concat" in fts_m.concat_template(t"hi {Guest.first_name}").to_ddl_sql()
    with pytest.raises(TypeError, match=r"contains\(\) expects a str substring"):
        Guest.first_name.contains(123)
    amenities_any: Any = Room.amenities
    with pytest.raises(TypeError, match=r"contains\(\) expects a str substring"):
        amenities_any.contains(["wifi"], case_sensitive=False)
    assert "LIKE" in pgd.func("lower", Guest.first_name).contains("abc").to_ddl_sql()
    assert "@>" in pgd.func("coalesce", Room.amenities, Room.amenities).contains(["a"]).to_ddl_sql()
    assert arith_m.to_expr_node(_MiniDc(k=1), expected_pg_type=None)[0].pg_type == "jsonb"
    with pytest.raises(TypeError, match="Extension"):
        pgd.InfixOp("&&", returns=bool, extension="bad")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError):
        TemporalUnique(Guest.email, "bad")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError):
        ForeignKey(("bad",), (Guest.guest_id,), on_delete=OnDelete.RESTRICT)  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError):
        ForeignKey((Booking.primary_guest_id,), ("bad",), on_delete=OnDelete.RESTRICT)  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValueError, match="empty"):
        part_m._format_range_bound((), allow_naive=False)
    assert ext_m._flatten_table_args((type("_BadReg", (), {"tables": 123})(),)) == []
    tb_m._reject_inline_constraint_or_policy("T", "x", ())
    tb_m._reject_inline_constraint_or_policy("T", "x", (1, 2))

    class _BadFilterPlain:
        def __default_filter__(self) -> None:
            return None

    with pytest.raises(SchemaLintError, match="__default_filter__"):
        tb_m.resolve_default_filters(_BadFilterPlain)

    assert opts_m.extract_inherited_meta((Guest, Guest)).order == list(Guest.__pg_column_order__)

    # _sti.py: variant with 0 own cols, bare TableConstraint, duplicate index dedup
    ti_m = _mod("_rules._table_info")

    class _EmptyStiRoot:
        __pg_meta__ = ti_m.TableInfo(
            is_table=True,
            table="empty_sti",
            inheritance=ir_m.DiscriminatedRootInfo(discriminator_col="d", type_table=Species),
            variants={Species.SAVANNA: object},
            variant_own_cols={Species.SAVANNA: ()},
            variant_required_cols={Species.SAVANNA: ()},
        )

    assert len(sti_m.build_sti_inheritance_checks(_EmptyStiRoot)) == 1
    with pytest.raises(TypeError, match="Expected a pgdorm Table"):
        ti_m.table_info(object())

    class _BareConVariant:
        @classmethod
        def __constraints__(cls) -> tuple[object, ...]:
            return (pgd.TableConstraint(),)

    assert sti_m._collect_variant_constraints(_BareConVariant, Booking, "d", 1) == ([], [], [], [])
    dup_ix = ir_m.ResolvedIndex(name="ix_dup", columns=("email",))
    assert len(sti_m._merge_unique_indexes((dup_ix,), [dup_ix])) == 1
    assert len(sti_m._merge_unique_fks((fake_fk,), [fake_fk])) == 1

    assert pyd_m._serialize_slot_val(pgd.Point(1, 2)) == "(1.0,2.0)"
    assert pyd_m._serialize_slot_val([pgd.Point(1, 2)]) == ["(1.0,2.0)"]
    assert (
        type(
            pyd_m._instantiate_validated_table(
                Payment,
                {"booking_id": 1, "amount": Decimal("1.00"), "payment_method_type_id": 999},
            )
        )
        is Payment
    )
    with pytest.raises(SchemaLintError, match="collides with reserved attribute"):
        tt_m._build_member_lookup(Species, [type("_M", (), {"name": "code", "value": 1})()])
    assert tt_m._resolve_tt_class_options("T", (object, _AbsTt, _AbsTt), {})[0] == "public"


@pytest.mark.negative_guardrail
def test_schema_rls_nullable_unique_typetable_sti_and_registry_guardrails() -> None:
    from typing import Annotated

    from pydantic import Field, ValidationError

    from pgdorm.enums import IndexOrder
    from tests.test_support.model_fixtures import ClickPayload, ViewPayload

    # 1. rls=False combined with force_rls=True must raise SchemaLintError
    with pytest.raises(SchemaLintError, match=r"force_rls=True.*requires.*rls=True"):

        class BadForceRls(pgd.Table, schema="core", rls=False, force_rls=True):
            bad_force_rls_id: pgd.Col[int] = pgd.pk()

    # 2. Nullable UNIQUE partial-index guard must inspect AST, not substring match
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
                    cls.email,
                    unique=True,
                    where=cls.email.is_not_null() & cls.active.is_true(),
                ),
            )

    assert len(ConjunctionUniqueOk.__pg_meta__.resolved_indexes) == 1

    # 3. TypeTable rejects unknown kwargs and wrong option types
    with pytest.raises(TypeError, match="unexpected TypeTable keyword"):

        class BadKwType(pgd.TypeTable, schema="core", bogus=True):
            A = 1

    with pytest.raises(TypeError, match="`schema=` must be a str"):

        class BadSchemaType(pgd.TypeTable, schema=123):
            A = 1

    with pytest.raises(TypeError, match="`code_fn=` must be callable"):

        class BadCodeFnType(pgd.TypeTable, schema="core", code_fn=123):
            A = 1

    with pytest.raises(TypeError, match="`codes=` must be a Mapping"):

        class BadCodesType(pgd.TypeTable, schema="core", codes=123):
            A = 1

    with pytest.raises(TypeError, match="comment must be str or None"):

        class BadCommentType(pgd.TypeTable, schema="core", comment=123):
            A = 1

    # 4. Nullable Annotated discriminated union preserves Field(discriminator=...) in pg.jsonb()
    type _NullableEvent = Annotated[ClickPayload | ViewPayload | None, Field(discriminator="kind")]
    res_disc = pgd.model.resolve_jsonb_type(pgd.Col[_NullableEvent], col_origin=pgd.Col)
    assert res_disc.nullable is True
    dec: Any = res_disc.type_decorator
    assert isinstance(dec.validate_value({"kind": "click", "target": "btn"}), ClickPayload)
    with pytest.raises(ValidationError):
        dec.validate_value({"kind": "unknown"})

    # 5. STI rollback safety (no existing.fk leak on failed variant) + constraint metadata
    class StiKindType(pgd.TypeTable, schema="core"):
        ONE = 1
        TWO = 2
        THREE = 3

    class StiRoot(pgd.Table, schema="core"):
        sti_root_id: pgd.Col[int] = pgd.pk()
        sti_kind_type_id: pgd.Col[StiKindType] = pgd.discriminator(StiKindType)

    am_ext = pgd.Extension("pg_trgm")
    custom_am = pgd.IndexAccessMethod("custom_trgm", extension=am_ext)
    plain_am = pgd.IndexAccessMethod("plain_am")

    class StiVarOne(StiRoot, variant=StiKindType.ONE):
        guest_id: pgd.Col[int | None] = pgd.col(default=None)
        code: pgd.Col[str | None] = pgd.col(default=None)
        inline_code: pgd.Col[str | None] = pgd.col(
            default=None, unique=pgd.enums.UniqueNulls.NOT_DISTINCT
        )
        handle: pgd.Col[
            Annotated[str, pgd.CustomType("citext", extension=pgd.Extension("citext"))] | None
        ] = pgd.col(default=None)

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (
                pgd.Check(cls.sti_root_id > 0, enforced=False, name="ck_var_one_pos"),
                pgd.Unique(cls.code, nulls=pgd.enums.UniqueNulls.NOT_DISTINCT, name="uq_svar_code"),
                pgd.Index(
                    cls.code,
                    unique=pgd.enums.UniqueNulls.NOT_DISTINCT,
                    name="ix_svar_code",
                ),
                pgd.Index(cls.code, using=custom_am, name="ix_svar_am"),
                pgd.Index(cls.code, using=plain_am, name="ix_svar_plain_am"),
                pgd.Index(
                    pgd.Index.desc(cls.guest_id),
                    pgd.func("abs", cls.sti_root_id),
                    name="ix_var_one_guest",
                ),
            )

    assert any(
        c.name == "ck_var_one_pos" and not c.enforced for c in StiRoot.__pg_meta__.resolved_checks
    )
    ix_by_name = {ix.name: ix for ix in StiRoot.__pg_meta__.resolved_indexes}
    var_ix = ix_by_name["ix_var_one_guest"]
    assert var_ix.columns == ("guest_id", "abs(sti_root_id)")
    assert var_ix.column_orders == (IndexOrder.DESC, IndexOrder.ASC)
    assert var_ix.exprs == (None, "abs(sti_root_id)")
    assert ix_by_name["uq_svar_code"].nulls_not_distinct is True
    assert ix_by_name["ix_svar_code"].nulls_not_distinct is True
    assert ix_by_name["ix_svar_am"].using == "custom_trgm"
    assert ix_by_name["ix_svar_plain_am"].using == "plain_am"
    inline_uq = next(
        ix for ix in StiRoot.__pg_meta__.resolved_indexes if ix.columns == ("inline_code",)
    )
    assert inline_uq.nulls_not_distinct is True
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

    # 6. FrozenRegistry.get(name) without schema= rejects cross-schema ambiguity & schemas() dedups
    def _mk_shared(sch: str) -> type[pgd.Table]:
        class SharedTbl(pgd.Table, schema=sch):
            shared_tbl_id: pgd.Col[int] = pgd.pk()

        return SharedTbl

    class OtherAlpha(pgd.Table, schema="alpha"):
        other_alpha_id: pgd.Col[int] = pgd.pk()

    dup_a = _mk_shared("alpha")
    dup_b = _mk_shared("beta")
    reg_amb = Registry(dup_a, OtherAlpha, dup_b)
    assert reg_amb.schemas() == ("alpha", "beta")
    assert Registry().schemas() == ()
    assert Registry().schemas(default_schema="app") == ("app",)
    freg_amb = reg_amb.freeze()
    assert freg_amb.schemas() == ("alpha", "beta")
    assert freg_amb.get("shared_tbl", schema="alpha") is dup_a
    assert freg_amb.get("shared_tbl", schema="beta") is dup_b
    with pytest.raises(ValueError, match="Ambiguous table name"):
        freg_amb.get("shared_tbl")


def test_model_range_decorator_builtins_and_truncation_guards() -> None:
    from typing import Annotated

    from pydantic import TypeAdapter

    builtins_m = importlib.import_module("pgdorm.model._expr._builtins")
    pg_type_m = importlib.import_module("pgdorm.model._expr._pg_values")
    pyd_m = importlib.import_module("pgdorm.model._schema._pydantic")
    types_m = importlib.import_module("pgdorm.model._expr._types")
    validate_m = importlib.import_module("pgdorm.model._rules._validate")

    # _pg_type.py: custom: prefix stripping in is_forbidden_json_pg_type
    assert pg_type_m.is_forbidden_json_pg_type("custom:jsonb") is True
    assert pg_type_m.is_forbidden_json_pg_type("custom:citext") is False

    assert len(builtins_m.builtin_functions()) > 0
    assert "set_config" in builtins_m.session_mutating_builtins()

    # Range hash, repr, eq, and Pydantic dict validation & serialization
    empty_r: Range[int] = Range(empty=True)
    assert repr(empty_r) == "Range(empty=True)"
    assert hash(empty_r) == hash(Range(empty=True))
    assert (empty_r == "not-a-range") is False
    ta: TypeAdapter[Range[int]] = TypeAdapter(Range[int])
    assert ta.validate_python({"empty": True}) == empty_r
    bounded_r = ta.validate_python({"lower": 1, "upper": 5, "lower_inc": True, "upper_inc": False})
    assert bounded_r == Range(1, 5)
    assert ta.dump_python(bounded_r) == {
        "lower": 1,
        "upper": 5,
        "lower_inc": True,
        "upper_inc": False,
        "empty": False,
    }
    assert pyd_m._serialize_slot_val(Range(1, 5)) == {
        "lower": 1,
        "upper": 5,
        "lower_inc": True,
        "upper_inc": False,
        "empty": False,
    }

    # _types.py: TypeDecorator with invalid impl raises SchemaLintError
    class _BadImplDec(TypeDecorator[str, str]):
        impl = "not a pg type!!!"

        def to_wire(self, value: str) -> str:
            return value

        def from_wire(self, value: str) -> str:
            return value

    with pytest.raises(SchemaLintError, match=r"Invalid TypeDecorator\.impl"):
        types_m.resolve_pg_type(Annotated[str, _BadImplDec()])

    # _validate.py: duplicate root dedup
    validate_m.validate_schema_set([Guest, Guest])


@pytest.mark.negative_guardrail
def test_validate_rejects_63_byte_table_name_collision() -> None:
    idents_m = importlib.import_module("pgdorm.model._expr._idents")
    validate_m = importlib.import_module("pgdorm.model._rules._validate")

    prefix = "VeryLongPostgreSQLTableNameCollisionPrefixExceedingSixtyThreeBytes"
    name_a = f"{prefix}Alpha"
    name_b = f"{prefix}Beta"
    pk_a = f"{idents_m.to_snake_case(name_a)}_id"
    pk_b = f"{idents_m.to_snake_case(name_b)}_id"
    cls_a = type(
        name_a,
        (pgd.Table,),
        {"__annotations__": {pk_a: pgd.Col[int]}, pk_a: pgd.pk()},
        schema="core",
    )
    cls_b = type(
        name_b,
        (pgd.Table,),
        {"__annotations__": {pk_b: pgd.Col[int]}, pk_b: pgd.pk()},
        schema="core",
    )
    with pytest.raises(SchemaLintError, match="63-byte table name collision"):
        validate_m.validate_schema_set([cls_a, cls_b])


@pytest.mark.negative_guardrail
def test_nullable_unique_rejects_is_null_and_non_not_null_where_predicates() -> None:
    fk_lint_m = importlib.import_module("pgdorm.model._rules._fk_lint")
    assert fk_lint_m._not_null_guarded_cols(Guest.phone.is_null().node) == frozenset()
    assert fk_lint_m._not_null_guarded_cols((Guest.phone == "x").node) == frozenset()
    assert fk_lint_m._not_null_guarded_cols(Guest.phone.is_not_null().node) == frozenset({"phone"})

    with pytest.raises(SchemaLintError, match="UNIQUE on nullable column"):

        class BadNullGuard(pgd.Table, schema="core"):
            bad_null_guard_id: pgd.Col[int] = pgd.pk()
            nick: pgd.Col[str | None] = pgd.col(default=None)

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (pgd.Index(cls.nick, unique=True, where=cls.nick.is_null()),)
