from datetime import datetime
from decimal import Decimal
from enum import Enum, IntEnum
from pathlib import Path
from types import MappingProxyType
from typing import Annotated, Any, ClassVar
from uuid import UUID

import pytest
from pydantic import TypeAdapter

import pgdorm as pg
from pgdorm.testing import make_syrupy_extension, write_or_check_readme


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


def test_extended_schema_query_migrate_and_testing_contracts(tmp_path: Path) -> None:
    # 1. UUID TypeTable + UUID discriminator + table-level PrimaryKey + non-modifier Annotated
    class UuidKind(Enum):
        A = UUID("00000000-0000-0000-0000-000000000001")
        B = UUID("00000000-0000-0000-0000-000000000002")
        C = UUID("00000000-0000-0000-0000-000000000003")

    class OtherKind(IntEnum):
        X = 1

    class UuidKindType(pg.TypeTable, name="uuid_kind", enum=UuidKind):
        uuid_kind_id: pg.Col[UuidKind] = pg.pk()

    class UuidSti(pg.Table, name="uuid_sti"):
        uuid_sti_id: pg.Col[int] = pg.pk(default=pg.identity())
        uuid_kind_id: pg.Col[UuidKind] = pg.discriminator(UuidKindType.uuid_kind_id)
        note: pg.Col[Annotated[str, "arbitrary_meta"]] = pg.col()

    class UuidVarA(UuidSti, variant=UuidKind.A):
        extra: pg.Col[str | None] = pg.col(default=None)

    class UuidVarB(UuidSti, variant=UuidKind.B):
        note: pg.Col[str] = pg.col()
        extra: pg.Col[str | None] = pg.col(default=None)

    assert UuidVarA.__pg_variant__ is UuidKind.A
    assert UuidVarB.__pg_variant__ is UuidKind.B
    # Snapshot UUID-discriminated STI (including STI variant subclass -> skipped cleanly)
    uuid_sti_snap = pg.snapshot_from_tables(UuidKindType, UuidSti, UuidVarA, schema="public")
    assert uuid_sti_snap.tables["uuid_sti"].checks

    # STI variant with zero variant-specific columns (clauses == [])
    class MarkerType(pg.TypeTable, name="marker_type", enum=OtherKind):
        marker_type_id: pg.Col[OtherKind] = pg.pk()

    class EmptySti(pg.Table, name="empty_sti"):
        empty_sti_id: pg.Col[int] = pg.pk(default=pg.identity())
        marker_type_id: pg.Col[OtherKind] = pg.discriminator(MarkerType.marker_type_id)

    class EmptyVar(EmptySti, variant=OtherKind.X):
        pass

    assert EmptyVar.__pg_variant__ is OtherKind.X
    assert pg.snapshot_from_tables(MarkerType, EmptySti, schema="public").tables["empty_sti"].checks

    # Table-level PrimaryKey (with Col & str refs) + inherited Col ref in Unique
    class CompositePkParent(pg.Table, name="comp_pk_parent", strict_pk=False):
        a_id: pg.Col[int] = pg.col()
        b_id: pg.Col[int] = pg.col()
        __constraints__ = (pg.PrimaryKey(a_id, b_id),)

    class StrRefPk(pg.Table, name="str_ref_pk", strict_pk=False):
        k_id: pg.Col[int] = pg.col()
        a_id: pg.Col[int] = pg.col()
        __constraints__ = (
            pg.PrimaryKey("k_id"),
            pg.Unique(CompositePkParent.a_id, name="uq_col_ref"),
        )

    assert StrRefPk.k_id.primary_key
    assert CompositePkParent.a_id.primary_key and CompositePkParent.b_id.primary_key

    # TypeTable & discriminator mismatch lint errors
    with pytest.raises(pg.SchemaLintError, match="must be uuid"):

        class BadUuidPk(pg.TypeTable, enum=UuidKind):
            bad_uuid_pk_id: pg.Col[int] = pg.pk()

    with pytest.raises(pg.SchemaLintError, match="must be int2/int4/int8"):

        class BadIntPk(pg.TypeTable, enum=OtherKind):
            bad_int_pk_id: pg.Col[UUID] = pg.pk()

    with pytest.raises(pg.SchemaLintError, match="only valid on"):

        class NonTypeWithEnum(pg.Table, enum=OtherKind):
            non_type_with_enum_id: pg.Col[int] = pg.pk()

    with pytest.raises(pg.SchemaLintError, match="must specify `enum="):

        class MissingEnumType(pg.TypeTable):
            missing_enum_type_id: pg.Col[int] = pg.pk()

    with pytest.raises(pg.SchemaLintError, match="unique TEXT `code`"):

        class BadCodeType(pg.TypeTable, enum=OtherKind):
            bad_code_type_id: pg.Col[OtherKind] = pg.pk()
            code: pg.Col[str] = pg.col(unique=False)

    class IntKindType(pg.TypeTable, name="int_kind", enum=OtherKind):
        int_kind_id: pg.Col[OtherKind] = pg.pk()

    with pytest.raises(pg.SchemaLintError, match="uses OtherKind"):

        class DiscWrongEnum(pg.Table):
            disc_wrong_enum_id: pg.Col[int] = pg.pk()
            int_kind_id: pg.Col[UuidKind] = pg.discriminator(IntKindType.int_kind_id)

    with pytest.raises(pg.SchemaLintError, match="does not match"):

        class DiscWrongWidth(pg.Table):
            disc_wrong_width_id: pg.Col[int] = pg.pk()
            int_kind_id: pg.Col[pg.Int2] = pg.discriminator(IntKindType.int_kind_id)

    with pytest.raises(pg.SchemaLintError, match="does not match"):

        class DiscWrongType(pg.Table):
            disc_wrong_type_id: pg.Col[int] = pg.pk()
            int_kind_id: pg.Col[float] = pg.discriminator(IntKindType.int_kind_id)

    class PlainBase(pg.Table, name="plain_base"):
        plain_base_id: pg.Col[int] = pg.pk(default=pg.identity())
        label: pg.Col[str] = pg.col()

    with pytest.raises(pg.SchemaLintError, match="discriminator"):

        class BadStiChild(PlainBase, variant=OtherKind.X):
            pass

    # CTI lint contracts & plain-default CTI child
    with pytest.raises(pg.SchemaLintError, match="must subclass a concrete Table"):

        class BadCtiRoot(pg.Table, joined=True):
            pass

    with pytest.raises(pg.SchemaLintError, match="cannot inherit from STI variant"):

        class BadCtiFromSti(UuidVarA, joined=True):
            pass

    with pytest.raises(pg.SchemaLintError, match="single-column primary key"):

        class BadCtiComposite(CompositePkParent, joined=True):
            pass

    with pytest.raises(pg.SchemaLintError, match="cannot declare another PK"):

        class BadCtiOwnPk(PlainBase, joined=True):
            extra_id: pg.Col[int] = pg.pk()

    plain_five: Any = 5

    class GoodCti(PlainBase, joined=True):
        _helper_tag: ClassVar[str] = "ok"
        score: pg.Col[int] = plain_five
        created_at: pg.Col[datetime] = pg.col(default=pg.now())

    assert GoodCti.score.default == 5

    # Mixin private/ClassVar skip + diamond/override mixin dedup
    class MixA(pg.Table, abstract=True):
        _private: ClassVar[int] = 1
        shared: pg.Col[str] = pg.col()

    class MixB(MixA, abstract=True):
        shared: pg.Col[str] = pg.col(default="override")

    class MixB2(MixA, abstract=True):
        other_mix: pg.Col[str | None] = pg.col(default=None)

    class MixDiamond(MixB, MixB2, abstract=True):
        pass

    class MixConcrete(MixDiamond, name="mix_concrete"):
        mix_concrete_id: pg.Col[int] = pg.pk()

    assert "shared" in MixConcrete.__pg_columns__

    # Create/Patch unparameterized Pydantic guards, client-generated PK skip, & NOT NULL Patch.set
    class UuidPkModel(pg.Table, name="uuid_pk_model"):
        uuid_pk_model_id: pg.Col[UUID] = pg.pk(default=pg.uuidv7(client_generated=True))
        title: pg.Col[str] = pg.col()

    assert "uuid_pk_model_id" not in pg.Create.of(UuidPkModel, title="ok").to_dict()
    with pytest.raises(TypeError, match=r"Create\[T\]"):
        TypeAdapter(pg.Create)
    with pytest.raises(TypeError, match=r"Patch\[T\]"):
        TypeAdapter(pg.Patch)
    bad_patch_set: Any = pg.Patch.of(PlainBase)
    with pytest.raises(TypeError, match="NOT NULL"):
        bad_patch_set.set(PlainBase.label, None)
    assert pg.Patch(PlainBase, label=pg.UNSET).dirty_mask == 0

    # Create skips generated/discriminator/server_managed; Pydantic STI ignores sibling variant cols
    class UuidVarC(UuidSti, variant=UuidKind.C):
        other: pg.Col[str | None] = pg.col(default=None)

    c_sti = pg.Create.of(UuidVarA, note="hi")
    assert "note" in c_sti.to_dict()
    ta_sti = TypeAdapter(UuidSti)
    inst_sti = ta_sti.validate_python(
        {
            "uuid_sti_id": 1,
            "uuid_kind_id": UuidKind.A,
            "note": "n",
            "extra": "e",
            "other": None,
        }
    )
    assert isinstance(inst_sti, UuidVarA) and isinstance(UuidVarC(note="x"), UuidVarC)

    # Non-STI table with generated column validated without generated field in input dict
    class WithGenPyd(pg.Table, name="with_gen_pyd"):
        with_gen_pyd_id: pg.Col[int] = pg.pk(default=pg.identity())
        a: pg.Col[int] = pg.col()
        b: pg.Col[int] = pg.generated("a * 2", mode="virtual")

    g_inst = TypeAdapter(WithGenPyd).validate_python({"with_gen_pyd_id": 1, "a": 5})
    assert g_inst.a == 5 and g_inst.b is None

    # 2. Query / CTI / Join / Expr contracts
    assert pg.compile(pg.select(PlainBase)).sql.startswith("SELECT")
    assert pg.compile(pg.select_expr(pg.lit(OtherKind.X))).sql.startswith("SELECT")
    assert pg.compile(pg.select_expr(PlainBase.label)).sql.startswith("SELECT")
    assert pg.compile(pg.select(PlainBase).columns(pg.lead(PlainBase.label))).sql
    assert pg.compile(pg.select(PlainBase).columns(pg.lead(PlainBase.label, offset=2))).sql

    # Tuple comparison arity mismatch fails loudly
    with pytest.raises(ValueError, match="arity mismatch"):
        _ = pg.tuple_(PlainBase.plain_base_id, PlainBase.label) == (1,)

    # Update empty set, patch wrong table, allow_full_table empty reason
    with pytest.raises(ValueError, match=r"at least one \.set"):
        pg.compile(pg.update(PlainBase).where(PlainBase.plain_base_id == 1))
    wrong_patch: Any = pg.Patch(UuidSti, note="x")
    with pytest.raises(TypeError, match="Cannot apply Patch"):
        pg.update(PlainBase).patch(wrong_patch)
    with pytest.raises(ValueError, match="non-empty reason"):
        pg.update(PlainBase).allow_full_table(reason="")

    # insert_many skips generated columns
    class WithGen(pg.Table, name="with_gen"):
        with_gen_id: pg.Col[int] = pg.pk(default=pg.identity())
        a: pg.Col[int] = pg.col()
        b: pg.Col[int] = pg.generated("a * 2", mode="virtual")

    assert "b" not in pg.compile(pg.insert_many(WithGen, [WithGen(a=1)])).sql

    # CTI insert / insert_subtype compile & error contracts
    with pytest.raises(ValueError, match="no \\.values"):
        pg.compile(pg.insert(GoodCti))
    with pytest.raises(ValueError, match="ON CONFLICT"):
        pg.compile(pg.insert(GoodCti).values(GoodCti(label="x")).on_conflict_do_nothing())
    with pytest.raises(ValueError, match="OLD"):
        pg.compile(pg.insert(GoodCti).values(GoodCti(label="x")).returning(pg.old(GoodCti.label)))
    assert (
        "SELECT"
        in pg.compile(pg.insert(GoodCti).values(GoodCti(label="x")).returning(GoodCti.label)).sql
    )
    with pytest.raises(AttributeError, match="Unknown or parent-owned"):
        pg.insert_subtype(GoodCti, label="parent_col")
    with pytest.raises(TypeError, match="missing required"):
        pg.compile(pg.insert_subtype(GoodCti, plain_base_id=1))
    assert "INSERT INTO" in pg.compile(pg.insert_subtype(GoodCti, plain_base_id=1, score=9)).sql
    # CTI subtype UPDATE RETURNING parent column fails loudly
    with pytest.raises(ValueError, match="RETURNING cannot include parent"):
        pg.compile(
            pg.update(GoodCti)
            .set(score=10)
            .where(GoodCti.plain_base_id == 1)
            .returning(GoodCti.label)
        )

    # CTI parent + subtype with generated columns skip generated cols on insert / insert_subtype
    class GenCtiParent(pg.Table, name="gen_cti_parent"):
        gen_cti_parent_id: pg.Col[int] = pg.pk(default=pg.identity())
        x: pg.Col[int] = pg.col()
        x2: pg.Col[int] = pg.generated("x * 2", mode="virtual")

    class GenCtiChild(GenCtiParent, joined=True):
        y: pg.Col[int] = pg.col()
        y2: pg.Col[int] = pg.generated("y * 2", mode="virtual")

    gen_cti_sql = pg.compile(pg.insert(GenCtiChild).values(GenCtiChild(x=1, y=2))).sql
    assert 'INSERT INTO "gen_cti_parent" ("x")' in gen_cti_sql
    assert 'INSERT INTO "gen_cti_child" ("gen_cti_parent_id", "y")' in gen_cti_sql
    assert "y2" not in pg.compile(pg.insert_subtype(GenCtiChild, gen_cti_parent_id=1, y=2)).sql

    # Discriminated CTI insert_subtype auto-injects variant discriminator
    class DiscCtiRoot(pg.Table, name="disc_cti_root"):
        disc_cti_root_id: pg.Col[int] = pg.pk(default=pg.identity())
        int_kind_id: pg.Col[OtherKind] = pg.discriminator(IntKindType.int_kind_id)

    class DiscCtiSub(DiscCtiRoot, joined=True, variant=OtherKind.X):
        val: pg.Col[int] = pg.col()

    assert "int_kind_id" in pg.compile(pg.insert_subtype(DiscCtiSub, disc_cti_root_id=1, val=5)).sql

    # Join edge contracts: FK covered by PK/Unique, reversed on=(target, left), unindexed FK,
    # ambiguous reverse FK, no FK, CTE/scalar joins
    class JoinTarget(pg.Table, name="join_target"):
        join_target_id: pg.Col[int] = pg.pk(default=pg.identity())

    class JoinPkCovered(pg.Table, name="join_pk_cov", strict_pk=False):
        join_target_id: pg.Col[int] = pg.fk(JoinTarget.join_target_id, auto_index=False)
        __constraints__ = (pg.PrimaryKey(join_target_id),)

    class JoinUqCovered(pg.Table, name="join_uq_cov"):
        join_uq_cov_id: pg.Col[int] = pg.pk(default=pg.identity())
        join_target_id: pg.Col[int] = pg.fk(JoinTarget.join_target_id, auto_index=False)
        extra_id: pg.Col[int] = pg.col()
        __constraints__ = (
            pg.Unique(extra_id),
            pg.Unique(join_target_id, extra_id),
        )

    class JoinUnindexed(pg.Table, name="join_unidx"):
        join_unidx_id: pg.Col[int] = pg.pk(default=pg.identity())
        join_target_id: pg.Col[int] = pg.fk(JoinTarget.join_target_id, auto_index=False)
        other_col: pg.Col[int] = pg.col()

    class JoinDoubleRev(pg.Table, name="join_dbl"):
        join_dbl_id: pg.Col[int] = pg.pk(default=pg.identity())
        first_id: pg.Col[int] = pg.fk(JoinTarget.join_target_id)
        second_id: pg.Col[int] = pg.fk(JoinTarget.join_target_id)

    class Unrelated(pg.Table, name="unrelated"):
        unrelated_id: pg.Col[int] = pg.pk(default=pg.identity())

    assert pg.compile(pg.select(JoinPkCovered).join(JoinTarget)).sql
    assert pg.compile(pg.select(JoinUqCovered).join(JoinTarget)).sql
    # Reversed explicit 2-col on=(target_col, left_col) & non-FK explicit join column
    jt_alias = JoinTarget.alias("jt")
    assert pg.compile(
        pg.select(JoinUqCovered).join(
            jt_alias, on=(JoinUqCovered.join_target_id, jt_alias.join_target_id)
        )
    ).sql
    assert pg.compile(
        pg.select(JoinUnindexed).join(
            jt_alias, on=(JoinUnindexed.other_col, jt_alias.join_target_id)
        )
    ).sql
    assert pg.compile(
        pg.select(JoinPkCovered).join(
            jt_alias, on=(jt_alias.join_target_id, JoinPkCovered.join_target_id)
        )
    ).sql
    with pytest.raises(pg.JoinLintError, match="does not reference target"):
        pg.select(JoinPkCovered).join(
            Unrelated, on=(JoinPkCovered.join_target_id, JoinTarget.join_target_id)
        )
    with pytest.raises(pg.JoinLintError, match="cannot use USING"):
        pg.select(JoinPkCovered).join(
            jt_alias,
            on=(JoinPkCovered.join_target_id, jt_alias.join_target_id),
            require_using=True,
        )
    with pytest.raises(pg.JoinLintError, match="unindexed FK"):
        pg.compile(
            pg.select(JoinUnindexed).join(
                jt_alias, on=(JoinUnindexed.join_target_id, jt_alias.join_target_id)
            )
        )
    with pytest.raises(pg.JoinLintError, match="ambiguous join"):
        pg.select(JoinTarget).join(JoinDoubleRev)
    with pytest.raises(pg.JoinLintError, match="No foreign key relationship"):
        pg.select(JoinTarget).join(Unrelated)

    # CTE & scalar join error contracts
    cte_t = pg.cte("c_plain", pg.select(PlainBase))
    with pytest.raises(TypeError, match="explicit on="):
        pg.select(PlainBase).join(cte_t)
    with pytest.raises(TypeError, match="Unsupported left join column"):
        pg.select(PlainBase).join(cte_t, on=(pg.lit(1), cte_t.col("plain_base_id")))
    with pytest.raises(TypeError, match="Unsupported right join column"):
        pg.select(PlainBase).join(cte_t, on=(PlainBase.plain_base_id, pg.lit(1)))
    with pytest.raises(TypeError, match="Cannot join a Table"):
        pg.select(cte_t).join(PlainBase)
    # Valid CTE join using cte_t.col(...) on left and Col on right
    assert (
        "JOIN"
        in pg.compile(
            pg.select(PlainBase).join(
                cte_t, on=(cte_t.col("plain_base_id"), PlainBase.plain_base_id)
            )
        ).sql
    )
    assert (
        "JOIN"
        in pg.compile(
            pg.select(cte_t).join(
                cte_t, on=(cte_t.col("plain_base_id"), cte_t.col("plain_base_id"))
            )
        ).sql
    )

    # 3. Migrate pure-logic contracts (_models, _diff, _hazards, _ddl, _introspect)
    s_part = pg.PartitionSnapshot(strategy="range", columns=("ts",))
    s_temp = pg.TemporalSnapshot(
        name="tpk", columns=("room_id",), range_column="during", is_primary_key=True
    )
    assert s_part.to_dict()["strategy"] == "range"
    assert s_temp.to_dict()["is_primary_key"] is True

    unval_snap = pg.SchemaSnapshot(
        schema="public",
        tables={
            "t": pg.TableSnapshot(
                name="t",
                columns=(
                    pg.ColumnSnapshot(
                        name="t_id", pg_type="bigint", primary_key=True, identity=True
                    ),
                    pg.ColumnSnapshot(name="tags", pg_type="text[]", default_sql="(('a)b'))"),
                    pg.ColumnSnapshot(
                        name="amt", pg_type="numeric(12)", default_sql="CURRENT_TIMESTAMP"
                    ),
                    pg.ColumnSnapshot(name="custom", pg_type="citext"),
                ),
                foreign_keys=(
                    pg.FkSnapshot(
                        name="fk_unval",
                        columns=("t_id",),
                        ref_schema="public",
                        ref_table="t",
                        ref_columns=("t_id",),
                        validated=False,
                    ),
                ),
                checks=(pg.CheckSnapshot(name="chk_unval", expr_sql="amt > 0", validated=False),),
            )
        },
    )
    assert ("t", "fk_unval") in unval_snap.unvalidated_constraints
    assert ("t", "chk_unval") in unval_snap.unvalidated_constraints

    # diff_snapshots: SetColumnDefault, ValidateConstraint (FK & CHECK), AddForeignKey, detect_drift
    target_snap = pg.SchemaSnapshot(
        schema="public",
        tables={
            "t": pg.TableSnapshot(
                name="t",
                columns=(
                    pg.ColumnSnapshot(
                        name="t_id", pg_type="bigint", primary_key=True, identity=True
                    ),
                    pg.ColumnSnapshot(name="tags", pg_type="text[]", default_sql="'{}'"),
                    pg.ColumnSnapshot(
                        name="amt", pg_type="numeric(12)", default_sql="CURRENT_TIMESTAMP"
                    ),
                    pg.ColumnSnapshot(name="custom", pg_type="citext"),
                ),
                foreign_keys=(
                    pg.FkSnapshot(
                        name="fk_unval",
                        columns=("t_id",),
                        ref_schema="public",
                        ref_table="t",
                        ref_columns=("t_id",),
                        validated=True,
                    ),
                    pg.FkSnapshot(
                        name="fk_new",
                        columns=("amt",),
                        ref_schema="public",
                        ref_table="t",
                        ref_columns=("t_id",),
                        validated=True,
                    ),
                ),
                checks=(pg.CheckSnapshot(name="chk_unval", expr_sql="amt > 0", validated=True),),
            )
        },
    )
    d_ops = pg.diff_snapshots(unval_snap, target_snap)
    d_kinds = {op.op_kind for op in d_ops}
    assert {"set_column_default", "validate_constraint", "add_foreign_key"} <= d_kinds

    drift_rep = pg.detect_drift(recorded=unval_snap, live=target_snap)
    assert not drift_rep.in_sync
    assert pg.detect_drift(recorded=unval_snap, live=unval_snap).items == ()

    # Hazards: NOT NULL without default, narrowing varchar/numeric, non-numeric widening
    haz_plan = pg.compile_plan(
        (
            pg.AddColumn(
                table="t",
                column=pg.ColumnSnapshot(name="req", pg_type="text", nullable=False),
            ),
            pg.AlterColumnType(
                table="t",
                column="c1",
                old_type="character varying(64)",
                new_type="character varying(16)",
            ),
            pg.AlterColumnType(
                table="t", column="c2", old_type="numeric(10,2)", new_type="numeric(8,2)"
            ),
            pg.AlterColumnType(table="t", column="c3", old_type="numeric(10,2)", new_type="text"),
            pg.EnableRls(table="t", force=False),
            pg.SyncTypeTable(table="empty_tt", pk_column="id", pk_pg_type="text", seeds=()),
            pg.SyncTypeTable(
                table="str_tt", pk_column="id", pk_pg_type="text", seeds=(("k", "code"),)
            ),
        ),
        version="0001",
        name="haz",
        schema="public",
    )
    haz_codes = {h.code for h in haz_plan.hazards}
    assert "add_not_null_without_default" in haz_codes
    assert "alter_column_type_rewrite" in haz_codes

    # snapshot_from_tables skips temp & read_only tables, handles no_action & auto_index=False
    class TmpTbl(pg.Table, temp=True):
        val: pg.Col[int] = pg.col()

    class RoTbl(pg.Table, read_only=True):
        val: pg.Col[int] = pg.col()

    class NoActionChild(pg.Table, name="no_act"):
        no_act_id: pg.Col[int] = pg.pk()
        plain_base_id: pg.Col[int] = pg.fk(
            PlainBase.plain_base_id, on_delete="no_action", auto_index=False
        )

    # detect_drift ignores DropIndex on invalid_indexes already reported separately
    inv_idx = pg.IndexSnapshot(name="idx_broken", columns=("amt",), valid=False)
    valid_idx = pg.IndexSnapshot(name="idx_broken", columns=("other",), valid=True)
    snap_with_inv = pg.SchemaSnapshot(
        schema="public",
        tables=MappingProxyType(
            {
                "t": pg.TableSnapshot(
                    name="t",
                    columns=(pg.ColumnSnapshot(name="t_id", pg_type="bigint", primary_key=True),),
                    indexes=(inv_idx,),
                )
            }
        ),
    )
    snap_clean = pg.SchemaSnapshot(
        schema="public",
        tables={
            "t": pg.TableSnapshot(
                name="t",
                columns=(pg.ColumnSnapshot(name="t_id", pg_type="bigint", primary_key=True),),
                indexes=(valid_idx,),
            )
        },
    )
    inv_drift = pg.detect_drift(recorded=snap_clean, live=snap_with_inv)
    assert inv_drift.invalid_indexes == (("t", "idx_broken"),)
    assert any(i.kind == "create_index" for i in inv_drift.items)
    assert not any(i.kind == "drop_index" for i in inv_drift.items)

    # Circular FK table that ALSO has a non-deferred FK (covers diff_snapshots defer_set filter)
    cyc_a = pg.TableSnapshot(
        name="cyc_a",
        columns=(
            pg.ColumnSnapshot(name="cyc_a_id", pg_type="bigint", primary_key=True),
            pg.ColumnSnapshot(name="cyc_b_id", pg_type="bigint"),
            pg.ColumnSnapshot(name="plain_id", pg_type="bigint"),
        ),
        foreign_keys=(
            pg.FkSnapshot(
                name="fk_a_b",
                columns=("cyc_b_id",),
                ref_schema="public",
                ref_table="cyc_b",
                ref_columns=("cyc_b_id",),
            ),
            pg.FkSnapshot(
                name="fk_a_plain",
                columns=("plain_id",),
                ref_schema="public",
                ref_table="plain_base",
                ref_columns=("plain_base_id",),
            ),
        ),
    )
    cyc_b = pg.TableSnapshot(
        name="cyc_b",
        columns=(
            pg.ColumnSnapshot(name="cyc_b_id", pg_type="bigint", primary_key=True),
            pg.ColumnSnapshot(name="cyc_a_id", pg_type="bigint"),
        ),
        foreign_keys=(
            pg.FkSnapshot(
                name="fk_b_a",
                columns=("cyc_a_id",),
                ref_schema="public",
                ref_table="cyc_a",
                ref_columns=("cyc_a_id",),
            ),
        ),
    )
    assert pg.diff_snapshots(
        pg.SchemaSnapshot(schema="public", tables={}),
        pg.SchemaSnapshot(schema="public", tables={"cyc_a": cyc_a, "cyc_b": cyc_b}),
    )

    # snapshot_from_tables skips abstract/temp/read_only and normalizes arrays/numerics/exprs
    class RichNorm(pg.Table, name="rich_norm"):
        rich_norm_id: pg.Col[int] = pg.pk()
        tags: pg.Col[list[str]] = pg.col()
        score: pg.Col[Annotated[Decimal, pg.Numeric(precision=12)]] = pg.col()
        __constraints__ = (
            pg.Index(tags, name="idx_rich_tags", where="TRUE"),
            pg.Check(expr_sql="(('a)b'))::text = 'a)b'", name="chk_paren_lit"),
        )

    snap_rich = pg.snapshot_from_tables(
        MixA, TmpTbl, RoTbl, PlainBase, NoActionChild, RichNorm, schema="public"
    )
    assert snap_rich.tables["rich_norm"].column_map()["tags"].pg_type == "text[]"
    assert snap_rich.tables["rich_norm"].column_map()["score"].pg_type == "numeric(12)"
    assert snap_rich.tables["rich_norm"].indexes[0].where_sql == "true"
    assert pg.create_index("t", "c", where_sql="(('a)b'))::text").index.where_sql == "'a)b'"
    assert (
        pg.add_column(PlainBase.label).column.pg_type == "text"
        and pg.TableSnapshot.from_dict(
            {
                "name": "x",
                "columns": [{"name": "x_id", "pg_type": "citext"}],
            }
        )
        .columns[0]
        .pg_type
        == "citext"
    )

    # 4. Telemetry & testing.py helper contracts
    class _SpanNoEnd:
        pass

    class _MinTracer:
        def start_span(self, name: str, *, attributes: dict[str, Any]) -> _SpanNoEnd:
            return _SpanNoEnd()

    pg.OtelTelemetry(_MinTracer()).on_flush(
        pg.WireFlushInfo(
            wave_index=0,
            sync_count=1,
            bytes_sent=1,
            bytes_recv=1,
            wall_us=1,
            pool_wait_us=0,
            statements=(),
        )
    )
    pg.LoggingTelemetry(slow_query_ms=60_000.0, log_all=False).on_flush(
        pg.WireFlushInfo(
            wave_index=0,
            sync_count=1,
            bytes_sent=1,
            bytes_recv=1,
            wall_us=1,
            pool_wait_us=0,
            statements=(),
        )
    )

    # testing.py serializer & readme check coverage (naive datetime, duplicate name, clean check)
    ext_cls = make_syrupy_extension()
    ext = ext_cls()

    class _Loc:
        snapshot_name = "test_foo[pg18]"

    assert ext_cls.get_snapshot_name(test_location=_Loc(), index=2) == "test_foo.2"
    assert "<datetime(naive)>" in ext.serialize(
        GoodCti(label="x", created_at=datetime(2026, 1, 1, 0, 0))
    )

    readme_p = tmp_path / "README.md"
    with pytest.raises(AssertionError, match="Missing generated artifact"):
        write_or_check_readme(readme_p, "# hi\n", update=False, check=True)
    write_or_check_readme(readme_p, "# hi\n", update=True, check=False)
    write_or_check_readme(readme_p, "# hi\n", update=False, check=True)
    write_or_check_readme(readme_p, "# hi\n", update=False, check=False)
    with pytest.raises(AssertionError, match="Artifact drift"):
        write_or_check_readme(readme_p, "# changed\n", update=False, check=True)
