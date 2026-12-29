from decimal import Decimal
from typing import Annotated, Any

import pytest

import pgdorm as pgd
from pgdorm.model import resolve_pg_type
from tests.test_support.dorm import (
    Bath,
    DoorEvent,
    Dormitory,
    Guest,
    KeycardIssue,
    Region,
    Room,
    SpeciesType,
    StayQuote,
)


def test_column_first_sugar_and_positional_constraints() -> None:
    # Column-first helpers validate and resolve PG types cleanly.
    assert (
        resolve_pg_type(pgd.Col[Annotated[str, pgd.types.MaxLen(32)]], col_origin=pgd.Col).pg_type
        == "varchar(32)"
    )
    assert (
        resolve_pg_type(
            pgd.Col[Annotated[Decimal, pgd.types.Numeric(8, 2)]], col_origin=pgd.Col
        ).pg_type
        == "numeric(8,2)"
    )
    assert (
        resolve_pg_type(
            pgd.Col[Annotated[Decimal, pgd.types.Numeric(6)]], col_origin=pgd.Col
        ).pg_type
        == "numeric(6)"
    )

    assert Dormitory.code.pg_type == "varchar(8)"
    assert Dormitory.code.max_length == 8
    assert Dormitory.code.unique is True
    assert Dormitory.city_tax.pg_type == "numeric(10,2)"

    assert Dormitory.dormitory_id.identity is True
    assert Room.room_id.identity is True
    assert KeycardIssue.keycard_issue_id.identity is True
    assert KeycardIssue.guest_id.identity is False
    assert KeycardIssue.guest_id.partition_key is True
    assert SpeciesType.__pg_columns__["species_type_id"].identity is False

    g = Guest(email="ada@dorm.io", first_name="Ada", last_name="Herd")
    g_explicit = Guest(guest_id=42, email="ada@dorm.io", first_name="Ada", last_name="Herd")
    assert g_explicit.guest_id == 42
    assert g.peanut_points == 0

    room_spec = Room._to_ir_spec()
    room_pk = next(c for c in room_spec.columns if c.name == "room_id")
    assert room_pk.identity is True
    assert room_spec.pk_order == ("room_id",)
    assert any(c.expr_sql == "max_weight_kg >= 500" for c in Room.__pg_resolved_checks__)
    assert Dormitory.code.unique is True

    bath_spec = Bath._to_ir_spec()
    bath_pk = next(c for c in bath_spec.columns if c.name == "bath_id")
    assert bath_pk.identity is True
    assert bath_spec.pk_order == ("bath_id",)
    assert Bath.room_fixture_id.unique is True
    assert any(
        fk.ref_table == "room_fixture" and fk.ref_columns == ("room_fixture_id",)
        for fk in Bath.__pg_resolved_fks__
    )
    assert Region.parent_region_id.fk is not None
    assert Region.parent_region_id.fk.ref_table == "region"
    assert Region.parent_region_id.fk.ref_column == "region_id"
    assert any(
        fk.columns == ("dormitory_id", "rate_plan_id") and fk.ref_table == "rate_plan"
        for fk in StayQuote.__pg_resolved_fks__
    )


@pytest.mark.negative_guardrail
def test_column_first_sugar_validation_errors() -> None:
    S, E, OD = pgd.errors.SchemaLintError, pgd.enums, pgd.enums.OnDelete.NO_ACTION
    for fn in (pgd.public_id, pgd.generated, pgd.created_at, pgd.updated_at):
        with pytest.raises(S, match=r"init=\.\.\.\) must be False"):
            fn(init=True)  # ty: ignore[invalid-argument-type]
    with pytest.raises(S, match=r"init=\.\.\.\) must be False"):
        pgd.discriminator(SpeciesType, init=True)  # ty: ignore[invalid-argument-type]
    for fn_num, args, m in (
        (pgd.types.MaxLen, (0,), "positive int"),
        (pgd.types.MaxLen, (True,), "positive int"),
        (pgd.types.Numeric, (0,), ">= 1"),
        (pgd.types.Numeric, (5, 6), "0 <= scale <= 5"),
        (pgd.types.Numeric, (5, -1), "0 <= scale <= 5"),
    ):
        num_ctor: Any = fn_num
        with pytest.raises(S, match=m):
            num_ctor(*args)
    bd: Any = "immediate"
    bs: Any = "a > 0"
    de = DoorEvent.door_event_id
    for exc, m, call in (
        (TypeError, "DeferMode", lambda: pgd.self_fk(defer=bd, on_delete=OD)),
        (
            TypeError,
            "DeferMode",
            lambda: pgd.ForeignKey((de,), (DoorEvent.scanned_at,), defer=bd, on_delete=OD),
        ),
        (S, "single-column primary key", lambda: pgd.fk(DoorEvent, on_delete=OD)),
        (TypeError, r"pg\.Check", lambda: pgd.Check(bs)),
        (TypeError, r"pg\.Index", lambda: pgd.Index(de, where=bs)),
        (TypeError, r"pg\.PartitionBy", lambda: pgd.PartitionBy.range(bs)),
        (TypeError, r"pg\.Generated", lambda: pgd.Generated(bs, de)),
        (TypeError, r"pg\.Generated", lambda: pgd.Generated(de, bs)),
    ):
        with pytest.raises(exc, match=m):
            call()

    def _bad(m: str, n: str, ann: dict[str, Any], vals: dict[str, Any], **kw: Any) -> None:
        with pytest.raises(S, match=m):
            type(n, (pgd.Table,), {"__annotations__": ann, **vals}, **kw)

    ci = pgd.Col[int]
    _bad(
        r"MaxLen\(10\) only applies",
        "BadML",
        {"bad_ml_id": ci, "n": pgd.Col[Annotated[int, pgd.types.MaxLen(10)]]},
        {"bad_ml_id": pgd.pk()},
        schema="public",
    )
    _bad(
        r"Numeric\(10\) only applies",
        "BadPr",
        {"bad_pr_id": ci, "s": pgd.Col[Annotated[str, pgd.types.Numeric(10, 2)]]},
        {"bad_pr_id": pgd.pk()},
        schema="public",
    )
    _bad(
        "unknown column",
        "BadSf",
        {"bad_sf_id": ci, "p": pgd.Col[int | None]},
        {"bad_sf_id": pgd.pk(), "p": pgd.self_fk(target_col="nope", default=None, on_delete=OD)},
        schema="public",
    )
    _bad(
        "single-column primary key",
        "BadMp",
        {"a": ci, "b": ci, "p": pgd.Col[int | None]},
        {"a": pgd.pk(), "b": pgd.pk(), "p": pgd.self_fk(default=None, on_delete=OD)},
        temp=E.OnCommit.DELETE_ROWS,
    )


def test_constraint_name_exclude_and_schema_isolation() -> None:
    from tests.test_support.model_fixtures import ExcludeEventA, SameNameA, SameNameB

    ex_name = pgd.constraint_name(
        ExcludeEventA,
        ExcludeEventA.room_code,
        ExcludeEventA.span,
        kind=pgd.enums.ConstraintKind.EXCLUDE,
    )
    assert ex_name == ExcludeEventA.__pg_resolved_excludes__[0].name

    with pytest.raises(ValueError, match="does not belong"):
        pgd.constraint_name(SameNameA.SharedRow, SameNameB.SharedRow.code)


def test_error_match_schema_checks_and_new_violation_matchers() -> None:
    from pgdorm.model import auto_ex_ident, auto_temporal_ident, auto_uq_ident
    from tests.test_support.model_fixtures import SlotHold

    tu = pgd.TemporalUnique(SlotHold.room_code, SlotHold.span)
    ex = pgd.Exclude((SlotHold.room_code, "="), (SlotHold.span, "&&"))
    tu_name = auto_temporal_ident("slot_hold", ("room_code",), "span", is_pk=False)
    ex_name = auto_ex_ident("slot_hold", "gist", [("room_code", "="), ("span", "&&")])

    ev = pgd.errors.ExclusionViolationError("exclusion")
    ev.schema_name = "booking_s"
    ev.table_name = "slot_hold"
    ev.constraint_name = tu_name
    assert ev.matches(tu_name)
    assert ev.matches(tu)
    assert not ev.matches(123)  # ty: ignore[invalid-argument-type]
    ev.schema_name = "other_s"
    assert not ev.matches(tu)
    ev.schema_name = "booking_s"
    ev.constraint_name = ex_name
    assert ev.matches(ex)
    ev.constraint_name = None
    assert not ev.matches(ex)

    nn = pgd.errors.NotNullViolationError("not null")
    nn.schema_name = "booking_s"
    nn.table_name = "slot_hold"
    nn.column_name = "room_code"
    nn.constraint_name = None
    assert nn.matches("room_code")
    assert nn.matches(SlotHold.room_code)
    assert not nn.matches(123)  # ty: ignore[invalid-argument-type]
    nn.schema_name = "other_s"
    assert not nn.matches(SlotHold.room_code)

    rv = pgd.errors.RestrictViolationError("restrict")
    rv.schema_name = "booking_s"
    rv.table_name = "slot_hold"
    rv.constraint_name = "fk__custom"
    assert rv.matches("fk__custom")
    assert not rv.matches(SlotHold.room_code)

    uv = pgd.errors.UniqueViolationError("unique")
    uv.schema_name = "other_s"
    uv.table_name = "slot_hold"
    uv.constraint_name = auto_uq_ident("slot_hold", ("room_code",))
    assert not uv.matches(SlotHold.room_code)


def test_expr_like_params_ne_all_range_ops_and_case_typeform() -> None:
    p = pgd.param("pat", str)
    q = pgd.select(Room).where(
        Room.number.like(p)
        & Room.number.not_like(p)
        & Room.number.ilike(p)
        & pgd.func("lower", Room.number, returns=str).ne_all(["101", "102"])
        & pgd.lit(pgd.types.Range(1, 5), pg_type="int4range").overlaps(pgd.types.Range(3, 6))
        & pgd.lit(pgd.types.Range(1, 5), pg_type="int4range").contains(3)
        & pgd.lit(pgd.types.Range(1, 5), pg_type="int4range").contains(pgd.types.Range(2, 4))
    )
    sql = pgd.compile(q).sql
    assert "LIKE $1" in sql
    assert "NOT LIKE $2" in sql
    assert "ILIKE $3" in sql
    assert "<> ALL($4)" in sql
    assert "&&" in sql
    assert "@>" in sql

    c_expr = pgd.case((Room.floor > 1, pgd.lit(1)), else_=pgd.lit(0), pg_type=pgd.types.Int4)
    assert c_expr._pg_type == "int4"


@pytest.mark.negative_guardrail
def test_combined_abstract_tables_slots_mro_hooks_and_super_deduplication() -> None:
    import importlib
    from datetime import date, datetime
    from decimal import Decimal

    from tests.test_support.dorm import PaymentMethodType, Region

    mb_mod = importlib.import_module("pgdorm.model._schema._meta_build")
    str_slot_base = type("_StrSlotBase", (), {"__slots__": "_col_ephemeral"})
    ns_dedup, _, _ = mb_mod.build_slot_namespace({}, (str_slot_base,), ["ephemeral"])
    assert ns_dedup["__slots__"] == ("_pg_supplied_mask", "_pg_omitted_mask", "_pg_xmin")

    class EmptySlotMethodMixin:
        __slots__ = ()

        def label_tag(self) -> str:
            return "tagged"

    class Audited(pgd.Table, abstract=True):
        created_at: pgd.Col[datetime] = pgd.created_at()
        actor: pgd.Col[str] = pgd.col(default="system")

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (
                pgd.Index(pgd.Index.desc(cls.created_at)),
                pgd.Check(cls.actor != ""),
            )

        @classmethod
        def __default_filter__(cls) -> pgd.Expr[bool]:
            return cls.actor != "hidden_bot"

        @classmethod
        def __preserved_constraints__(cls) -> tuple[str, ...]:
            return ("ck_legacy_audit",)

    class SoftDelete(pgd.Table, abstract=True):
        deleted: pgd.Col[bool] = pgd.col(default=False)

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (pgd.Index(cls.deleted),)

        @classmethod
        def __default_filter__(cls) -> pgd.Expr[bool]:
            return cls.deleted.is_false()

        @classmethod
        def __preserved_constraints__(cls) -> tuple[str, ...]:
            return ("ck_legacy_soft_delete",)

    assert Audited.__slots__ == ()
    assert SoftDelete.__slots__ == ()
    assert not hasattr(Audited.__pg_meta__, "has_base_slots")

    class NoteForward(EmptySlotMethodMixin, Audited, SoftDelete, schema="app"):
        note_forward_id: pgd.Col[int] = pgd.pk()
        slug: pgd.Col[str] = pgd.col()

    class NoteReverse(SoftDelete, Audited, schema="app"):
        note_reverse_id: pgd.Col[int] = pgd.pk()
        slug: pgd.Col[str] = pgd.col()

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (
                *super().__constraints__(),
                pgd.Unique(cls.slug),
                pgd.Index(pgd.func("lower", cls.slug), include=(cls.actor,)),
                pgd.Index(pgd.Index.asc(pgd.func("upper", cls.slug))),
            )

        @classmethod
        def __default_filter__(cls) -> pgd.Expr[bool]:
            base_pred = super().__default_filter__()
            assert base_pred is not None
            return base_pred & (cls.slug != "draft")

        @classmethod
        def __preserved_constraints__(cls) -> tuple[str, ...]:
            return (*super().__preserved_constraints__(), "ck_legacy_note")

    for tbl, slug_val in ((NoteForward, "a"), (NoteReverse, "b")):
        row = tbl(slug=slug_val)
        assert not hasattr(row, "__dict__")
        assert row.actor == "system"
        assert row.deleted is False
        bad_attr = "undeclared_attr"
        with pytest.raises(AttributeError):
            setattr(row, bad_attr, 1)

    assert NoteForward(slug="a").label_tag() == "tagged"
    assert {ix.columns for ix in NoteForward.__pg_resolved_indexes__} == {
        ("deleted",),
        ("created_at",),
    }
    assert [ck.expr_sql for ck in NoteForward.__pg_resolved_checks__] == ["actor <> ''"]
    assert NoteForward.__pg_preserved_constraints__ == (
        "ck_legacy_soft_delete",
        "ck_legacy_audit",
    )

    assert len(NoteReverse.__pg_resolved_checks__) == 1
    assert len(NoteReverse.__pg_resolved_uniques__) == 1
    assert {ix.columns for ix in NoteReverse.__pg_resolved_indexes__} == {
        ("created_at",),
        ("deleted",),
        ("lower(slug)",),
        ("upper(slug)",),
    }
    assert NoteReverse.__pg_preserved_constraints__ == (
        "ck_legacy_audit",
        "ck_legacy_soft_delete",
        "ck_legacy_note",
    )

    fwd_sql = pgd.compile(pgd.select(NoteForward)).sql
    assert "WHERE deleted IS FALSE AND actor <> $1" in fwd_sql
    alias_sql = pgd.compile(pgd.select(NoteForward.alias("nf"))).sql
    assert "nf.deleted IS FALSE" in alias_sql
    assert "nf.actor <> $1" in alias_sql

    rev_sql = pgd.compile(pgd.select(NoteReverse)).sql
    assert rev_sql.count("deleted IS FALSE") == 1
    assert rev_sql.count("actor <>") == 1
    assert rev_sql.count("slug <>") == 1

    class UnfilteredAudited(Audited, abstract=True):
        __default_filter__ = None

    class PartialFilterA(UnfilteredAudited, SoftDelete, schema="app"):
        partial_filter_a_id: pgd.Col[int] = pgd.pk()

    class PartialFilterB(SoftDelete, UnfilteredAudited, schema="app"):
        partial_filter_b_id: pgd.Col[int] = pgd.pk()

    for pf_cls in (PartialFilterA, PartialFilterB):
        pf_sql = pgd.compile(pgd.select(pf_cls)).sql
        assert "deleted IS FALSE" in pf_sql
        assert "actor <>" not in pf_sql

    class NoneFilterA(pgd.Table, abstract=True):
        @classmethod
        def __default_filter__(cls) -> pgd.Expr[bool] | None:
            return None

    class NoneFilterB(pgd.Table, abstract=True):
        @classmethod
        def __default_filter__(cls) -> pgd.Expr[bool] | None:
            return None

    class BothNoneFiltered(NoneFilterA, NoneFilterB, schema="app"):
        both_none_filtered_id: pgd.Col[int] = pgd.pk()
        __default_filter__ = NoneFilterA.__dict__["__default_filter__"]

    assert len(BothNoneFiltered.__pg_filters__) == 2
    assert "WHERE" not in pgd.compile(pgd.select(BothNoneFiltered)).sql

    class RlsMixinA(pgd.Table, abstract=True, rls=True):
        tenant_id: pgd.Col[int] = pgd.col(default=1)

        @classmethod
        def __policies__(cls) -> tuple[pgd.Policy, ...]:
            return (pgd.Policy("pol_tenant_a", using=cls.tenant_id > 0),)

    class RlsMixinB(pgd.Table, abstract=True):
        region_id: pgd.Col[int | None] = pgd.col(default=None)

        @classmethod
        def __policies__(cls) -> tuple[pgd.Policy, ...]:
            return (
                pgd.Policy(
                    "pol_region_b",
                    cmd=pgd.enums.PolicyCmd.SELECT,
                    using=cls.region_id.is_not_null(),
                ),
            )

    class CombinedRlsAbstract(RlsMixinA, RlsMixinB, abstract=True):
        pass

    class CombinedRlsUnforcedAbstract(RlsMixinA, abstract=True, force_rls=False):
        pass

    class CombinedRlsDisabledAbstract(RlsMixinA, abstract=True, rls=False):
        pass

    assert CombinedRlsAbstract.__pg_rls_enabled__ is True
    assert CombinedRlsAbstract.__pg_rls_forced__ is True
    assert CombinedRlsUnforcedAbstract.__pg_rls_forced__ is False
    assert CombinedRlsDisabledAbstract.__pg_rls_enabled__ is False

    class ParentTenant(RlsMixinA, schema="app"):
        parent_tenant_id: pgd.Col[int] = pgd.pk()

    class AltParentTenant(RlsMixinA, schema="app"):
        alt_parent_tenant_id: pgd.Col[int] = pgd.pk()

    class RlsNoteBase(CombinedRlsAbstract, abstract=True):
        parent_tenant_id: pgd.Col[int] = pgd.fk(ParentTenant, on_delete=pgd.enums.OnDelete.CASCADE)
        alt_parent_tenant_id: pgd.Col[int] = pgd.fk(
            AltParentTenant, on_delete=pgd.enums.OnDelete.CASCADE
        )

        @classmethod
        def __policies__(cls) -> tuple[pgd.Policy, ...]:
            return (
                pgd.Policy(
                    "pol_parent_del",
                    cmd=pgd.enums.PolicyCmd.DELETE,
                    using=pgd.policy_of(ParentTenant, via=cls.parent_tenant_id),
                ),
                pgd.Policy(
                    "pol_parent_ins_via",
                    cmd=pgd.enums.PolicyCmd.INSERT,
                    with_check=pgd.policy_of(AltParentTenant, via=cls.alt_parent_tenant_id),
                ),
            )

    class RlsNote(RlsNoteBase, SoftDelete, schema="app"):
        rls_note_id: pgd.Col[int] = pgd.pk()

        @classmethod
        def __policies__(cls) -> tuple[pgd.Policy, ...]:
            return (
                *super().__policies__(),
                pgd.Policy(
                    "pol_parent_ins",
                    cmd=pgd.enums.PolicyCmd.INSERT,
                    with_check=pgd.policy_of(ParentTenant),
                ),
            )

    assert [p.name for p in RlsNote.__pg_resolved_policies__] == [
        "pol_region_b",
        "pol_tenant_a",
        "pol_parent_del",
        "pol_parent_ins_via",
        "pol_parent_ins",
    ]

    class GenMixinA(pgd.Table, abstract=True):
        base_num: pgd.Col[int] = pgd.col(default=1)
        doubled: pgd.Col[int] = pgd.generated()

        @classmethod
        def __generated__(cls) -> tuple[pgd.Generated, ...]:
            return (pgd.Generated(cls.doubled, cls.base_num * 2),)

    class GenMixinB(pgd.Table, abstract=True):
        tripled: pgd.Col[int] = pgd.generated()

        @classmethod
        def __generated__(cls) -> tuple[pgd.Generated, ...]:
            return (pgd.Generated(cls.tripled, pgd.lit(3)),)

    class CombinedGenTable(GenMixinA, GenMixinB, schema="app"):
        combined_gen_table_id: pgd.Col[int] = pgd.pk()

        @classmethod
        def __generated__(cls) -> tuple[pgd.Generated, ...]:
            return (*super().__generated__(),)

    assert CombinedGenTable.doubled.generated is not None
    assert CombinedGenTable.tripled.generated is not None

    class TemporalExcludeBase(pgd.Table, abstract=True):
        region_id: pgd.Col[int | None] = pgd.col(default=None)
        alt_region_id: pgd.Col[int] = pgd.col(default=1)
        span: pgd.Col[pgd.types.Range[date]] = pgd.col()

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (
                pgd.TemporalUnique(cls.region_id, cls.span),
                pgd.Exclude((cls.span, "&&")),
                pgd.ForeignKey(
                    (cls.region_id,),
                    (Region.region_id,),
                    on_delete=pgd.SetNull(cls.region_id),
                ),
                pgd.ForeignKey(
                    (cls.alt_region_id,),
                    (Region.region_id,),
                    on_delete=pgd.enums.OnDelete.CASCADE,
                ),
            )

    class TemporalExcludeChild(TemporalExcludeBase, schema="app"):
        temporal_exclude_child_id: pgd.Col[int] = pgd.pk()

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (*super().__constraints__(),)

    assert len(TemporalExcludeChild.__pg_resolved_temporal__) == 1
    assert len(TemporalExcludeChild.__pg_resolved_excludes__) == 1
    assert len(TemporalExcludeChild.__pg_resolved_fks__) == 2

    class PartBase(pgd.Table, abstract=True):
        bucket: pgd.Col[int] = pgd.partition_key()

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (pgd.PartitionBy.hash(cls.bucket),)

    class PartChild(PartBase, schema="app"):
        part_child_id: pgd.Col[int] = pgd.pk()

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (*super().__constraints__(),)

    assert PartChild.__pg_partition_by__ is not None

    class ExtPartBase(pgd.Table, abstract=True):
        ts_col: pgd.Col[int] = pgd.partition_key()

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (pgd.ExternalPartition(pgd.Extension("timescaledb"), cls.ts_col),)

    class ExtPartChild(ExtPartBase, schema="app"):
        ext_part_child_id: pgd.Col[int] = pgd.pk()

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (*super().__constraints__(),)

    assert ExtPartChild.__pg_external_partition__ is not None

    class StiAuditRoot(Audited, SoftDelete, schema="app"):
        sti_audit_root_id: pgd.Col[int] = pgd.pk()
        payment_method_type_id: pgd.Col[PaymentMethodType] = pgd.discriminator(PaymentMethodType)
        amount: pgd.Col[Decimal] = pgd.col()

    class CardMetaMixin(pgd.Table, abstract=True):
        network: pgd.Col[str] = pgd.col(default="visa")

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (pgd.Check(cls.network != ""),)

        @classmethod
        def __default_filter__(cls) -> pgd.Expr[bool]:
            return cls.network != "blocked"

    class StiCardVar(CardMetaMixin, StiAuditRoot, variant=PaymentMethodType.CARD):
        card_last4: pgd.Col[str] = pgd.col()

    class StiTransferVar(StiAuditRoot, variant=PaymentMethodType.TRANSFER):
        iban: pgd.Col[str] = pgd.col()

    class StiUnfilteredVar(StiAuditRoot, variant=PaymentMethodType.VOUCHER):
        voucher_code: pgd.Col[str] = pgd.col()
        __default_filter__ = None

    assert "_col_iban" not in StiCardVar.__slots__
    assert "_col_card_last4" not in StiTransferVar.__slots__
    assert "_col_network" not in StiTransferVar.__slots__
    card_row = StiCardVar(amount=Decimal("9.99"), card_last4="1234")
    assert not hasattr(card_row, "__dict__")
    assert card_row.network == "visa"
    card_sql = pgd.compile(pgd.select(StiCardVar)).sql
    assert "deleted IS FALSE" in card_sql
    assert "actor <>" in card_sql
    assert "network <>" in card_sql
    voucher_sql = pgd.compile(pgd.select(StiUnfilteredVar)).sql
    assert "deleted IS FALSE" not in voucher_sql
    assert "actor <>" not in voucher_sql
