"""Edge-case unit tests for `pgdorm.query._clauses` and DML/returning `pgdorm.query._ast`."""

import importlib
from dataclasses import dataclass
from typing import NamedTuple

import pydantic
import pytest

import pgdorm as pgd
from pgdorm.enums import SearchOrder
from pgdorm.model import ColBase, ColNode, Expr, NamedExpr, UntypedParamRef, resolve_pg_type
from tests.test_support.dorm import (
    Dormitory,
    Guest,
    Room,
    SpeciesType,
    StageGuestFeed,
)


def test_ddl_validate_edge_cases() -> None:
    ddl = importlib.import_module("pgdorm.query._clauses._ddl_validate")
    with pytest.raises(ValueError, match="Invalid PostgreSQL identifier"):
        ddl.quote_ident("")
    with pytest.raises(ValueError, match="Invalid PostgreSQL identifier"):
        ddl.quote_ident("bad\x00id")
    with pytest.raises(ValueError, match="NUL byte"):
        ddl.quote_sql_str("bad\x00str")
    assert ddl.validate_opclass("varchar_pattern_ops") == "varchar_pattern_ops"
    with pytest.raises(ValueError, match="Invalid index opclass"):
        ddl.validate_opclass("bad op!")
    assert ddl.validate_index_order("desc") == "DESC"
    with pytest.raises(ValueError, match="Invalid index column order"):
        ddl.validate_index_order("SIDEWAYS")
    assert ddl.validate_partition_strategy("range") == "RANGE"
    with pytest.raises(ValueError, match="Invalid partition strategy"):
        ddl.validate_partition_strategy("RANDOM")
    assert ddl.normalize_on_delete("cascade") == "CASCADE"
    assert ddl.normalize_on_delete("  cascade  ") == "CASCADE"
    with pytest.raises(ValueError, match="Invalid ON DELETE action"):
        ddl.normalize_on_delete("explode")


def test_funcs_edge_cases() -> None:
    funcs = importlib.import_module("pgdorm.query._clauses._funcs")

    # _to_node branches: ExprBase, ParamRef, UntypedParamRef
    e_expr = pgd.fn.string_agg(Guest.first_name, Guest.last_name)
    e_typed = pgd.fn.string_agg(Guest.first_name, pgd.param("delim", str))
    e_untyped = pgd.fn.string_agg(Guest.first_name, UntypedParamRef(name="delim"))
    assert e_expr._pg_type == "text"
    assert e_typed._pg_type == "text"
    assert e_untyped._pg_type == "text"

    # _normalize_order_specs invalid item
    with pytest.raises(pgd.errors.QueryBuildError, match="order_by expects"):
        pgd.fn.array_agg(Guest.first_name, order_by=[123])  # ty: ignore[invalid-argument-type]

    # _expr_pg_type non-Col ExprBase
    raw_f4 = Expr(ColNode(table="t", name="x", pg_type="float4"), pg_type="float4")
    raw_f8 = Expr(ColNode(table="t", name="x", pg_type="float8"), pg_type="float8")
    raw_iv = Expr(ColNode(table="t", name="x", pg_type="interval"), pg_type="interval")
    raw_money = Expr(ColNode(table="t", name="x", pg_type="money"), pg_type="money")
    raw_none = Expr(ColNode(table="t", name="x", pg_type=None), pg_type=None)

    assert pgd.fn.min(raw_f4)._pg_type == "float4"
    assert pgd.fn.sum(raw_f4)._pg_type == "float4"
    assert pgd.fn.sum(raw_f8)._pg_type == "float8"
    assert pgd.fn.sum(raw_iv)._pg_type == "interval"
    assert pgd.fn.sum(raw_money)._pg_type == "money"
    assert pgd.fn.sum(raw_none)._pg_type == "numeric"

    assert pgd.fn.avg(raw_f4)._pg_type == "float8"
    assert pgd.fn.avg(raw_f8)._pg_type == "float8"
    assert pgd.fn.avg(raw_iv)._pg_type == "interval"

    # count(distinct=True) without expr
    with pytest.raises(pgd.errors.QueryBuildError, match="distinct=True"):
        pgd.fn.count(distinct=True)

    # percentile_cont / percentile_disc without order_by/within_group
    with pytest.raises(pgd.errors.QueryBuildError, match="percentile_cont"):
        pgd.fn.percentile_cont(0.5)
    with pytest.raises(pgd.errors.QueryBuildError, match="percentile_disc"):
        pgd.fn.percentile_disc(0.5)

    # ts_headline with Expr config
    hl = pgd.fn.ts_headline(Guest.first_name, pgd.lit("q"), config=pgd.lit("english"))
    assert hl._pg_type == "text"

    # currval guards
    with pytest.raises(TypeError, match="expects a Col"):
        pgd.fn.currval("not_a_col")  # ty: ignore[invalid-argument-type]

    unbound_col = ColBase(
        name="x",
        resolved=resolve_pg_type(int),
        owner=None,  # ty: ignore[invalid-argument-type]
        spec=pgd.col(),
    )
    with pytest.raises(pgd.errors.QueryBuildError, match="Table-bound"):
        pgd.fn.currval(unbound_col)

    class _DummyOwner:
        pass

    orphan_col = ColBase(name="x", resolved=resolve_pg_type(int), owner=_DummyOwner, spec=pgd.col())
    with pytest.raises(pgd.errors.QueryBuildError, match="concrete Table"):
        funcs.currval(orphan_col)


def test_grouping_options_returning_refs_edge_cases() -> None:
    opts = importlib.import_module("pgdorm.query._clauses._options")

    with pytest.raises(pgd.errors.QueryBuildError, match="rollup"):
        pgd.fn.rollup()
    with pytest.raises(pgd.errors.QueryBuildError, match="rollup"):
        pgd.fn.rollup("bad")  # ty: ignore[invalid-argument-type]
    with pytest.raises(pgd.errors.QueryBuildError, match="cube"):
        pgd.fn.cube()
    with pytest.raises(pgd.errors.QueryBuildError, match="grouping_sets"):
        pgd.fn.grouping_sets()
    with pytest.raises(pgd.errors.QueryBuildError, match="grouping_sets"):
        pgd.fn.grouping_sets(123)  # ty: ignore[invalid-argument-type]
    assert len(pgd.fn.grouping_sets(Guest.first_name).sets) == 1
    with pytest.raises(pgd.errors.QueryBuildError, match="grouping"):
        pgd.fn.grouping()

    # _options edge cases
    with pytest.raises(TypeError, match="SearchOrder"):
        pgd.SearchClause(order="DEPTH", by=Guest.guest_id, set_col="seq")  # ty: ignore[invalid-argument-type]
    with pytest.raises(pgd.errors.QueryBuildError, match="at least one column"):
        pgd.SearchClause(order=SearchOrder.DEPTH, by=None, set_col="seq")  # ty: ignore[invalid-argument-type]
    sc = pgd.SearchClause(order=SearchOrder.DEPTH, by="guest_id", set_col="seq")
    assert sc.by == ("guest_id",)
    with pytest.raises(pgd.errors.QueryBuildError, match="at least one column"):
        pgd.CycleClause(columns=[])
    with pytest.raises(pgd.errors.QueryBuildError, match="using_col"):
        pgd.CycleClause(columns=Guest.guest_id, using_col="   ")
    with pytest.raises(ValueError, match="non-negative integer"):
        opts.validate_non_negative_bigint(-1, label="limit()")
    with pytest.raises(ValueError, match="BIGINT max"):
        opts.validate_non_negative_bigint(1 << 63, label="limit()")

    # _returning_refs edge cases
    ma = pgd.fn.merge_action().alias("act")
    assert ma.name == "act"
    assert ma.to_node().name == "merge_action"
    with pytest.raises(TypeError, match="old"):
        pgd.old("bad")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="new"):
        pgd.new("bad")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="excluded"):
        pgd.excluded("bad")  # ty: ignore[invalid-argument-type]


def test_into_targets_and_pydantic_edge_cases() -> None:
    targets = importlib.import_module("pgdorm.query._clauses._into_targets")
    pyd_mod = importlib.import_module("pgdorm.query._clauses._pydantic")

    assert targets.unwrap_optional_inner(int | str) is None

    @dataclass(frozen=True)
    class _FwdRefDto:
        x: "DoesNotExistType"  # noqa: F821, UP037  # ty: ignore[unresolved-reference]

    assert targets.extract_row_model_fields(_FwdRefDto) == (("x", "DoesNotExistType"),)

    with pytest.raises(TypeError, match="into"):
        targets.extract_row_model_fields(int)
    with pytest.raises(TypeError, match="into"):
        targets.validate_into_model_cls(123)

    # _pydantic non-type & BaseModel dict/list validators
    assert pyd_mod.compile_pydantic_dict_validator(123) is None
    assert pyd_mod.compile_pydantic_list_validator(123) is None

    class _ItemModel(pydantic.BaseModel):
        a: int

    lv = pyd_mod.compile_pydantic_list_validator(_ItemModel)
    assert lv is not None
    assert lv.validate_python([{"a": 7}]) == [_ItemModel(a=7)]


@pytest.mark.negative_guardrail
def test_dml_append_only_and_guards() -> None:
    from tests.test_support.rbac_fixtures import AppendOnlyAuditEntry

    assert AppendOnlyAuditEntry.__pg_meta__.append_only is True
    with pytest.raises(pgd.errors.UnsafeDmlError, match="append-only"):
        pgd.update(AppendOnlyAuditEntry)
    with pytest.raises(pgd.errors.UnsafeDmlError, match="append-only"):
        pgd.delete(AppendOnlyAuditEntry)
    with pytest.raises(pgd.errors.UnsafeDmlError, match="append-only"):
        pgd.truncate(AppendOnlyAuditEntry)
    with pytest.raises(pgd.errors.UnsafeDmlError, match="append-only"):
        pgd.insert(AppendOnlyAuditEntry).values(
            AppendOnlyAuditEntry(event_code="ev1", payload="ok")
        ).on_conflict_do_update(
            AppendOnlyAuditEntry.event_code,
            assignments=AppendOnlyAuditEntry.payload.to("mutated"),
        )

    # MERGE into append_only=True is allowed only without mutating arms.
    src_alias = AppendOnlyAuditEntry.alias("src")
    ok_merge = (
        pgd.merge(AppendOnlyAuditEntry)
        .using(src_alias)
        .on((AppendOnlyAuditEntry.event_code, src_alias.event_code))
        .when_matched_do_nothing()
        .when_not_matched_insert(
            AppendOnlyAuditEntry.event_code.to(src_alias.event_code),
            AppendOnlyAuditEntry.payload.to(src_alias.payload),
        )
        .when_not_matched_by_source_do_nothing()
    )
    assert "MERGE INTO" in pgd.compile(ok_merge).sql

    base_merge = (
        pgd.merge(AppendOnlyAuditEntry)
        .using(src_alias)
        .on((AppendOnlyAuditEntry.event_code, src_alias.event_code))
    )
    with pytest.raises(pgd.errors.UnsafeDmlError, match="when_matched_update"):
        base_merge.when_matched_update(AppendOnlyAuditEntry.payload.to(src_alias.payload))
    with pytest.raises(pgd.errors.UnsafeDmlError, match="when_matched_delete"):
        base_merge.when_matched_delete()
    with pytest.raises(pgd.errors.UnsafeDmlError, match="when_not_matched_by_source_update"):
        base_merge.when_not_matched_by_source_update(AppendOnlyAuditEntry.payload.to("x"))
    with pytest.raises(pgd.errors.UnsafeDmlError, match="when_not_matched_by_source_delete"):
        base_merge.when_not_matched_by_source_delete()


def test_dml_insert_and_update_many_edge_cases() -> None:
    ins_helpers = importlib.import_module("pgdorm.query._ast._insert_helpers")

    # _dml.py guards
    with pytest.raises(pgd.errors.UnsafeDmlError, match="TypeTable"):
        pgd.insert(SpeciesType)  # ty: ignore[no-matching-overload]
    with pytest.raises(pgd.errors.QueryBuildError, match=r"concrete pg\.Table"):
        pgd.insert(pgd.Table)
    with pytest.raises(TypeError, match="exclude= item"):
        pgd.insert(Guest).values({"email": "a@b"}, by_name=True, exclude=[123])  # ty: ignore[no-matching-overload]
    with pytest.raises(TypeError, match="Patch instance"):
        pgd.update(Guest).patch("not_a_patch")  # ty: ignore[invalid-argument-type]
    assert issubclass(pgd.errors.EmptyPatchError, pgd.errors.QueryBuildError)
    with pytest.raises(pgd.errors.EmptyPatchError, match="empty Patch"):
        pgd.update(Guest).patch(pgd.Patch(Guest))
    with pytest.raises(pgd.errors.EmptyPatchError, match="empty Patch"):
        pgd.update(pgd.Patch(Guest))

    del_q = pgd.delete(Guest).allow_full_table(reason="cleanup").unfiltered(reason="cleanup")
    assert del_q.allow_full_table_reason == "cleanup"
    assert del_q.unfiltered_reason == "cleanup"

    tr = pgd.truncate(StageGuestFeed)
    with pytest.raises(pgd.errors.QueryBuildError, match="tag"):
        tr.tag("  ")
    tr2 = tr.tag("clear_stage").timeout(5.0)
    assert tr2.op_tag == "clear_stage"
    assert tr2.timeout_ms == 5000

    # _insert.py edge cases
    ins = pgd.insert(Room)
    assert ins._on_conflict is None
    fs = ins.from_select(pgd.select(Room).columns(Room.number), columns=[Room.number])
    with pytest.raises(pgd.errors.QueryBuildError, match="Cannot combine"):
        fs.values(number="101")
    with pytest.raises(TypeError, match="RowLockMode"):
        ins.on_conflict_do_select(Room.room_id, for_lock="bad")  # ty: ignore[invalid-argument-type]
    with pytest.raises(pgd.errors.QueryBuildError, match="tag"):
        ins.tag("")
    ins2 = (
        ins.tag("ins_room")
        .timeout(2.0)
        .allow_seq_scan(reason="audit")
        .allow_unprobeable(reason="ok")
    )
    assert ins2.op_tag == "ins_room"
    assert ins2.timeout_ms == 2000
    assert ins2.allow_seq_scan_reason == "audit"
    assert ins2.unprobeable_ack_reason == "ok"

    # InsertMany edge cases
    with pytest.raises(TypeError, match="Room or Create instance"):
        pgd.insert(Room).values("not_a_seq")  # ty: ignore[no-matching-overload]
    with pytest.raises(TypeError, match="or pass by_name=True"):
        pgd.insert(Room).values([{"number": "101"}])  # ty: ignore[no-matching-overload]

    @dataclass(frozen=True)
    class _RoomRow:
        dormitory_id: int
        number: str
        floor: int
        room_category_type_id: int
        max_weight_kg: int

    r1 = _RoomRow(1, "101", 1, 1, 5000)
    r2 = _RoomRow(1, "102", 1, 1, 5000)
    im = pgd.insert(Room).values([r1, r2], by_name=True)
    im_oc = im.on_conflict_do_update(Room.room_id, by_name=True)
    assert im_oc._on_conflict is not None
    with pytest.raises(pgd.errors.QueryBuildError, match="at least one conflict target"):
        im.on_conflict_do_select()
    with pytest.raises(TypeError, match="RowLockMode"):
        im.on_conflict_do_select(Room.room_id, for_lock="bad")  # ty: ignore[invalid-argument-type]
    with pytest.raises(pgd.errors.QueryBuildError, match="tag"):
        im.tag("")
    im2 = im.tag("bulk_ins").timeout(3.0).allow_unprobeable(reason="bulk")
    assert im2.op_tag == "bulk_ins"
    assert im2.timeout_ms == 3000
    assert im2.unprobeable_ack_reason == "bulk"

    # _insert_helpers edge cases
    bogus_col = ColBase(
        name="bogus_col",
        resolved=resolve_pg_type(int),
        owner=None,  # ty: ignore[invalid-argument-type]
        spec=pgd.col(),
    )
    with pytest.raises(pgd.errors.QueryBuildError, match="Unknown column"):
        ins_helpers.normalize_conflict_targets(Room, [bogus_col])
    with pytest.raises(TypeError, match=r"Col\.to"):
        pgd.insert(Room).on_conflict_do_update(Room.room_id, assignments=["bad"])  # ty: ignore[invalid-argument-type]
    with pytest.raises(pgd.errors.QueryBuildError, match="does not belong"):
        pgd.insert(Room).on_conflict_do_update(Room.room_id, assignments=[Guest.email.to("x")])  # ty: ignore[invalid-argument-type]
    with pytest.raises(pgd.errors.QueryBuildError, match="SQL Expr override"):
        pgd.insert(Room).values([{"number": "101"}], by_name=True, floor=Room.floor + 1)
    im_ovr = pgd.insert(Room).values([{"number": "101"}], by_name=True, floor=1)
    assert im_ovr.overrides == (("floor", 1),)
    oc_unset = pgd.insert(Room).on_conflict_do_update(Room.room_id, number=pgd.UNSET, floor=2)
    assert oc_unset.on_conflict is not None
    assert oc_unset.on_conflict.update_assignments == (("floor", 2),)
    assert ins_helpers._source_field_names(object()) == set()

    # _update_many edge cases (explicit PK key, unique single column key, nullable None, meta)
    um_pk = pgd.update_many(
        Guest,
        [{"guest_id": 1, "phone": None}],
        fields=[Guest.phone],
        key=Guest.guest_id,
        by_name=True,
    )
    assert um_pk.key_cols == ("guest_id",)
    um = pgd.update_many(
        Guest,
        [{"email": "a@example.com", "phone": None}],
        fields=[Guest.phone],
        key=Guest.email,
        by_name=True,
    )
    with pytest.raises(pgd.errors.QueryBuildError, match="tag"):
        um.tag(" ")
    um2 = um.tag("upd_phone").timeout(4.0).allow_unprobeable(reason="ok")
    assert um2.op_tag == "upd_phone"
    assert um2.timeout_ms == 4000
    assert um2.unprobeable_ack_reason == "ok"


def test_merge_and_returning_edge_cases() -> None:
    merge_helpers = importlib.import_module("pgdorm.query._ast._merge")
    ret_mod = importlib.import_module("pgdorm.query._ast._returning")

    # External partition guard (non-Table dummy object)
    from pgdorm.model import TableInfo

    class _ExtPart:
        __pg_meta__ = TableInfo(
            external_partition=pgd.ExternalPartition(pgd.Extension("timescaledb"), "ts")
        )

    with pytest.raises(pgd.errors.UnsafeDmlError, match="external partition"):
        pgd.merge(_ExtPart)

    m = pgd.merge(Room)
    with pytest.raises(TypeError, match="sequence of rows"):
        m.using_rows("bad")
    with pytest.raises(TypeError, match=r"Col\.to"):
        m.using(Room).on(Room.room_id).when_matched_update("bad")  # ty: ignore[invalid-argument-type]

    m_unset = (
        m.using(Room).on(Room.room_id).when_matched_update(floor=pgd.UNSET, number=Room.number)
    )
    assert m_unset.when_clauses[0].assignments == (("number", Room.number),)

    with pytest.raises(pgd.errors.QueryBuildError, match="at least one column mapping"):
        m.using(Room).on(Room.room_id).when_not_matched_insert()
    with pytest.raises(pgd.errors.QueryBuildError, match="at least one assignment"):
        m.using(Room).on(Room.room_id).when_not_matched_by_source_update()
    with pytest.raises(pgd.errors.QueryBuildError, match="tag"):
        m.tag("")
    m2 = m.tag("sync_rooms").timeout(1.5).allow_unprobeable(reason="ok")
    assert m2.op_tag == "sync_rooms"
    assert m2.timeout_ms == 1500
    assert m2.unprobeable_ack_reason == "ok"

    # _merge_helpers edge cases
    empty_fs = pgd.select_from_func(pgd.func("generate_series", 1, 2))
    with pytest.raises(pgd.errors.QueryBuildError, match=r"needs \.columns"):
        pgd.merge(Room).using(empty_fs).on(Room.room_id).when_matched_update(by_name=True)
    with pytest.raises(pgd.errors.QueryBuildError, match="expects target Col"):
        pgd.merge(Room).using(Guest).on(("bad", Guest.guest_id))  # ty: ignore[invalid-argument-type]
    with pytest.raises(pgd.errors.QueryBuildError, match="does not belong to source table"):
        pgd.merge(Room).using(Guest).on((Room.room_id, Dormitory.dormitory_id))

    assert "room_id" in merge_helpers.resolve_merge_source_col_types(None, (object(),), Room)
    assert merge_helpers.resolve_merge_source_col_types(None, ({"a": 1},), dict) == {}

    # _returning.py edge cases
    class _SingleScalar(NamedTuple):
        email: str

    r_flat = pgd.delete(Guest).where(Guest.guest_id == 1).returning(Guest).into(_SingleScalar)
    assert r_flat.into_target is not None

    @dataclass(frozen=True)
    class _RetDto:
        fname: str
        tag_col: str

    named_expr = NamedExpr(ColNode(table="guest", name="tag_col", pg_type="text"), name="tag_col")
    r_exprs = (
        pgd.delete(Guest)
        .where(Guest.guest_id == 1)
        .returning(Guest.first_name.alias("fname"), named_expr, Guest.guest_id + 1)
        .into(_RetDto)
    )
    assert r_exprs.into_target is not None

    with pytest.raises(pgd.errors.QueryBuildError, match="tag"):
        r_exprs.tag("")
    r_meta = (
        r_exprs.tag("del_g")
        .timeout(2.5)
        .allow_seq_scan(reason="audit")
        .allow_unprobeable(reason="ok")
    )
    assert r_meta.op_tag == "del_g"
    assert r_meta.timeout_ms == 2500
    assert r_meta.allow_seq_scan_reason == "audit"
    assert r_meta.unprobeable_ack_reason == "ok"

    bad_ret = ret_mod.Returning(stmt=pgd.select_expr(pgd.lit(1)), returning_items=(Guest.guest_id,))
    with pytest.raises(pgd.errors.QueryBuildError, match="no target table"):
        bad_ret.into(_SingleScalar)
