"""Unit tests for Table namespace, mixin, identifier-length, and uniqueness lint guardrails."""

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
    with pytest.raises(SchemaLintError, match=r"`__defaultfilter__`.*did you mean `__default_filter__`"):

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

    class ForwardRefColMixin:
        __slots__ = ()
        note: pgd.Col["UndefinedTypeForForwardRef"]  # ty: ignore[unresolved-reference]

    with pytest.raises(SchemaLintError, match=r"ForwardRefColMixin declares columns"):

        class ThemeFromForwardRef(ForwardRefColMixin, pgd.Table, schema="app"):
            theme_from_forward_ref_id: pgd.Col[int] = pgd.pk()

    class UnslottedMethodMixin:
        def helper(self) -> str:
            return "ok"

    with pytest.raises(SchemaLintError, match=r"UnslottedMethodMixin must define `__slots__ = \(\)`"):

        class ThemeFromUnslotted(UnslottedMethodMixin, pgd.Table, schema="app"):
            theme_from_unslotted_id: pgd.Col[int] = pgd.pk()

    class DictSlotMixin:
        __slots__ = ("__dict__",)

    with pytest.raises(SchemaLintError, match=r"DictSlotMixin must define `__slots__ = \(\)`"):

        class ThemeFromDictSlot(DictSlotMixin, pgd.Table, schema="app"):
            theme_from_dict_slot_id: pgd.Col[int] = pgd.pk()

    class SubOfUnslotted(UnslottedMethodMixin):
        __slots__ = ()

    with pytest.raises(SchemaLintError, match=r"UnslottedMethodMixin must define `__slots__ = \(\)`"):

        class ThemeFromTransitiveUnslotted(SubOfUnslotted, pgd.Table, schema="app"):
            theme_from_transitive_unslotted_id: pgd.Col[int] = pgd.pk()


def test_slotted_method_mixin_protocol_and_generic_keep_working() -> None:
    from pgdorm.model._schema._meta_build import validate_base_classes
    from tests.test_support.model_schema_fixtures import HasLabelProto, SlottedMixinTable

    validate_base_classes("ProtoChecked", (HasLabelProto, pgd.Table))
    row = SlottedMixinTable(label="hello")
    assert row.upper_label() == "HELLO"
    assert not hasattr(row, "__dict__")
    with pytest.raises(AttributeError):
        row.nmae = "x"  # ty: ignore[unresolved-attribute]

