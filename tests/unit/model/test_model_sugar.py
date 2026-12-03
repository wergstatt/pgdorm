from decimal import Decimal
from typing import Annotated

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm


def test_column_first_sugar_and_positional_constraints() -> None:
    class Account(pg.Table):
        account_id: pg.Col[int] = pg.pk(default=pg.identity())
        email: pg.Col[str] = pg.col(max_len=120, unique=True)
        display_name: pg.Col[str]
        score: pg.Col[int] = pg.col(index=True, check="score >= 0", default=0)
        balance: pg.Col[Decimal] = pg.col(precision=10, scale=2, default=Decimal("0.00"))
        ratio: pg.Col[Decimal] = pg.col(precision=6)
        short_alias: pg.Col[Annotated[str, pg.MaxLen(32)]]
        num_alias: pg.Col[Annotated[Decimal, pg.Numeric(8, 2)]]

    class Profile(pg.Table):
        profile_id: pg.Col[int] = pg.pk(default=pg.identity())
        account_id: pg.Col[int] = pg.fk(Account, unique=True, on_delete=pg.enums.OnDelete.CASCADE)
        verified_at: pg.Col[int] = pg.fk(Account, default=pg.identity())

    class Category(pg.Table):
        category_id: pg.Col[int] = pg.pk(default=pg.identity())
        parent_id: pg.Col[int | None] = pg.self_fk(
            on_delete=pg.enums.OnDelete.SET_NULL, default=None
        )
        fallback_id: pg.Col[int | None] = pg.self_fk(
            "category_id", deferrable=True, initially_deferred=True, default=pg.now()
        )
        title: pg.Col[str]

    class CompositeParent(pg.Table, strict_pk=False):
        a: pg.Col[int]
        b: pg.Col[int]
        __constraints__ = (pg.PrimaryKey("a", "b"),)

    class CompositeChild(pg.Table):
        composite_child_id: pg.Col[int] = pg.pk(default=pg.identity())
        a: pg.Col[int]
        b: pg.Col[int]
        __constraints__ = (
            pg.ForeignKey(
                ("a", "b"),
                (CompositeParent.a, CompositeParent.b),
                on_delete=pg.enums.OnDelete.CASCADE,
            ),
            pg.Check("a > 0"),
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
    assert Category.parent_id.fk is not None
    assert Category.parent_id.fk.ref_table == "category"
    assert Category.parent_id.fk.ref_column == "category_id"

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
    with pytest.raises(pg.SchemaLintError, match="non-empty SQL predicate"):
        pg.col(check="   ")
    with pytest.raises(pg.SchemaLintError, match="deferrable=True"):
        pg.self_fk(initially_deferred=True)
    with pytest.raises(pg.SchemaLintError, match="deferrable=True"):
        pg.ForeignKey(("a",), ("b",), initially_deferred=True)

    with pytest.raises(pg.SchemaLintError, match="max_len= only applies"):

        class BadMaxLen(pg.Table):
            bad_max_len_id: pg.Col[int] = pg.pk()
            n: pg.Col[int] = pg.col(max_len=10)

    with pytest.raises(pg.SchemaLintError, match="precision=/scale= only apply"):

        class BadPrecision(pg.Table):
            bad_precision_id: pg.Col[int] = pg.pk()
            s: pg.Col[str] = pg.col(precision=10, scale=2)

    class MultiPk(pg.Table, strict_pk=False):
        a: pg.Col[int]
        b: pg.Col[int]
        __constraints__ = (pg.PrimaryKey("a", "b"),)

    with pytest.raises(pg.SchemaLintError, match="single-column primary key"):
        pg.fk(MultiPk)

    with pytest.raises(pg.SchemaLintError, match="unknown column"):

        class BadSelfFkCol(pg.Table):
            bad_self_fk_col_id: pg.Col[int] = pg.pk()
            parent_id: pg.Col[int | None] = pg.self_fk("nope", default=None)

    with pytest.raises(pg.SchemaLintError, match="single-column primary key"):

        class BadSelfFkMultiPk(pg.Table, strict_pk=False):
            a: pg.Col[int]
            b: pg.Col[int]
            parent_id: pg.Col[int | None] = pg.self_fk(default=None)
            __constraints__ = (pg.PrimaryKey("a", "b"),)
