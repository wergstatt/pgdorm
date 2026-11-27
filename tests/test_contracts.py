from enum import Enum, IntEnum
from typing import Annotated, Any

import pytest

import pgdorm as pg


def test_schema_lint_and_type_validation_contracts() -> None:
    # Empty / string / unsupported Enums rejected
    class EmptyEnum(Enum):
        pass

    class StrEnum(Enum):
        A = "a"

    class FloatEnum(Enum):
        A = 1.5

    with pytest.raises(pg.SchemaLintError, match="at least one member"):

        class _T1(pg.Table):
            _t1_id: pg.Col[int] = pg.pk()
            bad: pg.Col[EmptyEnum] = pg.col()

    with pytest.raises(pg.SchemaLintError, match="uses string values"):

        class _T2(pg.Table):
            _t2_id: pg.Col[int] = pg.pk()
            bad: pg.Col[StrEnum] = pg.col()

    with pytest.raises(TypeError, match="Unsupported Enum"):

        class _T3(pg.Table):
            _t3_id: pg.Col[int] = pg.pk()
            bad: pg.Col[FloatEnum] = pg.col()

    with pytest.raises(TypeError, match="Unsupported union"):

        class _T4(pg.Table):
            _t4_id: pg.Col[int] = pg.pk()
            bad: pg.Col[int | str] = pg.col()

    with pytest.raises(TypeError, match="Unsupported PostgreSQL Range"):

        class _T5(pg.Table):
            _t5_id: pg.Col[int] = pg.pk()
            bad: pg.Col[pg.Range[str]] = pg.col()

    with pytest.raises(TypeError, match="Unsupported Python type"):

        class _T6(pg.Table):
            _t6_id: pg.Col[int] = pg.pk()
            bad: pg.Col[object] = pg.col()

    # Empty constraint constructors rejected
    for ctor in (pg.PrimaryKey, pg.Unique, pg.Index, pg.TemporalPrimaryKey, pg.TemporalUnique):
        with pytest.raises(ValueError):
            ctor()

    # TypeTable validation contracts
    class Kind(IntEnum):
        A = 1
        B = 2

    bad_enum: Any = int
    with pytest.raises(pg.SchemaLintError, match="must be an Enum subclass"):

        class Tt1(pg.TypeTable, enum=bad_enum):
            tt1_id: pg.Col[int] = pg.pk()

    with pytest.raises(pg.SchemaLintError, match="at least one member"):

        class Tt2(pg.TypeTable, enum=EmptyEnum):
            tt2_id: pg.Col[int] = pg.pk()

    with pytest.raises(pg.SchemaLintError, match="forbidden type"):

        class Tt2b(pg.TypeTable, enum=Kind):
            tt2b_id: pg.Col[str] = pg.pk()

    with pytest.raises(pg.SchemaLintError, match="duplicate seeded code"):

        class Tt3(pg.TypeTable, enum=Kind, code_fn=lambda _m: "same"):
            tt3_id: pg.Col[Kind] = pg.pk()

    with pytest.raises(pg.SchemaLintError, match="empty/invalid code"):

        class Tt4(pg.TypeTable, enum=Kind, code_fn=lambda _m: ""):
            tt4_id: pg.Col[Kind] = pg.pk()

    # Discriminator & variant contracts
    class GoodType(pg.TypeTable, name="good_type", enum=Kind):
        good_type_id: pg.Col[Kind] = pg.pk()

    class Plain(pg.Table, name="plain"):
        plain_id: pg.Col[int] = pg.pk()
        label: pg.Col[str] = pg.col()

    not_a_col: Any = "kind"
    with pytest.raises(pg.SchemaLintError, match="string discriminators are forbidden"):
        pg.discriminator(not_a_col)

    with pytest.raises(pg.SchemaLintError, match=r"belong to a pg\.TypeTable"):
        pg.discriminator(Plain.plain_id)

    with pytest.raises(pg.SchemaLintError, match="primary key column"):
        pg.discriminator(GoodType.code)

    with pytest.raises(pg.SchemaLintError, match="cannot be nullable"):

        class D1(pg.Table):
            d1_id: pg.Col[int] = pg.pk()
            good_type_id: pg.Col[Kind | None] = pg.discriminator(GoodType.good_type_id)

    with pytest.raises(pg.SchemaLintError, match="cannot be a string type"):

        class D2(pg.Table):
            d2_id: pg.Col[int] = pg.pk()
            good_type_id: pg.Col[str] = pg.discriminator(GoodType.good_type_id)

    class GoodSti(pg.Table, name="good_sti"):
        good_sti_id: pg.Col[int] = pg.pk(default=pg.identity())
        good_type_id: pg.Col[Kind] = pg.discriminator(GoodType.good_type_id)
        amount: pg.Col[int] = pg.col()
        doubled: pg.Col[int] = pg.generated("amount * 2", mode="virtual")

    bad_var: Any = 99
    with pytest.raises(pg.SchemaLintError, match="must be a member of"):

        class BadVar(GoodSti, variant=bad_var):
            pass

    # Model instantiation & alias guardrails
    sti_cls: Any = GoodSti
    with pytest.raises(ValueError, match="generated column"):
        sti_cls(good_type_id=Kind.A, amount=5, doubled=10)
    with pytest.raises(TypeError, match="missing required argument"):
        sti_cls(good_type_id=Kind.A)
    with pytest.raises(ValueError, match="non-empty string"):
        GoodSti.alias("")

    # Table-level PrimaryKey & ForeignKey validation
    with pytest.raises(ValueError, match="referenced columns"):

        class Fk1(pg.Table):
            fk1_id: pg.Col[int] = pg.pk()
            __constraints__ = (pg.ForeignKey(local_refs=(fk1_id,), ref_cols=()),)

    with pytest.raises(ValueError, match="counts must match"):

        class Fk2(pg.Table):
            fk2_id: pg.Col[int] = pg.pk()
            a: pg.Col[int] = pg.col()
            __constraints__ = (pg.ForeignKey(local_refs=(fk2_id, a), ref_cols=(Plain.plain_id,)),)

    # Create/Patch abstract mixin and bad-argument guardrails
    class Abs(pg.Table, abstract=True):
        tag: pg.Col[str] = pg.col()

    with pytest.raises(TypeError, match="abstract mixin"):
        pg.Create.of(Abs, tag="x")
    with pytest.raises(TypeError, match="abstract mixin"):
        pg.Patch.of(Abs)

    c_plain = pg.Create.of(Plain, plain_id=1, label="hi")
    with pytest.raises(AttributeError):
        _ = c_plain.nonexistent_field
    with pytest.raises(AttributeError):
        pg.Create.of(Plain, plain_id=1, label="hi", bogus=1)
    with pytest.raises(TypeError, match="NOT NULL"):
        pg.Create.of(Plain, plain_id=1, label=None)
    with pytest.raises(TypeError, match="missing required"):
        pg.Create.of(Plain, plain_id=1).to_model()

    p_plain = pg.Patch.of(Plain)
    with pytest.raises(AttributeError):
        _ = p_plain.nonexistent_field
    with pytest.raises(AttributeError):
        pg.Patch(Plain, bogus=1)
    with pytest.raises(TypeError, match="does not belong to"):
        p_plain.set(GoodSti.amount, 1)


def test_query_expression_and_join_guardrail_contracts() -> None:
    class Parent(pg.Table, name="parent"):
        parent_id: pg.Col[int] = pg.pk(default=pg.identity())
        name: pg.Col[Annotated[str, pg.MaxLen(length=50)]] = pg.col()

    class Child(pg.Table, name="child"):
        child_id: pg.Col[int] = pg.pk(default=pg.identity())
        parent_id: pg.Col[int] = pg.fk(Parent.parent_id)
        other_id: pg.Col[int] = pg.col()

    # Expr guardrails
    e = Parent.name.cast("text")
    with pytest.raises(TypeError, match="is_null"):
        _ = e == None  # noqa: E711
    with pytest.raises(TypeError, match="is_not_null"):
        _ = e != None  # noqa: E711
    with pytest.raises(TypeError, match="aggregate"):
        e.filter(Parent.name == "a")
    with pytest.raises(TypeError, match="window"):
        e.over()
    with pytest.raises(TypeError, match="alias"):
        e.asc()
    with pytest.raises(TypeError, match="alias"):
        e.desc()

    # Agg & compose validation guardrails
    with pytest.raises(ValueError, match="at least 2"):
        pg.tuple_(Parent.parent_id)
    with pytest.raises(ValueError, match="at least 1"):
        pg.grouping()
    with pytest.raises(ValueError, match="at least 1"):
        pg.rollup()
    with pytest.raises(ValueError, match="at least 1"):
        pg.cube()
    with pytest.raises(ValueError, match="at least 1"):
        pg.grouping_sets()
    with pytest.raises(ValueError, match="at least one CTE"):
        pg.with_(query=pg.select(Parent))
    with pytest.raises(TypeError, match="SELECT or SetOp"):
        bad_q: Any = pg.delete(Parent).where(Parent.parent_id == 1)
        pg.with_(pg.cte("c", pg.select(Parent)), query=bad_q)
    with pytest.raises(ValueError, match="at least one expression"):
        pg.select_expr()

    # Statement & compilation guardrails
    with pytest.raises(ValueError, match="nowait=True and skip_locked=True"):
        pg.select(Parent).for_update(nowait=True, skip_locked=True)
    with pytest.raises(ValueError, match="non-empty reason"):
        pg.select(Parent).allow_seq_scan(reason="")
    with pytest.raises(ValueError, match="non-empty reason"):
        pg.delete(Parent).allow_full_table(reason="")
    with pytest.raises(ValueError, match="no \\.values"):
        pg.compile(pg.insert(Parent))
    with pytest.raises(ValueError, match="at least 1 row"):
        pg.compile(pg.insert_many(Parent, []))
    with pytest.raises(ValueError, match="requires \\.using"):
        pg.compile(pg.merge(Parent))
    with pytest.raises(ValueError, match="requires \\.on"):
        pg.compile(pg.merge(Parent).using(Child))
    with pytest.raises(ValueError, match="not a joined=True CTI subtype"):
        pg.insert_subtype(Parent, name="x")

    # JoinLint guardrails
    with pytest.raises(pg.JoinLintError, match="single table"):
        pg.select(Child).join(Parent, on=(Child.parent_id, Child.other_id, Parent.parent_id))
    with pytest.raises(TypeError, match="Col or non-empty tuple"):
        pg.select(Child).join(Parent, on=())  # type: ignore[arg-type]
    with pytest.raises(pg.JoinLintError):
        pg.select(Child).join(Parent, on=Child.other_id)
