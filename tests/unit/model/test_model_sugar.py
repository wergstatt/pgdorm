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
