from decimal import Decimal
from typing import Annotated, Any

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm


def test_column_first_sugar_and_positional_constraints() -> None:
    class Account(pg.Table, schema="public"):
        account_id: pg.Col[int] = pg.pk(default=pg.identity())
        email: pg.Col[str] = pg.col(max_len=120, unique=True)
        display_name: pg.Col[str]
        score: pg.Col[int] = pg.col(index=True, default=0)
        balance: pg.Col[Decimal] = pg.col(precision=10, scale=2, default=Decimal("0.00"))
        ratio: pg.Col[Decimal] = pg.col(precision=6)
        short_alias: pg.Col[Annotated[str, pg.MaxLen(32)]]
        num_alias: pg.Col[Annotated[Decimal, pg.Numeric(8, 2)]]

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (pg.Check(cls.score >= 0),)

    class Profile(pg.Table, schema="public"):
        profile_id: pg.Col[int] = pg.pk(default=pg.identity())
        account_id: pg.Col[int] = pg.fk(Account, unique=True, on_delete=pg.enums.OnDelete.CASCADE)
        verified_account_id: pg.Col[int] = pg.fk(
            Account, default=pg.identity(), on_delete=pg.enums.OnDelete.NO_ACTION
        )

    class Category(pg.Table, schema="public"):
        category_id: pg.Col[int] = pg.pk(default=pg.identity())
        parent_category_id: pg.Col[int | None] = pg.self_fk(
            on_delete=pg.enums.OnDelete.SET_NULL, default=None
        )
        fallback_category_id: pg.Col[int | None] = pg.self_fk(
            "category_id",
            deferrable=True,
            initially_deferred=True,
            default=pg.now(),
            on_delete=pg.enums.OnDelete.NO_ACTION,
        )
        title: pg.Col[str]

    class CompositeParent(pg.Table, temp=True):
        a: pg.Col[int]
        b: pg.Col[int]

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (pg.PrimaryKey(cls.a, cls.b),)

    class CompositeChild(pg.Table, schema="public"):
        composite_child_id: pg.Col[int] = pg.pk(default=pg.identity())
        a: pg.Col[int]
        b: pg.Col[int]

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.ForeignKey(
                    (cls.a, cls.b),
                    (CompositeParent.a, CompositeParent.b),
                    on_delete=pg.enums.OnDelete.CASCADE,
                ),
                pg.Check(cls.a > 0),
            )

    assert Account.email.pg_type == "varchar(120)"
    assert Account.email.max_length == 120
    assert Account.email.unique is True
    assert Account.balance.pg_type == "numeric(10,2)"
    assert Account.ratio.pg_type == "numeric(6)"
    assert Account.short_alias.pg_type == "varchar(32)"
    assert Account.num_alias.pg_type == "numeric(8,2)"

    a = Account(
        email="ada@dorm.io",
        display_name="Ada",
        ratio=Decimal(1),
        short_alias="a",
        num_alias=Decimal("1.00"),
    )
    assert a.score == 0
    assert a.balance == Decimal("0.00")

    snap = pgm.snapshot_from_tables(
        Account, Profile, Category, CompositeParent, CompositeChild, schema="public"
    )
    acc_tbl = snap.tables["account"]
    assert any(i.columns == ("score",) for i in acc_tbl.indexes)
    assert any(c.expr_sql == "score >= 0" for c in acc_tbl.checks)
    assert any(u.columns == ("email",) for u in acc_tbl.unique_constraints)

    prof_tbl = snap.tables["profile"]
    assert any(u.columns == ("account_id",) for u in prof_tbl.unique_constraints)
    assert any(
        fk.ref_table == "account" and fk.ref_columns == ("account_id",)
        for fk in prof_tbl.foreign_keys
    )

    cat_tbl = snap.tables["category"]
    assert len(cat_tbl.foreign_keys) == 2
    assert Category.parent_category_id.fk is not None
    assert Category.parent_category_id.fk.ref_table == "category"
    assert Category.parent_category_id.fk.ref_column == "category_id"

    cc_tbl = snap.tables["composite_child"]
    assert any(
        fk.columns == ("a", "b") and fk.ref_table == "composite_parent"
        for fk in cc_tbl.foreign_keys
    )
    assert any(c.expr_sql == "a > 0" for c in cc_tbl.checks)


def test_column_first_sugar_validation_errors() -> None:
    with pytest.raises(pg.SchemaLintError, match="max_len"):
        pg.col(max_len=0)
    with pytest.raises(pg.SchemaLintError, match="precision"):
        pg.col(precision=0)
    with pytest.raises(pg.SchemaLintError, match="scale"):
        pg.col(scale=2)
    with pytest.raises(pg.SchemaLintError, match="cannot combine"):
        pg.col(max_len=10, precision=5)
    with pytest.raises(pg.SchemaLintError, match="deferrable=True"):
        pg.self_fk(initially_deferred=True, on_delete=pg.enums.OnDelete.NO_ACTION)

    class MultiPk(pg.Table, temp=True):
        a: pg.Col[int]
        b: pg.Col[int]

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (pg.PrimaryKey(cls.a, cls.b),)

    with pytest.raises(pg.SchemaLintError, match="deferrable=True"):
        pg.ForeignKey(
            (MultiPk.a,),
            (MultiPk.b,),
            initially_deferred=True,
            on_delete=pg.enums.OnDelete.NO_ACTION,
        )

    with pytest.raises(pg.SchemaLintError, match="max_len= only applies"):

        class BadMaxLen(pg.Table, schema="public"):
            bad_max_len_id: pg.Col[int] = pg.pk()
            n: pg.Col[int] = pg.col(max_len=10)

    with pytest.raises(pg.SchemaLintError, match="precision=/scale= only apply"):

        class BadPrecision(pg.Table, schema="public"):
            bad_precision_id: pg.Col[int] = pg.pk()
            s: pg.Col[str] = pg.col(precision=10, scale=2)

    with pytest.raises(pg.SchemaLintError, match="single-column primary key"):
        pg.fk(MultiPk, on_delete=pg.enums.OnDelete.NO_ACTION)

    with pytest.raises(pg.SchemaLintError, match="unknown column"):

        class BadSelfFkCol(pg.Table, schema="public"):
            bad_self_fk_col_id: pg.Col[int] = pg.pk()
            parent_id: pg.Col[int | None] = pg.self_fk(
                "nope", default=None, on_delete=pg.enums.OnDelete.NO_ACTION
            )

    with pytest.raises(pg.SchemaLintError, match="single-column primary key"):

        class BadSelfFkMultiPk(pg.Table, temp=True):
            a: pg.Col[int]
            b: pg.Col[int]
            parent_id: pg.Col[int | None] = pg.self_fk(
                default=None, on_delete=pg.enums.OnDelete.NO_ACTION
            )

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.PrimaryKey(cls.a, cls.b),)

    bad_str: Any = "a > 0"
    with pytest.raises(TypeError, match=r"pg\.Check"):
        pg.Check(bad_str)
    with pytest.raises(TypeError, match=r"pg\.Index"):
        pg.Index(MultiPk.a, where=bad_str)
    with pytest.raises(TypeError, match=r"pg\.PartitionBy"):
        pg.PartitionBy.range(bad_str)
    with pytest.raises(TypeError, match=r"pg\.Generated"):
        pg.Generated(bad_str, MultiPk.a)
    with pytest.raises(TypeError, match=r"pg\.Generated"):
        pg.Generated(MultiPk.a, bad_str)
    with pytest.raises(ValueError, match="non-empty"):
        pgm.legacy_check("   ")
    with pytest.raises(ValueError, match="non-empty"):
        pgm.legacy_where("   ")
    with pytest.raises(ValueError, match="non-empty"):
        pgm.legacy_generated(MultiPk.a, "   ")
    with pytest.raises(TypeError, match="Col descriptor"):
        pgm.legacy_generated(bad_str, "a + 1")
