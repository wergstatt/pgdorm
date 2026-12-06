from decimal import Decimal
from typing import Annotated, Any

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from tests.test_support.dorm import DoorEvent, Dormitory, RatePlan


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
        parent_profile_id: pg.Col[int | None] = pg.self_fk(
            on_delete=pg.enums.OnDelete.SET_NULL, default=None
        )
        fallback_profile_id: pg.Col[int | None] = pg.self_fk(
            "profile_id",
            deferrable=True,
            initially_deferred=True,
            default=pg.now(),
            on_delete=pg.enums.OnDelete.NO_ACTION,
        )
        dormitory_id: pg.Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
        rate_plan_id: pg.Col[int]

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.ForeignKey(
                    (cls.dormitory_id, cls.rate_plan_id),
                    (RatePlan.dormitory_id, RatePlan.rate_plan_id),
                    on_delete=pg.enums.OnDelete.CASCADE,
                ),
                pg.Check(cls.rate_plan_id > 0),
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

    snap = pgm.snapshot_from_tables(Account, Profile, schema="public")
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
    assert Profile.parent_profile_id.fk is not None
    assert Profile.parent_profile_id.fk.ref_table == "profile"
    assert Profile.parent_profile_id.fk.ref_column == "profile_id"
    assert any(
        fk.columns == ("dormitory_id", "rate_plan_id") and fk.ref_table == "rate_plan"
        for fk in prof_tbl.foreign_keys
    )
    assert any(c.expr_sql == "rate_plan_id > 0" for c in prof_tbl.checks)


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

    with pytest.raises(pg.SchemaLintError, match="deferrable=True"):
        pg.ForeignKey(
            (DoorEvent.door_event_id,),
            (DoorEvent.scanned_at,),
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
        pg.fk(DoorEvent, on_delete=pg.enums.OnDelete.NO_ACTION)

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
        pg.Index(DoorEvent.door_event_id, where=bad_str)
    with pytest.raises(TypeError, match=r"pg\.PartitionBy"):
        pg.PartitionBy.range(bad_str)
    with pytest.raises(TypeError, match=r"pg\.Generated"):
        pg.Generated(bad_str, DoorEvent.door_event_id)
    with pytest.raises(TypeError, match=r"pg\.Generated"):
        pg.Generated(DoorEvent.door_event_id, bad_str)
    with pytest.raises(ValueError, match="non-empty"):
        pgm.legacy_check("   ")
    with pytest.raises(ValueError, match="non-empty"):
        pgm.legacy_where("   ")
    with pytest.raises(ValueError, match="non-empty"):
        pgm.legacy_generated(DoorEvent.door_event_id, "   ")
    with pytest.raises(TypeError, match="Col descriptor"):
        pgm.legacy_generated(bad_str, "a + 1")
