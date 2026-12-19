from decimal import Decimal
from typing import Annotated, Any

import pytest

import pgdorm as pg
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
        resolve_pg_type(pg.Col[Annotated[str, pg.MaxLen(32)]], col_origin=pg.Col).pg_type
        == "varchar(32)"
    )
    assert (
        resolve_pg_type(pg.Col[Annotated[Decimal, pg.Numeric(8, 2)]], col_origin=pg.Col).pg_type
        == "numeric(8,2)"
    )
    assert (
        resolve_pg_type(pg.Col[Annotated[Decimal, pg.Numeric(6)]], col_origin=pg.Col).pg_type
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


def test_column_first_sugar_validation_errors() -> None:
    with pytest.raises(pg.SchemaLintError, match="positive int"):
        pg.MaxLen(0)
    with pytest.raises(pg.SchemaLintError, match="positive int"):
        pg.MaxLen(True)
    with pytest.raises(pg.SchemaLintError, match=">= 1"):
        pg.Numeric(0)
    with pytest.raises(pg.SchemaLintError, match="0 <= scale <= 5"):
        pg.Numeric(5, 6)
    with pytest.raises(pg.SchemaLintError, match="0 <= scale <= 5"):
        pg.Numeric(5, -1)
    with pytest.raises(pg.SchemaLintError, match="deferrable=True"):
        pg.self_fk(initially_deferred=True, on_delete=pg.enums.OnDelete.NO_ACTION)

    with pytest.raises(pg.SchemaLintError, match="deferrable=True"):
        pg.ForeignKey(
            (DoorEvent.door_event_id,),
            (DoorEvent.scanned_at,),
            initially_deferred=True,
            on_delete=pg.enums.OnDelete.NO_ACTION,
        )

    with pytest.raises(pg.SchemaLintError, match=r"MaxLen\(10\) only applies"):

        class BadMaxLen(pg.Table, schema="public"):
            bad_max_len_id: pg.Col[int] = pg.pk()
            n: pg.Col[Annotated[int, pg.MaxLen(10)]]

    with pytest.raises(pg.SchemaLintError, match=r"Numeric\(10\) only applies"):

        class BadPrecision(pg.Table, schema="public"):
            bad_precision_id: pg.Col[int] = pg.pk()
            s: pg.Col[Annotated[str, pg.Numeric(10, 2)]]

    with pytest.raises(pg.SchemaLintError, match="single-column primary key"):
        pg.fk(DoorEvent, on_delete=pg.enums.OnDelete.NO_ACTION)

    with pytest.raises(pg.SchemaLintError, match="unknown column"):

        class BadSelfFkCol(pg.Table, schema="public"):
            bad_self_fk_col_id: pg.Col[int] = pg.pk()
            parent_id: pg.Col[int | None] = pg.self_fk(
                target_col="nope", default=None, on_delete=pg.enums.OnDelete.NO_ACTION
            )

    with pytest.raises(pg.SchemaLintError, match=r"init=\.\.\.\) must be False"):
        pg.public_id(init=True)  # ty: ignore[invalid-argument-type]
    with pytest.raises(pg.SchemaLintError, match=r"init=\.\.\.\) must be False"):
        pg.generated(init=True)  # ty: ignore[invalid-argument-type]
    with pytest.raises(pg.SchemaLintError, match=r"init=\.\.\.\) must be False"):
        pg.created_at(init=True)  # ty: ignore[invalid-argument-type]
    with pytest.raises(pg.SchemaLintError, match=r"init=\.\.\.\) must be False"):
        pg.updated_at(init=True)  # ty: ignore[invalid-argument-type]
    with pytest.raises(pg.SchemaLintError, match=r"init=\.\.\.\) must be False"):
        pg.discriminator(SpeciesType, init=True)  # ty: ignore[invalid-argument-type]

    with pytest.raises(pg.SchemaLintError, match="single-column primary key"):

        class BadSelfFkMultiPk(pg.Table, temp=True):
            a: pg.Col[int] = pg.pk()
            b: pg.Col[int] = pg.pk()
            parent_id: pg.Col[int | None] = pg.self_fk(
                default=None, on_delete=pg.enums.OnDelete.NO_ACTION
            )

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


def test_constraint_name_exclude_and_schema_isolation() -> None:
    class EventA(pg.Table, schema="sch_a"):
        event_a_id: pg.Col[int] = pg.pk()
        room_code: pg.Col[str]
        span: pg.Col[pg.Range[int]]

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (pg.Exclude((cls.room_code, "="), (cls.span, "&&")),)

    ex_name = pg.constraint_name(
        EventA, EventA.room_code, EventA.span, kind=pg.enums.ConstraintKind.EXCLUDE
    )
    assert ex_name == EventA.__pg_resolved_excludes__[0].name

    class SameNameA:
        class SharedRow(pg.Table, schema="sch_a"):
            shared_row_id: pg.Col[int] = pg.pk()
            code: pg.Col[str] = pg.col(unique=True)

    class SameNameB:
        class SharedRow(pg.Table, schema="sch_b"):
            shared_row_id: pg.Col[int] = pg.pk()
            code: pg.Col[str] = pg.col(unique=True)

    with pytest.raises(ValueError, match="does not belong"):
        pg.constraint_name(SameNameA.SharedRow, SameNameB.SharedRow.code)


def test_error_match_schema_checks_and_new_violation_matchers() -> None:
    from pgdorm.model import auto_ex_ident, auto_temporal_ident, auto_uq_ident

    class SlotHold(pg.Table, schema="booking_s"):
        slot_hold_id: pg.Col[int] = pg.pk()
        room_code: pg.Col[str] = pg.col(unique=True)
        span: pg.Col[pg.Range[int]]

    tu = pg.TemporalUnique(SlotHold.room_code, SlotHold.span)
    ex = pg.Exclude((SlotHold.room_code, "="), (SlotHold.span, "&&"))
    tu_name = auto_temporal_ident("slot_hold", ("room_code",), "span", is_pk=False)
    ex_name = auto_ex_ident("slot_hold", "gist", [("room_code", "="), ("span", "&&")])

    ev = pg.ExclusionViolationError("exclusion")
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

    nn = pg.NotNullViolationError("not null")
    nn.schema_name = "booking_s"
    nn.table_name = "slot_hold"
    nn.column_name = "room_code"
    nn.constraint_name = None
    assert nn.matches("room_code")
    assert nn.matches(SlotHold.room_code)
    assert not nn.matches(123)  # ty: ignore[invalid-argument-type]
    nn.schema_name = "other_s"
    assert not nn.matches(SlotHold.room_code)

    rv = pg.RestrictViolationError("restrict")
    rv.schema_name = "booking_s"
    rv.table_name = "slot_hold"
    rv.constraint_name = "fk__custom"
    assert rv.matches("fk__custom")
    assert not rv.matches(SlotHold.room_code)

    uv = pg.UniqueViolationError("unique")
    uv.schema_name = "other_s"
    uv.table_name = "slot_hold"
    uv.constraint_name = auto_uq_ident("slot_hold", ("room_code",))
    assert not uv.matches(SlotHold.room_code)


def test_expr_like_params_ne_all_range_ops_and_case_typeform() -> None:
    p = pg.param("pat", str)
    q = pg.select(Room).where(
        Room.number.like(p)
        & Room.number.not_like(p)
        & Room.number.ilike(p)
        & pg.func("lower", Room.number, returns=str).ne_all(["101", "102"])
        & pg.lit(pg.Range(1, 5), pg_type="int4range").overlaps(pg.Range(3, 6))
        & pg.lit(pg.Range(1, 5), pg_type="int4range").contains(3)
        & pg.lit(pg.Range(1, 5), pg_type="int4range").contains(pg.Range(2, 4))
    )
    sql = pg.compile(q).sql
    assert "LIKE $1" in sql
    assert "NOT LIKE $2" in sql
    assert "ILIKE $3" in sql
    assert "<> ALL($4)" in sql
    assert "&&" in sql
    assert "@>" in sql

    c_expr = pg.case((Room.floor > 1, pg.lit(1)), else_=pg.lit(0), pg_type=pg.Int4)
    assert c_expr._pg_type == "int4"
