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
