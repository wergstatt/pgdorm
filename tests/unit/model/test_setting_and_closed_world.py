"""Unit tests for closed-world FK lints, model soundness checks, and typed `pg.setting`."""

import importlib
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

import pytest

import pgdorm as pgd
from pgdorm.model import Setting, validate_schema_set
from tests.test_support.dorm import (
    BookingChannelType,
    DoorEventDefault,
    Region,
    SpeciesType,
    TaskKindType,
)
from tests.test_support.external_fk_fixtures import (
    AuthUser,
    ExternalEvent,
    ExternalOrder,
    ExternalOrderMirror,
    ExternalOrderTemp,
    LegacyCustomer,
)
from tests.test_support.pg_catalog import PgType

pytestmark = pytest.mark.unit


def test_closed_world_fk_forbids_managed_table_referencing_read_only() -> None:
    # read_only=True -> read_only=True remains permitted (e.g. pg_catalog stubs)
    assert any(fk.ref_table == "pg_namespace" for fk in PgType.__pg_resolved_fks__)

    # Permanent managed Table -> read_only=True via inline pg.fk(...) is rejected
    with pytest.raises(pgd.SchemaLintError, match=r"read_only=True.*pg\.logical_fk"):

        class BadInlineRoFk(pgd.Table, schema="public"):
            bad_inline_ro_fk_id: pgd.Col[int] = pgd.pk()
            door_event_id: pgd.Col[int] = pgd.fk(
                DoorEventDefault.door_event_id, on_delete=pgd.enums.OnDelete.RESTRICT
            )

    # Permanent managed Table -> read_only=True via table-level pg.ForeignKey(...) is rejected
    with pytest.raises(pgd.SchemaLintError, match=r"read_only=True.*pg\.logical_fk"):

        class BadTableRoFk(pgd.Table, schema="public"):
            bad_table_ro_fk_id: pgd.Col[int] = pgd.pk()
            door_event_id: pgd.Col[int]

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (
                    pgd.ForeignKey(
                        (cls.door_event_id,),
                        (DoorEventDefault.door_event_id,),
                        on_delete=pgd.enums.OnDelete.RESTRICT,
                    ),
                )


def test_logical_fk_validation_naming_indexes_and_zero_ddl_fk() -> None:
    # Reject managed (non-read_only) target immediately
    with pytest.raises(pgd.SchemaLintError, match=r"only for `read_only=True` external tables"):
        pgd.logical_fk(Region)
    with pytest.raises(pgd.SchemaLintError, match=r"only for `read_only=True` external tables"):
        pgd.logical_fk(Region.region_id)

    # Reject wrong column names (must match <ref_table>_<ref_col> or <role>_<expected>)
    with pytest.raises(pgd.SchemaLintError, match=r"must be named 'auth_user_id'"):

        class BadLogicalFkShortName(pgd.Table, schema="public"):
            bad_logical_fk_short_name_id: pgd.Col[int] = pgd.pk()
            user_id: pgd.Col[int] = pgd.logical_fk(AuthUser)

    with pytest.raises(pgd.SchemaLintError, match=r"must be named 'auth_user_code'"):

        class BadLogicalFkCodeName(pgd.Table, schema="public"):
            bad_logical_fk_code_name_id: pgd.Col[int] = pgd.pk()
            code: pgd.Col[str] = pgd.logical_fk(AuthUser.code)

    with pytest.raises(pgd.SchemaLintError, match=r"must be named 'legacy_customer_id'"):

        class BadLogicalFkPrefixedName(pgd.Table, schema="public"):
            bad_logical_fk_prefixed_name_id: pgd.Col[int] = pgd.pk()
            customer_id: pgd.Col[int] = pgd.logical_fk(LegacyCustomer)

    # Reject pg_type mismatch against external column
    with pytest.raises(pgd.SchemaLintError, match="does not match referenced column"):

        class BadLogicalFkWidth(pgd.Table, schema="public"):
            bad_logical_fk_width_id: pgd.Col[int] = pgd.pk()
            auth_user_id: pgd.Col[pgd.Int4] = pgd.logical_fk(AuthUser)

    # Physical FKs stay strictly closed-world; logical FKs live on __pg_logical_fks__
    assert {fk.ref_table for fk in ExternalOrder.__pg_resolved_fks__} == {
        "region",
        "external_order",
    }
    assert {fk.columns[0]: fk for fk in ExternalOrder.__pg_logical_fks__}.keys() == {
        "auth_user_id",
        "owner_auth_user_id",
        "approver_auth_user_code",
        "legacy_customer_id",
        "unique_auth_user_id",
        "uq_auth_user_id",
        "partial_auth_user_id",
        "explicit_partial_auth_user_id",
    }

    ir = ExternalOrder._to_ir_spec()
    assert all(fk.ref_table != "auth_user" for fk in ir.foreign_keys)
    assert all(fk.ref_table != "legacy_customer" for fk in ir.foreign_keys)
    assert len(ir.indexes) == len({ix.name for ix in ir.indexes})
    assert sum(1 for ix in ir.indexes if ix.columns == ("explicit_partial_auth_user_id",)) == 1

    # Zero physical FOREIGN KEY DDL for logical FKs, auto-indexes emitted with dedup
    ddl_mod = importlib.import_module("pgdorm._pgdorm")
    ddls = [d.sql for d in ddl_mod.RustCompiledDdl.create_table_from_ir(ir)]
    create_table_sql = ddls[0]
    assert "REFERENCES auth.auth_user" not in create_table_sql
    assert "REFERENCES legacy.legacy_customer" not in create_table_sql

    idx_by_cols = {(ix.columns, ix.where_sql): ix.name for ix in ir.indexes}
    assert (("auth_user_id",), None) in idx_by_cols
    assert (("owner_auth_user_id",), "owner_auth_user_id IS NOT NULL") in idx_by_cols
    assert (("partial_auth_user_id",), None) in idx_by_cols
    # Deduplicated by auto_index=False, composite Index, inline unique, and table Unique
    assert (("approver_auth_user_code",), None) not in idx_by_cols
    assert (("approver_auth_user_code",), "approver_auth_user_code IS NOT NULL") not in idx_by_cols
    assert (("legacy_customer_id",), None) not in idx_by_cols
    assert (("unique_auth_user_id",), None) not in idx_by_cols
    assert (("uq_auth_user_id",), None) not in idx_by_cols

    # index_name() exposes logical FK auto-indexes
    assert (
        pgd.index_name(ExternalOrder, ExternalOrder.auth_user_id)
        == idx_by_cols[(("auth_user_id",), None)]
    )

    # Shared logical_fk *_id columns across permanent tables pass validate_schema_set
    validate_schema_set((Region, ExternalOrder, ExternalOrderMirror))

    # Temp tables are exempt from logical FK naming enforcement
    assert ExternalOrderTemp.__pg_logical_fks__[0].columns == ("user_id",)

    # STI variants propagate deduplicated logical_fk metadata onto the STI root for joins
    assert len(ExternalEvent.__pg_logical_fks__) == 1
    assert ExternalEvent.__pg_logical_fks__[0].columns == ("auth_user_id",)
    sti_join_sql = pgd.compile(pgd.select(ExternalEvent).join(AuthUser)).sql
    assert "JOIN auth.auth_user" in sti_join_sql
    assert "external_event.auth_user_id = auth_user.id" in sti_join_sql


def test_fk_pg_type_mismatch_rejected() -> None:
    # Inline pg.fk int4 -> int8
    with pytest.raises(pgd.SchemaLintError, match="does not match referenced column"):

        class BadFkIntWidth(pgd.Table, schema="public"):
            bad_fk_int_width_id: pgd.Col[int] = pgd.pk()
            region_id: pgd.Col[pgd.Int4] = pgd.fk(Region, on_delete=pgd.enums.OnDelete.RESTRICT)

    # Inline pg.fk text -> varchar(32)
    with pytest.raises(pgd.SchemaLintError, match="does not match referenced column"):

        class BadFkTextVsVarchar(pgd.Table, schema="public"):
            bad_fk_text_vs_varchar_id: pgd.Col[int] = pgd.pk()
            code: pgd.Col[str] = pgd.fk(Region.code, on_delete=pgd.enums.OnDelete.RESTRICT)

    # Explicit TypeTable FK int width mismatch (int8 vs int4)
    with pytest.raises(pgd.SchemaLintError, match="does not match referenced column"):

        class BadTypeTableFkWidth(pgd.Table, schema="public"):
            bad_type_table_fk_width_id: pgd.Col[int] = pgd.pk()
            species_type_id: pgd.Col[Annotated[SpeciesType, pgd.BigInt]] = pgd.fk(
                SpeciesType, on_delete=pgd.enums.OnDelete.RESTRICT
            )

    # Table-level pg.ForeignKey mismatch
    with pytest.raises(pgd.SchemaLintError, match="does not match referenced column"):

        class BadTableFkCol(pgd.Table, schema="public"):
            bad_table_fk_col_id: pgd.Col[int] = pgd.pk()
            region_id: pgd.Col[pgd.Int4]

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (
                    pgd.ForeignKey(
                        (cls.region_id,),
                        (Region.region_id,),
                        on_delete=pgd.enums.OnDelete.RESTRICT,
                    ),
                )

    # Self-FK mismatch (int4 referencing int8 PK)
    with pytest.raises(pgd.SchemaLintError, match="does not match referenced column"):

        class BadSelfFkCol(pgd.Table, schema="public"):
            bad_self_fk_col_id: pgd.Col[int] = pgd.pk()
            parent_bad_self_fk_col_id: pgd.Col[pgd.Int4 | None] = pgd.self_fk(
                on_delete=pgd.enums.OnDelete.SET_NULL, default=None
            )


def test_temporal_unique_requires_range_trailing_column() -> None:
    with pytest.raises(pgd.SchemaLintError, match="PostgreSQL range type"):

        class BadTemporalCol(pgd.Table, schema="public"):
            bad_temporal_col_id: pgd.Col[int] = pgd.pk()
            room_id: pgd.Col[int]
            stay_on: pgd.Col[date]

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (pgd.TemporalUnique(cls.room_id, cls.stay_on),)


def _sti_root_ns(pk_col: str, disc_cls: type[pgd.TypeTable], disc_ann: object) -> dict[str, object]:
    disc_col = f"{disc_cls.__pg_table__}_id"
    return {
        "__annotations__": {pk_col: pgd.Col[int], disc_col: disc_ann},
        pk_col: pgd.pk(),
        disc_col: pgd.discriminator(disc_cls),
    }


def test_sti_variant_rejects_unsupported_constraints_and_column_attributes() -> None:
    # STI variant TemporalUnique
    with pytest.raises(pgd.SchemaLintError, match="cannot declare TemporalUnique"):
        type(
            "StiTempVar",
            (
                type(
                    "StiTempRoot",
                    (pgd.Table,),
                    _sti_root_ns("sti_temp_root_id", TaskKindType, pgd.Col[TaskKindType]),
                    schema="public",
                ),
            ),
            {
                "__annotations__": {"room_id": pgd.Col[int], "during": pgd.Col[pgd.Range[date]]},
                "__constraints__": classmethod(
                    lambda cls: (pgd.TemporalUnique(cls.room_id, cls.during),)
                ),
            },
            variant=TaskKindType.CLEANING,
        )

    # STI variant PartitionBy
    with pytest.raises(pgd.SchemaLintError, match="cannot declare PartitionBy"):
        type(
            "StiPartVar",
            (
                type(
                    "StiPartRoot",
                    (pgd.Table,),
                    _sti_root_ns("sti_part_root_id", TaskKindType, pgd.Col[TaskKindType]),
                    schema="public",
                ),
            ),
            {
                "__annotations__": {"bucket": pgd.Col[int]},
                "__constraints__": classmethod(lambda cls: (pgd.PartitionBy.hash(cls.bucket),)),
            },
            variant=TaskKindType.CLEANING,
        )

    # STI variant pg.generated()
    with pytest.raises(pgd.SchemaLintError, match=r"cannot use pg\.generated"):
        type(
            "StiGenVar",
            (
                type(
                    "StiGenRoot",
                    (pgd.Table,),
                    _sti_root_ns("sti_gen_root_id", TaskKindType, pgd.Col[TaskKindType]),
                    schema="public",
                ),
            ),
            {
                "__annotations__": {"raw_val": pgd.Col[str], "derived": pgd.Col[str]},
                "derived": pgd.generated(),
                "__generated__": classmethod(
                    lambda cls: (pgd.Generated(cls.derived, cls.raw_val),)
                ),
            },
            variant=TaskKindType.CLEANING,
        )

    # STI variant pg.created_at() / stamp
    with pytest.raises(pgd.SchemaLintError, match=r"cannot use pg\.created_at"):
        type(
            "StiStampVar",
            (
                type(
                    "StiStampRoot",
                    (pgd.Table,),
                    _sti_root_ns("sti_stamp_root_id", TaskKindType, pgd.Col[TaskKindType]),
                    schema="public",
                ),
            ),
            {
                "__annotations__": {"stamped_at": pgd.Col[datetime]},
                "stamped_at": pgd.created_at(),
            },
            variant=TaskKindType.CLEANING,
        )

    # STI variant server-side default_sql
    with pytest.raises(pgd.SchemaLintError, match="cannot declare server-side SQL default"):
        type(
            "StiDefSqlVar",
            (
                type(
                    "StiDefSqlRoot",
                    (pgd.Table,),
                    _sti_root_ns("sti_def_sql_root_id", TaskKindType, pgd.Col[TaskKindType]),
                    schema="public",
                ),
            ),
            {
                "__annotations__": {"logged_at": pgd.Col[datetime]},
                "logged_at": pgd.col(default=pgd.now()),
            },
            variant=TaskKindType.CLEANING,
        )

    # STI variant conflicting secret=
    with pytest.raises(pgd.SchemaLintError, match="conflicting secret="):
        (
            type(
                "StiSecA",
                (
                    sec_root := type(
                        "StiSecRoot",
                        (pgd.Table,),
                        _sti_root_ns(
                            "sti_sec_root_id", BookingChannelType, pgd.Col[BookingChannelType]
                        ),
                        schema="public",
                    ),
                ),
                {"__annotations__": {"token": pgd.Col[str]}, "token": pgd.col(secret=True)},
                variant=BookingChannelType.DIRECT,
            ),
            type(
                "StiSecB",
                (sec_root,),
                {"__annotations__": {"token": pgd.Col[str]}},
                variant=BookingChannelType.HERD_OTA,
            ),
        )

    # STI variant conflicting index=
    with pytest.raises(pgd.SchemaLintError, match="conflicting index="):
        (
            type(
                "StiIdxA",
                (
                    idx_root := type(
                        "StiIdxRoot",
                        (pgd.Table,),
                        _sti_root_ns(
                            "sti_idx_root_id", BookingChannelType, pgd.Col[BookingChannelType]
                        ),
                        schema="public",
                    ),
                ),
                {"__annotations__": {"tag_code": pgd.Col[str]}, "tag_code": pgd.col(index=True)},
                variant=BookingChannelType.DIRECT,
            ),
            type(
                "StiIdxB",
                (idx_root,),
                {"__annotations__": {"tag_code": pgd.Col[str]}},
                variant=BookingChannelType.HERD_OTA,
            ),
        )


def test_setting_descriptor_validation_encode_and_current() -> None:
    s_str = pgd.setting("app.tenant", str)
    s_int = pgd.setting("app.dormitory_id", int)
    s_bool = pgd.setting("app.debug_mode", bool)
    s_uuid = pgd.setting("app.request_id", UUID)
    s_dec = pgd.setting("app.tax_rate", Decimal)
    s_enum = pgd.setting("app.species", SpeciesType)
    s_builtin = pgd.setting("statement_timeout", str)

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
        with pytest.raises(pgd.SchemaLintError, match="Invalid PostgreSQL GUC setting name"):
            pgd.setting(bad_name, str)

    # Unsupported value_type
    with pytest.raises(TypeError, match="requires a supported Python type"):
        Setting(name="app.bad", value_type="str")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match=r"Unsupported pg\.setting"):
        Setting(name="app.bad", value_type=float)

    # `.current()` SQL & DDL compilation (defaults to empty_as_null=True for pooler RESET safety)
    c_str = pgd.compile(pgd.select_expr(s_str.current()))
    assert c_str.sql == "SELECT nullif(current_setting($1, $2), $3)"
    c_str_raw = pgd.compile(pgd.select_expr(s_str.current(empty_as_null=False)))
    assert c_str_raw.sql == "SELECT current_setting($1, $2)"

    c_int = pgd.compile(pgd.select_expr(s_int.current()))
    assert c_int.sql == "SELECT cast(nullif(current_setting($1, $2), $3) AS BIGINT)"
    c_int_raw = pgd.compile(pgd.select_expr(s_int.current(empty_as_null=False)))
    assert c_int_raw.sql == "SELECT cast(current_setting($1, $2) AS BIGINT)"
    assert "nullif" not in c_int_raw.sql

    c_int_req = s_int.current(missing_ok=False, empty_as_null=False)
    assert (
        c_int_req._rust.to_ddl_sql() == "cast(current_setting('app.dormitory_id', FALSE) AS BIGINT)"
    )

    c_int_empty = s_int.current(empty_as_null=True)
    assert (
        c_int_empty._rust.to_ddl_sql()
        == "cast(nullif(current_setting('app.dormitory_id', TRUE), '') AS BIGINT)"
    )

    c_enum = pgd.compile(pgd.select_expr(s_enum.current()))
    assert c_enum.sql == "SELECT cast(nullif(current_setting($1, $2), $3) AS INTEGER)"

    # Passing Setting directly into SQL expressions raises a crisp TypeError hinting .current().
    hint = r"Use setting\.current\(\) inside SQL expressions"
    raw_setting: Any = s_int
    for expr_fn in (
        lambda: Region.region_id == raw_setting,
        lambda: Region.region_id != raw_setting,
        lambda: Region.region_id < raw_setting,
        lambda: (Region.region_id + 1) == raw_setting,
        lambda: pgd.select_expr(raw_setting),
        lambda: pgd.func("coalesce", raw_setting, 0),
        lambda: pgd.lit(raw_setting),
        lambda: Region.region_id._eq_raw(raw_setting),
        lambda: Region.name.ts_match(raw_setting),
    ):
        with pytest.raises(TypeError, match=hint):
            expr_fn()
