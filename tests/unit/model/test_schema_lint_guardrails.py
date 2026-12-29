"""Unit tests for Table namespace, mixin, identifier-length, and uniqueness lint guardrails."""

import annotationlib
from typing import Any

import pytest

import pgdorm as pgd
from pgdorm.errors import SchemaLintError

pytestmark = pytest.mark.unit


def test_forbidden_sqlalchemy_and_django_attributes_rejected() -> None:
    with pytest.raises(SchemaLintError, match=r"`__tablename__`.*snake_case"):

        class WithTablename(pgd.Table, schema="app"):
            __tablename__ = "notes"
            with_tablename_id: pgd.Col[int] = pgd.pk()

    with pytest.raises(SchemaLintError, match=r"`__table_args__`.*__constraints__"):

        class WithTableArgs(pgd.Table, schema="app"):
            __table_args__ = ()
            with_table_args_id: pgd.Col[int] = pgd.pk()

    with pytest.raises(SchemaLintError, match=r"class Meta.*__constraints__.*|schema="):

        class WithDjangoMeta(pgd.Table, schema="app"):
            with_django_meta_id: pgd.Col[int] = pgd.pk()

            class Meta:
                db_table = "notes"

    with pytest.raises(SchemaLintError, match=r"`__indexes__`.*pgd\.Index"):

        class WithIndexes(pgd.Table, schema="app"):
            __indexes__ = ()
            with_indexes_id: pgd.Col[int] = pgd.pk()

    with pytest.raises(SchemaLintError, match=r"`__checks__`.*pgd\.Check"):

        class WithChecks(pgd.Table, schema="app"):
            __checks__ = ()
            with_checks_id: pgd.Col[int] = pgd.pk()


def test_misspelled_and_unknown_dunder_attributes_rejected() -> None:
    with pytest.raises(
        SchemaLintError, match=r"`__defaultfilter__`.*did you mean `__default_filter__`"
    ):

        class BadDefaultFilterTypo(pgd.Table, schema="app"):
            bad_default_filter_typo_id: pgd.Col[int] = pgd.pk()
            active: pgd.Col[bool]

            @classmethod
            def __defaultfilter__(cls) -> pgd.Expr[bool]:
                return cls.active

    with pytest.raises(SchemaLintError, match=r"`__constraint__`.*did you mean `__constraints__`"):

        class BadConstraintTypo(pgd.Table, schema="app"):
            bad_constraint_typo_id: pgd.Col[int] = pgd.pk()

            @classmethod
            def __constraint__(cls) -> tuple[pgd.TableConstraint, ...]:
                return ()

    with pytest.raises(SchemaLintError, match=r"unknown dunder attribute `__custom_mystery__`"):

        class UnknownDunder(pgd.Table, schema="app"):
            __custom_mystery__ = 123
            unknown_dunder_id: pgd.Col[int] = pgd.pk()


def test_standard_python_and_pgdorm_dunders_remain_accepted() -> None:
    from tests.test_support.model_schema_fixtures import PythonDunderTable

    row = PythonDunderTable(label="hello")
    assert str(row) == "PythonDunderTable:hello"
    assert PythonDunderTable.__doc__ == "Standard Python dunders stay accepted."


def test_non_table_mixin_with_columns_or_without_slots_rejected() -> None:
    from datetime import datetime

    class StampedMixin:
        created_at: pgd.Col[datetime] = pgd.created_at()

    with pytest.raises(
        SchemaLintError, match=r"StampedMixin declares columns.*pgd\.Table, abstract=True"
    ):

        class ThemeFromStamped(StampedMixin, pgd.Table, schema="app"):
            theme_from_stamped_id: pgd.Col[int] = pgd.pk()

    class ColOnlyMixin:
        __slots__ = ()
        tag: pgd.Col[str]

    with pytest.raises(
        SchemaLintError, match=r"ColOnlyMixin declares columns.*pgd\.Table, abstract=True"
    ):

        class ThemeFromColOnly(ColOnlyMixin, pgd.Table, schema="app"):
            theme_from_col_only_id: pgd.Col[int] = pgd.pk()

    def _deferred_annotate(fmt: annotationlib.Format) -> dict[str, object]:
        if fmt is annotationlib.Format.VALUE:
            raise NameError("UndefinedTypeForForwardRef")
        return {"note": pgd.Col[int]}

    class ForwardRefColMixin:
        __slots__ = ()
        __annotate__ = staticmethod(_deferred_annotate)

    with pytest.raises(SchemaLintError, match=r"ForwardRefColMixin declares columns"):

        class ThemeFromForwardRef(ForwardRefColMixin, pgd.Table, schema="app"):
            theme_from_forward_ref_id: pgd.Col[int] = pgd.pk()

    class UnslottedMethodMixin:
        def helper(self) -> str:
            return "ok"

    with pytest.raises(
        SchemaLintError, match=r"UnslottedMethodMixin must define `__slots__ = \(\)`"
    ):

        class ThemeFromUnslotted(UnslottedMethodMixin, pgd.Table, schema="app"):
            theme_from_unslotted_id: pgd.Col[int] = pgd.pk()

    class DictSlotMixin:
        __slots__ = ("__dict__",)

    with pytest.raises(SchemaLintError, match=r"DictSlotMixin must define `__slots__ = \(\)`"):

        class ThemeFromDictSlot(DictSlotMixin, pgd.Table, schema="app"):  # ty: ignore[instance-layout-conflict]
            theme_from_dict_slot_id: pgd.Col[int] = pgd.pk()

    class SubOfUnslotted(UnslottedMethodMixin):
        __slots__ = ()

    with pytest.raises(
        SchemaLintError, match=r"UnslottedMethodMixin must define `__slots__ = \(\)`"
    ):

        class ThemeFromTransitiveUnslotted(SubOfUnslotted, pgd.Table, schema="app"):
            theme_from_transitive_unslotted_id: pgd.Col[int] = pgd.pk()


@pytest.mark.negative_guardrail
def test_slotted_method_mixin_protocol_and_generic_keep_working() -> None:
    from typing import Protocol

    from tests.test_support.model_schema_fixtures import ProtoMixinTable, SlottedMixinTable

    assert ProtoMixinTable.__pg_abstract__ is True
    row = SlottedMixinTable(label="hello")
    assert row.upper_label() == "HELLO"
    assert not hasattr(row, "__dict__")
    typo_attr = "nmae"
    with pytest.raises(AttributeError):
        setattr(row, typo_attr, "x")

    # Slotted Protocol with implemented Col[str] on concrete Table keeps zero __dict__
    class ConcreteProtoItem(ProtoMixinTable, schema="ext"):
        concrete_proto_item_id: pgd.Col[int] = pgd.pk()
        label: pgd.Col[str]

    proto_row = ConcreteProtoItem(label="ok")
    assert proto_row.label == "ok"
    assert not hasattr(proto_row, "__dict__")

    # Concrete Table omitting a Col[...] declared on a Protocol ancestor raises SchemaLintError
    with pytest.raises(
        SchemaLintError, match=r"missing column\(s\) \['label'\].*Protocol base HasLabelProto"
    ):

        class MissingProtoColItem(ProtoMixinTable, schema="ext"):
            missing_proto_col_item_id: pgd.Col[int] = pgd.pk()

    # User-defined Protocol without __slots__ = () or assigning field specifiers is rejected
    class TableProtoMeta(type(pgd.Table), type(Protocol)):
        pass

    class UnslottedProto(Protocol):
        def tag(self) -> str:
            return "t"

    with pytest.raises(
        SchemaLintError, match=r"Protocol base UnslottedProto must define `__slots__ = \(\)`"
    ):

        class BadUnslottedProtoTbl(
            UnslottedProto, pgd.Table, schema="app", metaclass=TableProtoMeta
        ):
            bad_unslotted_proto_tbl_id: pgd.Col[int] = pgd.pk()

    class FieldSpecProto(Protocol):
        __slots__ = ()
        title: pgd.Col[str] = pgd.col(default="x")

    with pytest.raises(
        SchemaLintError, match=r"Protocol base FieldSpecProto declares field specifiers"
    ):

        class BadFieldSpecProtoTbl(
            FieldSpecProto, pgd.Table, schema="app", metaclass=TableProtoMeta
        ):
            bad_field_spec_proto_tbl_id: pgd.Col[int] = pgd.pk()
            title: pgd.Col[str]


def test_63_byte_identifier_limit_accepted_at_63_and_rejected_at_64() -> None:
    from tests.test_support.model_schema_fixtures import (
        MaxLenBoundaryTable,
        ReadOnlyUtf8Boundary,
    )

    assert len(("a" * 63).encode("utf-8")) == 63
    assert len(("ä" * 31 + "x").encode("utf-8")) == 63
    assert ("a" * 63) in MaxLenBoundaryTable.__pg_columns__
    assert ("ä" * 31 + "x") in ReadOnlyUtf8Boundary.__pg_columns__

    # 64-byte ASCII column on managed table
    col64 = "c" * 64
    with pytest.raises(SchemaLintError, match=rf"Over64Col.*{col64}.*63-byte"):
        type(
            "Over64Col",
            (pgd.Table,),
            {
                "__annotations__": {"over64_col_id": pgd.Col[int], col64: pgd.Col[str]},
                "over64_col_id": pgd.pk(),
            },
            schema="app",
        )

    # 64-byte column on read_only=True table (ASCII and 2-byte UTF-8 letters)
    with pytest.raises(SchemaLintError, match=r"Over64Ro.*63-byte"):
        type(
            "Over64Ro",
            (pgd.Table,),
            {
                "__annotations__": {"over64_ro_id": pgd.Col[int], "r" * 66: pgd.Col[str]},
                "over64_ro_id": pgd.pk(),
            },
            schema="ext",
            read_only=True,
        )

    utf8_64 = "ä" * 32  # 32 chars, 64 UTF-8 bytes
    assert len(utf8_64) == 32
    assert len(utf8_64.encode("utf-8")) == 64
    with pytest.raises(SchemaLintError, match=rf"Over64Utf8Ro.*{utf8_64}.*64 bytes.*63-byte"):
        type(
            "Over64Utf8Ro",
            (pgd.Table,),
            {
                "__annotations__": {"over64_utf8_ro_id": pgd.Col[int], utf8_64: pgd.Col[str]},
                "over64_utf8_ro_id": pgd.pk(),
            },
            schema="ext",
            read_only=True,
        )

    # 64-byte table name (managed and read_only)
    long_cls = "A" + "b" * 63
    with pytest.raises(SchemaLintError, match=r"table name.*64 bytes.*63-byte"):
        type(
            long_cls,
            (pgd.Table,),
            {"__annotations__": {"id": pgd.Col[int]}, "id": pgd.pk()},
            schema="ext",
            read_only=True,
        )

    # 64-byte explicit constraint name and index name (ASCII and 2-byte UTF-8)
    with pytest.raises(SchemaLintError, match=r"LongConName.*constraint name.*64 bytes.*63-byte"):

        class LongConName(pgd.Table, schema="app"):
            long_con_name_id: pgd.Col[int] = pgd.pk()
            code: pgd.Col[str]

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (pgd.Unique(cls.code, name="u" * 64),)

    with pytest.raises(SchemaLintError, match=r"LongIdxName.*index name.*64 bytes.*63-byte"):

        class LongIdxName(pgd.Table, schema="app"):
            long_idx_name_id: pgd.Col[int] = pgd.pk()
            code: pgd.Col[str]

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (pgd.Index(cls.code, name="ä" * 32),)

    # TypeTable > 63-byte name / PK column name
    with pytest.raises(SchemaLintError, match=r"63-byte"):

        class VeryLongLongLongLongLongLongLongLongLongLongLongLongLongLongType(
            pgd.TypeTable, schema="app"
        ):
            A = 1


def test_duplicate_unique_rules_rejected() -> None:
    with pytest.raises(SchemaLintError, match=r"DupInlineUnique\.code.*duplicate unique rule"):

        class DupInlineUnique(pgd.Table, schema="app"):
            dup_inline_unique_id: pgd.Col[int] = pgd.pk()
            code: pgd.Col[str | None] = pgd.col(unique=pgd.enums.UniqueNulls.DISTINCT)

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (pgd.Unique(cls.code, nulls=pgd.enums.UniqueNulls.NOT_DISTINCT),)

    with pytest.raises(SchemaLintError, match=r"DupTableUnique.*duplicate `pgd\.Unique\(code\)`"):

        class DupTableUnique(pgd.Table, schema="app"):
            dup_table_unique_id: pgd.Col[int] = pgd.pk()
            code: pgd.Col[str | None]

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (
                    pgd.Unique(cls.code, nulls=pgd.enums.UniqueNulls.DISTINCT),
                    pgd.Unique(cls.code, nulls=pgd.enums.UniqueNulls.NOT_DISTINCT),
                )


def test_top_level_alias_supports_shadowed_alias_column_and_system_cols_rejected() -> None:
    from tests.test_support.dorm import Guest, SpeciesType
    from tests.test_support.model_schema_fixtures import ModelAlias

    # Top-level pgd.alias works on tables shadowing Table.alias(), regular Tables, and TypeTables
    other = pgd.alias(ModelAlias, "other")
    other_raw: Any = other
    assert isinstance(other_raw, pgd.model.TableAlias)
    assert other_raw.alias_name == "other"
    assert other.alias.name == "alias"
    assert other.alias.table_alias == "other"

    g_alias: Any = pgd.alias(Guest, "g2")
    assert isinstance(g_alias, pgd.model.TableAlias)
    assert g_alias.alias_name == "g2"
    g3_alias: Any = Guest.alias("g3")
    assert isinstance(g3_alias, pgd.model.TableAlias)
    assert g3_alias.alias_name == "g3"

    st_alias: Any = pgd.alias(SpeciesType, "st")
    assert isinstance(st_alias, pgd.model.TypeTableAlias)
    assert st_alias.alias_name == "st"

    # Calling TableAlias / TypeTableAlias directly raises a clear TypeError
    with pytest.raises(TypeError, match=r"Cannot instantiate TableAlias 'other'.*ModelAlias"):
        other(alias="nope", target_version=1)
    with pytest.raises(TypeError, match=r"Cannot instantiate TypeTableAlias 'st'.*SpeciesType"):
        pgd.alias(SpeciesType, "st")(1)

    # Calling the shadowed ModelAlias.alias("other") explains pgd.alias(...)
    with pytest.raises(TypeError, match=r"ModelAlias\.alias.*shadows.*pgd\.alias\(ModelAlias"):
        ModelAlias.alias("other")  # ty: ignore[not-callable]

    with pytest.raises(TypeError, match=r"pgd\.alias\(\) expects a Table or TypeTable"):
        pgd.alias(int, "bad")  # ty: ignore[invalid-argument-type]

    with pytest.raises(TypeError, match="Cannot alias abstract"):
        pgd.alias(pgd.Table, "bad")

    with pytest.raises(ValueError, match="non-empty string"):
        pgd.alias(ModelAlias, "   ")

    # PostgreSQL system column names rejected at class definition time (managed and read_only)
    for sys_col in ("xmin", "xmax", "ctid", "cmin", "cmax", "tableoid"):
        with pytest.raises(SchemaLintError, match=rf"{sys_col}.*system column"):
            type(
                f"SysCol{sys_col.title()}",
                (pgd.Table,),
                {
                    "__annotations__": {
                        f"sys_col_{sys_col}_id": pgd.Col[int],
                        sys_col: pgd.Col[int],
                    },
                    f"sys_col_{sys_col}_id": pgd.pk(),
                },
                schema="app",
            )
        with pytest.raises(SchemaLintError, match=rf"{sys_col}.*system column"):
            type(
                f"RoSysCol{sys_col.title()}",
                (pgd.Table,),
                {
                    "__annotations__": {"id": pgd.Col[int], sys_col: pgd.Col[int]},
                    "id": pgd.pk(),
                },
                schema="ext",
                read_only=True,
            )


def test_plain_column_default_values_match_col_default() -> None:
    from tests.test_support.model_schema_fixtures import PlainDefaultTask

    t = PlainDefaultTask()
    assert t.status == "new"
    assert t.priority == 1
    assert t.note is None
    assert PlainDefaultTask.status.default == "new"
    assert PlainDefaultTask.status.default_sql == "'new'"
    assert PlainDefaultTask.priority.default_sql == "1"
    assert PlainDefaultTask.note.default_sql is None

    t2 = PlainDefaultTask(status="done", priority=5, note="ok")
    assert (t2.status, t2.priority, t2.note) == ("done", 5, "ok")

    with pytest.raises(SchemaLintError, match="Mutable default"):
        type(
            "BadMutablePlainDefault",
            (pgd.Table,),
            {
                "__annotations__": {
                    "bad_mutable_plain_default_id": pgd.Col[int],
                    "meta": pgd.Col[str],
                },
                "bad_mutable_plain_default_id": pgd.pk(),
                "meta": {},
            },
            schema="app",
        )


def test_sql_expr_defaults_become_server_default_and_invalid_exprs_rejected() -> None:
    from tests.test_support.dorm import Guest
    from tests.test_support.model_schema_fixtures import TenantScopedNote

    assert TenantScopedNote.tenant_id.default is pgd.UNSET
    assert (
        TenantScopedNote.tenant_id.default_sql
        == "cast(nullif(current_setting('app.tenant_id', TRUE), '') AS BIGINT)"
    )
    row = TenantScopedNote(slug="n1", body="hello")
    assert row.tenant_id is None

    # now() still maps to now() without special casing
    now_spec = pgd.col(default=pgd.fn.now())
    assert isinstance(now_spec.default, pgd.ServerDefault)
    assert now_spec.default.sql == "now()"

    # Quoted SQL string literals containing ';', '--', '/*', '*/' (and '' escapes) stay valid
    semi_spec = pgd.col(default=pgd.func("coalesce", pgd.lit("a;b"), returns=str))
    assert isinstance(semi_spec.default, pgd.ServerDefault)
    assert semi_spec.default.sql == "coalesce('a;b')"

    dash_spec = pgd.col(default=pgd.lit("foo--bar /* baz */ it's;ok"))
    assert isinstance(dash_spec.default, pgd.ServerDefault)
    assert dash_spec.default.sql == "'foo--bar /* baz */ it''s;ok'"

    # Unquoted ';', '--', '/*', '*/' remain rejected fail-closed
    for bad_sql in ("'a;b'; SELECT 1", "'ok' -- trailing", "'ok' /* block */", "1 */"):
        with pytest.raises(SchemaLintError, match="ServerDefault requires a valid non-empty SQL"):
            pgd.ServerDefault(sql=bad_sql)

    # Invalid expressions in DEFAULT are rejected at definition time
    with pytest.raises(SchemaLintError, match="cannot reference columns"):
        pgd.col(default=Guest.first_name)

    with pytest.raises(SchemaLintError, match="cannot reference EXCLUDED"):
        pgd.col(default=pgd.excluded(Guest.first_name))

    with pytest.raises(SchemaLintError, match="cannot contain a subquery"):
        pgd.col(default=pgd.exists(pgd.select(Guest)))

    with pytest.raises(SchemaLintError, match="cannot contain a window function"):
        pgd.col(default=pgd.func("row_number").over())

    with pytest.raises(SchemaLintError, match="cannot use window function"):
        pgd.col(default=pgd.fn.row_number())

    with pytest.raises(SchemaLintError, match="cannot contain query parameters"):
        pgd.col(default=pgd.param("tid", int))

    with pytest.raises(SchemaLintError, match="cannot use aggregate function"):
        pgd.col(default=pgd.func("count", pgd.lit(1)))

    with pytest.raises(SchemaLintError, match="cannot contain aggregate FILTER"):
        pgd.col(default=pgd.func("sum", pgd.lit(1)).filter(pgd.lit(True)))


@pytest.mark.negative_guardrail
def test_conflicting_columns_and_invalid_hook_declarations_across_abstract_bases() -> None:
    from datetime import datetime

    from tests.test_support.dorm import PaymentMethodType

    # Diamond inheritance with single-branch override follows C3 MRO cleanly
    class DiamondBase(pgd.Table, abstract=True):
        priority: pgd.Col[int] = pgd.col(default=1)
        plain_note: pgd.Col[str] = pgd.col(default="base")

    class DiamondLeft(DiamondBase, abstract=True):
        left_tag: pgd.Col[str] = pgd.col(default="L")

    class DiamondRightOverride(DiamondBase, abstract=True):
        priority: pgd.Col[int] = pgd.col(default=9)
        plain_note: pgd.Col[str]

    class DiamondLR(DiamondLeft, DiamondRightOverride, schema="app"):
        diamond_lr_id: pgd.Col[int] = pgd.pk()

    class DiamondRL(DiamondRightOverride, DiamondLeft, schema="app"):
        diamond_rl_id: pgd.Col[int] = pgd.pk()

    assert DiamondLR(plain_note="x").priority == 9
    assert DiamondRL(plain_note="x").priority == 9

    # Two independent abstract bases with IDENTICAL column declarations compose cleanly
    class TenantColA(pgd.Table, abstract=True):
        tenant_code: pgd.Col[str] = pgd.col(index=True)

    class TenantColB(pgd.Table, abstract=True):
        tenant_code: pgd.Col[str] = pgd.col(index=True)

    class CompatibleSharedCol(TenantColA, TenantColB, schema="app"):
        compatible_shared_col_id: pgd.Col[int] = pgd.pk()

    assert CompatibleSharedCol(tenant_code="t1").tenant_code == "t1"

    # Conflicting types across two abstract bases fail in BOTH orders and on abstract combinations
    class StrStatusMixin(pgd.Table, abstract=True):
        status: pgd.Col[str] = pgd.col(default="open")

    class IntStatusMixin(pgd.Table, abstract=True):
        status: pgd.Col[int] = pgd.col(default=0)

    for bases in ((StrStatusMixin, IntStatusMixin), (IntStatusMixin, StrStatusMixin)):
        with pytest.raises(SchemaLintError, match=r"status.*conflicting column declarations"):
            type(
                "BadCombinedStatus",
                bases,
                {
                    "__annotations__": {"bad_combined_status_id": pgd.Col[int]},
                    "bad_combined_status_id": pgd.pk(),
                },
                schema="app",
            )
        with pytest.raises(SchemaLintError, match=r"status.*conflicting column declarations"):
            type("BadAbstractStatus", bases, {}, abstract=True)

    # Same Python/PG type, conflicting defaults / index / nullability / self_fk / generated specs
    class DefaultFalseMixin(pgd.Table, abstract=True):
        archived: pgd.Col[bool] = pgd.col(default=False)

    class DefaultTrueMixin(pgd.Table, abstract=True):
        archived: pgd.Col[bool] = pgd.col(default=True)

    with pytest.raises(SchemaLintError, match=r"archived.*conflicting column declarations"):

        class BadBoolDefault(DefaultFalseMixin, DefaultTrueMixin, schema="app"):
            bad_bool_default_id: pgd.Col[int] = pgd.pk()

    class SelfFkRestrictMixin(pgd.Table, abstract=True):
        parent_node_id: pgd.Col[int | None] = pgd.self_fk(
            on_delete=pgd.enums.OnDelete.RESTRICT, default=None
        )

    class SelfFkCascadeMixin(pgd.Table, abstract=True):
        parent_node_id: pgd.Col[int | None] = pgd.self_fk(
            on_delete=pgd.enums.OnDelete.CASCADE, default=None
        )

    with pytest.raises(SchemaLintError, match=r"parent_node_id.*conflicting column declarations"):

        class BadSelfFkConflict(SelfFkRestrictMixin, SelfFkCascadeMixin, schema="app"):
            bad_self_fk_conflict_id: pgd.Col[int] = pgd.pk()

    class GenInlineOne(pgd.Table, abstract=True):
        val: pgd.Col[int] = pgd.col(default=1)
        computed: pgd.Col[int] = pgd.generated(lambda t: t.val + 1)

    class GenInlineTwo(pgd.Table, abstract=True):
        val: pgd.Col[int] = pgd.col(default=1)
        computed: pgd.Col[int] = pgd.generated(lambda t: t.val + 2)

    with pytest.raises(SchemaLintError, match=r"computed.*conflicting column declarations"):

        class BadGenConflict(GenInlineOne, GenInlineTwo, schema="app"):
            bad_gen_conflict_id: pgd.Col[int] = pgd.pk()

    # Conflicting column between concrete STI root (with resolved generated col) and abstract mixin
    class ConcreteGenRoot(pgd.Table, schema="app"):
        concrete_gen_root_id: pgd.Col[int] = pgd.pk()
        payment_method_type_id: pgd.Col[PaymentMethodType] = pgd.discriminator(PaymentMethodType)
        raw_x: pgd.Col[int] = pgd.col(default=1)
        calc_x: pgd.Col[int] = pgd.generated(
            lambda t: t.raw_x + 1, mode=pgd.enums.GeneratedMode.STORED
        )

    class ConflictingCalcMixin(pgd.Table, abstract=True):
        calc_x: pgd.Col[int] = pgd.col(default=0)

    with pytest.raises(SchemaLintError, match=r"calc_x.*conflicting column declarations"):

        class BadVarConflict(ConflictingCalcMixin, ConcreteGenRoot, variant=PaymentMethodType.CARD):
            pass

    # Abstract mixin with created_at() is rejected when mixed into an STI variant
    class StampOnlyMixin(pgd.Table, abstract=True):
        stamped_at: pgd.Col[datetime] = pgd.created_at()

    with pytest.raises(SchemaLintError, match=r"STI variant .* cannot use pg\.created_at"):

        class BadStampedVariant(StampOnlyMixin, ConcreteGenRoot, variant=PaymentMethodType.CARD):
            pass

    # Abstract force_rls=True without rls=True, non-classmethod __generated__, non-iterable hook
    with pytest.raises(SchemaLintError, match=r"`force_rls=True` requires `rls=True`"):

        class BadAbstractForceRls(pgd.Table, abstract=True, force_rls=True):
            flag: pgd.Col[bool] = pgd.col(default=True)

    with pytest.raises(
        SchemaLintError, match=r"__generated__ must be declared as a `@classmethod`"
    ):
        type(
            "BadGeneratedNotClassmethod",
            (pgd.Table,),
            {
                "__annotations__": {"bad_generated_not_classmethod_id": pgd.Col[int]},
                "bad_generated_not_classmethod_id": pgd.pk(),
                "__generated__": (),
            },
            schema="app",
        )

    with pytest.raises(TypeError, match=r"__constraints__\(\) must return an iterable"):
        type(
            "BadNonIterableConstraints",
            (pgd.Table,),
            {
                "__annotations__": {"bad_non_iterable_constraints_id": pgd.Col[int]},
                "bad_non_iterable_constraints_id": pgd.pk(),
                "__constraints__": classmethod(lambda _cls: "not-iterable-str"),
            },
            schema="app",
        )
