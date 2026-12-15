"""Unit tests for closed-world FK lints, model soundness checks, and typed `pg.setting`."""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

import pytest

import pgdorm as pg
from pgdorm.model import Setting
from tests.test_support.dorm import (
    BookingChannelType,
    DoorEventDefault,
    Region,
    SpeciesType,
    TaskKindType,
)
from tests.test_support.pg_catalog import PgType

pytestmark = pytest.mark.unit


def test_closed_world_fk_forbids_managed_table_referencing_read_only() -> None:
    # read_only=True -> read_only=True remains permitted (e.g. pg_catalog stubs)
    assert any(fk.ref_table == "pg_namespace" for fk in PgType.__pg_resolved_fks__)

    # Permanent managed Table -> read_only=True via inline pg.fk(...) is rejected
    with pytest.raises(pg.SchemaLintError, match=r"read_only=True.*pg\.Index"):

        class BadInlineRoFk(pg.Table, schema="public"):
            bad_inline_ro_fk_id: pg.Col[int] = pg.pk()
            door_event_id: pg.Col[int] = pg.fk(
                DoorEventDefault.door_event_id, on_delete=pg.enums.OnDelete.RESTRICT
            )

    # Permanent managed Table -> read_only=True via table-level pg.ForeignKey(...) is rejected
    with pytest.raises(pg.SchemaLintError, match=r"read_only=True.*pg\.Index"):

        class BadTableRoFk(pg.Table, schema="public"):
            bad_table_ro_fk_id: pg.Col[int] = pg.pk()
            door_event_id: pg.Col[int]

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (
                    pg.ForeignKey(
                        (cls.door_event_id,),
                        (DoorEventDefault.door_event_id,),
                        on_delete=pg.enums.OnDelete.RESTRICT,
                    ),
                )


def test_fk_pg_type_mismatch_rejected() -> None:
    # Inline pg.fk int4 -> int8
    with pytest.raises(pg.SchemaLintError, match="does not match referenced column"):

        class BadFkIntWidth(pg.Table, schema="public"):
            bad_fk_int_width_id: pg.Col[int] = pg.pk()
            region_id: pg.Col[pg.Int4] = pg.fk(Region, on_delete=pg.enums.OnDelete.RESTRICT)

    # Inline pg.fk text -> varchar(32)
    with pytest.raises(pg.SchemaLintError, match="does not match referenced column"):

        class BadFkTextVsVarchar(pg.Table, schema="public"):
            bad_fk_text_vs_varchar_id: pg.Col[int] = pg.pk()
            code: pg.Col[str] = pg.fk(Region.code, on_delete=pg.enums.OnDelete.RESTRICT)

    # Explicit TypeTable FK int width mismatch (int8 vs int4)
    with pytest.raises(pg.SchemaLintError, match="does not match referenced column"):

        class BadTypeTableFkWidth(pg.Table, schema="public"):
            bad_type_table_fk_width_id: pg.Col[int] = pg.pk()
            species_type_id: pg.Col[Annotated[SpeciesType, pg.BigInt]] = pg.fk(
                SpeciesType, on_delete=pg.enums.OnDelete.RESTRICT
            )

    # Table-level pg.ForeignKey mismatch
    with pytest.raises(pg.SchemaLintError, match="does not match referenced column"):

        class BadTableFkCol(pg.Table, schema="public"):
            bad_table_fk_col_id: pg.Col[int] = pg.pk()
            region_id: pg.Col[pg.Int4]

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (
                    pg.ForeignKey(
                        (cls.region_id,),
                        (Region.region_id,),
                        on_delete=pg.enums.OnDelete.RESTRICT,
                    ),
                )

    # Self-FK mismatch (int4 referencing int8 PK)
    with pytest.raises(pg.SchemaLintError, match="does not match referenced column"):

        class BadSelfFkCol(pg.Table, schema="public"):
            bad_self_fk_col_id: pg.Col[int] = pg.pk()
            parent_bad_self_fk_col_id: pg.Col[pg.Int4 | None] = pg.self_fk(
                on_delete=pg.enums.OnDelete.SET_NULL, default=None
            )


def test_temporal_unique_requires_range_trailing_column() -> None:
    with pytest.raises(pg.SchemaLintError, match="PostgreSQL range type"):

        class BadTemporalCol(pg.Table, schema="public"):
            bad_temporal_col_id: pg.Col[int] = pg.pk()
            room_id: pg.Col[int]
            stay_on: pg.Col[date]

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.TemporalUnique(cls.room_id, cls.stay_on),)


def test_sti_variant_rejects_unsupported_constraints_and_column_attributes() -> None:
    # STI variant TemporalUnique
    with pytest.raises(pg.SchemaLintError, match="cannot declare TemporalUnique"):

        class StiTempRoot(pg.Table, schema="public"):
            sti_temp_root_id: pg.Col[int] = pg.pk()
            task_kind_type_id: pg.Col[TaskKindType] = pg.discriminator(TaskKindType)

        class StiTempVar(StiTempRoot, variant=TaskKindType.CLEANING):
            room_id: pg.Col[int]
            during: pg.Col[pg.Range[date]]

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.TemporalUnique(cls.room_id, cls.during),)

    # STI variant PartitionBy
    with pytest.raises(pg.SchemaLintError, match="cannot declare PartitionBy"):

        class StiPartRoot(pg.Table, schema="public"):
            sti_part_root_id: pg.Col[int] = pg.pk()
            task_kind_type_id: pg.Col[TaskKindType] = pg.discriminator(TaskKindType)

        class StiPartVar(StiPartRoot, variant=TaskKindType.CLEANING):
            bucket: pg.Col[int]

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.PartitionBy.hash(cls.bucket),)

    # STI variant pg.generated()
    with pytest.raises(pg.SchemaLintError, match=r"cannot use pg\.generated"):

        class StiGenRoot(pg.Table, schema="public"):
            sti_gen_root_id: pg.Col[int] = pg.pk()
            task_kind_type_id: pg.Col[TaskKindType] = pg.discriminator(TaskKindType)

        class StiGenVar(StiGenRoot, variant=TaskKindType.CLEANING):
            raw_val: pg.Col[str]
            derived: pg.Col[str] = pg.generated()

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (pg.Generated(cls.derived, cls.raw_val),)

    # STI variant pg.created_at() / stamp
    with pytest.raises(pg.SchemaLintError, match=r"cannot use pg\.created_at"):

        class StiStampRoot(pg.Table, schema="public"):
            sti_stamp_root_id: pg.Col[int] = pg.pk()
            task_kind_type_id: pg.Col[TaskKindType] = pg.discriminator(TaskKindType)

        class StiStampVar(StiStampRoot, variant=TaskKindType.CLEANING):
            stamped_at: pg.Col[datetime] = pg.created_at()

    # STI variant server-side default_sql
    with pytest.raises(pg.SchemaLintError, match="cannot declare server-side SQL default"):

        class StiDefSqlRoot(pg.Table, schema="public"):
            sti_def_sql_root_id: pg.Col[int] = pg.pk()
            task_kind_type_id: pg.Col[TaskKindType] = pg.discriminator(TaskKindType)

        class StiDefSqlVar(StiDefSqlRoot, variant=TaskKindType.CLEANING):
            logged_at: pg.Col[datetime] = pg.col(default=pg.now())

    # STI variant conflicting secret=
    with pytest.raises(pg.SchemaLintError, match="conflicting secret="):

        class StiSecRoot(pg.Table, schema="public"):
            sti_sec_root_id: pg.Col[int] = pg.pk()
            booking_channel_type_id: pg.Col[BookingChannelType] = pg.discriminator(
                BookingChannelType
            )

        class StiSecA(StiSecRoot, variant=BookingChannelType.DIRECT):
            token: pg.Col[str] = pg.col(secret=True)

        class StiSecB(StiSecRoot, variant=BookingChannelType.HERD_OTA):
            token: pg.Col[str]

    # STI variant conflicting index=
    with pytest.raises(pg.SchemaLintError, match="conflicting index="):

        class StiIdxRoot(pg.Table, schema="public"):
            sti_idx_root_id: pg.Col[int] = pg.pk()
            booking_channel_type_id: pg.Col[BookingChannelType] = pg.discriminator(
                BookingChannelType
            )

        class StiIdxA(StiIdxRoot, variant=BookingChannelType.DIRECT):
            tag_code: pg.Col[str] = pg.col(index=True)

        class StiIdxB(StiIdxRoot, variant=BookingChannelType.HERD_OTA):
            tag_code: pg.Col[str]


def test_setting_descriptor_validation_encode_and_current() -> None:
    s_str = pg.setting("app.tenant", str)
    s_int = pg.setting("app.dormitory_id", int)
    s_bool = pg.setting("app.debug_mode", bool)
    s_uuid = pg.setting("app.request_id", UUID)
    s_dec = pg.setting("app.tax_rate", Decimal)
    s_enum = pg.setting("app.species", SpeciesType)
    s_builtin = pg.setting("statement_timeout", str)

    assert isinstance(s_str, Setting)
    assert s_str.pg_type == "text"
    assert s_int.pg_type == "int8"
    assert s_bool.pg_type == "bool"
    assert s_uuid.pg_type == "uuid"
    assert s_dec.pg_type == "numeric"
    assert s_enum.pg_type == "int4"
    assert s_builtin.name == "statement_timeout"

    # Encode valid values
    uid = UUID("01960000-0000-7000-8000-000000000001")
    assert s_str.encode("lisbon") == "lisbon"
    assert s_int.encode(42) == "42"
    assert s_bool.encode(True) == "true"
    assert s_bool.encode(False) == "false"
    assert s_uuid.encode(uid) == str(uid)
    assert s_dec.encode(Decimal("12.50")) == "12.50"
    assert s_enum.encode(SpeciesType.SAVANNA) == "1"

    # Encode invalid values (including bool rejected for int!)
    with pytest.raises(TypeError, match="expects bool"):
        s_bool.encode(1)  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="expects int"):
        s_int.encode(True)
    with pytest.raises(TypeError, match="expects int"):
        s_int.encode("42")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="expects str"):
        s_str.encode(123)  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="expects UUID"):
        s_uuid.encode("not-a-uuid")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="expects Decimal"):
        s_dec.encode(1.5)  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValueError, match="finite Decimal"):
        s_dec.encode(Decimal("NaN"))
    with pytest.raises(TypeError, match="expects SpeciesType"):
        s_enum.encode(1)  # ty: ignore[invalid-argument-type]

    # Invalid GUC names
    for bad_name in ("", "   ", "1app.x", "app..x", ".app", "app.", "app.x; DROP TABLE"):
        with pytest.raises(pg.SchemaLintError, match="Invalid PostgreSQL GUC setting name"):
            pg.setting(bad_name, str)

    # Unsupported value_type
    with pytest.raises(TypeError, match="requires a supported Python type"):
        Setting(name="app.bad", value_type="str")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="Unsupported pg.setting"):
        Setting(name="app.bad", value_type=float)

    # `.current()` SQL & DDL compilation
    c_str = pg.compile(pg.select_expr(s_str.current()))
    assert c_str.sql == "SELECT current_setting($1, $2)"
    c_str_empty = pg.compile(pg.select_expr(s_str.current(empty_as_null=True)))
    assert c_str_empty.sql == "SELECT nullif(current_setting($1, $2), $3)"

    c_int = pg.compile(pg.select_expr(s_int.current()))
    assert c_int.sql == "SELECT cast(current_setting($1, $2) AS BIGINT)"
    assert "nullif" not in c_int.sql

    c_int_req = s_int.current(missing_ok=False)
    assert c_int_req._rust.to_ddl_sql() == "cast(current_setting('app.dormitory_id', FALSE) AS BIGINT)"

    c_int_empty = s_int.current(empty_as_null=True)
    assert (
        c_int_empty._rust.to_ddl_sql()
        == "cast(nullif(current_setting('app.dormitory_id', TRUE), '') AS BIGINT)"
    )

    c_enum = pg.compile(pg.select_expr(s_enum.current()))
    assert c_enum.sql == "SELECT cast(current_setting($1, $2) AS INTEGER)"
