"""Unit tests for MERGE coverage parity and embedded-query SQL AST coverage."""

import pytest

import pgdorm as pgd
from pgdorm.testing import inspect_coverage
from tests.test_support.dorm import Dormitory, Region, Room
from tests.test_support.model_fixtures import SoftDeleteCardPay, SoftDeleteNote

pytestmark = pytest.mark.unit


def test_merge_concrete_source_scope_predicates_and_pk_t_marker() -> None:
    # Concrete source with STI + __default_filter__ must emit WHERE predicates in _cov_mgsrc_0
    m = (
        pgd.merge(SoftDeleteNote)
        .using(SoftDeleteCardPay)
        .on((SoftDeleteNote.body, SoftDeleteCardPay.ref))
        .when_matched_update(SoftDeleteNote.body.to("matched"))
        .when_not_matched_insert(SoftDeleteNote.body.to(SoftDeleteCardPay.ref))
        .when_not_matched_by_source_delete(where=SoftDeleteNote.body == "stale")
    )
    info = inspect_coverage(m)
    assert info.probe_sql is not None
    assert "read_parity_kind_type_id" in info.probe_sql
    assert "deleted_at IS NULL" in info.probe_sql
    # t_marker must use target PK (soft_delete_note_id), never on_pairs[0][0] (body)
    assert "t.soft_delete_note_id IS NOT NULL" in info.probe_sql
    assert "t.body IS NOT NULL" not in info.probe_sql

    # TableAlias source must NOT produce double alias "AS cp AS _ms"
    cp = SoftDeleteCardPay.alias("cp")
    m_alias = (
        pgd.merge(SoftDeleteNote)
        .using(cp)
        .on((SoftDeleteNote.body, cp.ref))
        .when_matched_update(SoftDeleteNote.body.to("ok"))
    )
    alias_info = inspect_coverage(m_alias)
    assert alias_info.probe_sql is not None
    assert "AS cp AS _ms" not in alias_info.probe_sql
    assert "AS _ms" in alias_info.probe_sql


def test_merge_by_name_update_returning_substitutes_source_cols() -> None:
    m = (
        pgd.merge(Dormitory)
        .using(Dormitory.alias("src"))
        .on((Dormitory.code, Dormitory.alias("src").code))
        .when_matched_update(by_name=True)
        .returning(pgd.case((Dormitory.name == "A", 1), else_=0))
    )
    info = inspect_coverage(m)
    assert info.probe_sql is not None
    assert "s.name" in info.probe_sql


def test_embedded_query_branches_preserved_across_all_statement_kinds() -> None:
    base_sel = (
        pgd.select(Room)
        .columns(
            Room.number,
            pgd.case((Room.max_guests > 2, "big"), else_="small").alias("sz"),
        )
        .where((Room.max_guests > 1) | (Room.floor == 1))
    )
    base_info = inspect_coverage(base_sel)
    base_count = len(base_info.branches)
    assert base_count >= 8

    # 1. INSERT ... SELECT (no ON CONFLICT, no RETURNING)
    ins_sel = pgd.insert(Region).from_select(base_sel, (Region.code, Region.name))
    ins_info = inspect_coverage(ins_sel)
    assert len(ins_info.branches) == base_count
    assert ins_info.probe_sql is not None
    assert ins_info.unprobeable_reason is None

    # 2. INSERT ... SELECT with ON CONFLICT DO NOTHING (measures BOTH SELECT + ON CONFLICT)
    ins_oc = (
        pgd.insert(Region)
        .from_select(base_sel, (Region.code, Region.name))
        .on_conflict_do_nothing(Region.code)
    )
    ins_oc_info = inspect_coverage(ins_oc)
    assert len(ins_oc_info.branches) > base_count
    assert ins_oc_info.probe_sql is not None

    # 3. INSERT ... SELECT wrapping a WithQuery (CTE inside from_select)
    cte_r = pgd.cte(
        "active_rooms",
        pgd.select(Room).columns(Room.number, Room.max_guests).where(Room.max_guests > 0),
    )
    with_sel = pgd.with_(
        cte_r,
        query=pgd.select(cte_r).columns(
            cte_r.col("number", str),
            pgd.case((cte_r.col("max_guests", int) > 2, "big"), else_="small"),
        ),
    )
    ins_with = pgd.insert(Region).from_select(with_sel, (Region.code, Region.name))
    ins_with_info = inspect_coverage(ins_with)
    assert len(ins_with_info.branches) == len(inspect_coverage(with_sel).branches)
    assert ins_with_info.probe_sql is not None

    # 4. MERGE ... USING (Select) measures BOTH source SELECT + MERGE arms
    src_sel = (
        pgd.select(Room)
        .columns(
            Room.number.alias("code"),
            pgd.case((Room.max_guests > 2, "big"), else_="small").alias("name"),
        )
        .where((Room.max_guests > 1) | (Room.floor == 1))
    )
    mrg_sel = (
        pgd.merge(Region)
        .using(src_sel)
        .on((Region.code, Region.code))
        .when_matched_update(Region.name.to("upd"))
        .when_not_matched_insert(by_name=True)
    )
    mrg_info = inspect_coverage(mrg_sel)
    assert len(mrg_info.branches) >= base_count + 2
    assert mrg_info.probe_sql is not None

    # 5. UPDATE ... WHERE EXISTS (Select with branches) measures inner subquery branches
    sub_exists = pgd.select(Room).where(
        (Room.dormitory_id == Dormitory.dormitory_id) & ((Room.max_guests > 1) | (Room.floor == 1))
    )
    upd_sub = pgd.update(Dormitory).set(name="updated").where(pgd.exists(sub_exists))
    upd_info = inspect_coverage(upd_sub)
    assert len(upd_info.branches) > 4
    assert upd_info.probe_sql is not None

    # 6. DELETE ... WHERE id IN (Select with branches) measures inner subquery branches
    sub_in = (
        pgd.select(Room).columns(Room.dormitory_id).where((Room.max_guests > 1) | (Room.floor == 1))
    )
    del_sub = pgd.delete(Dormitory).where(pgd.in_subquery(Dormitory.dormitory_id, sub_in))
    del_info = inspect_coverage(del_sub)
    assert len(del_info.branches) > 4
    assert del_info.probe_sql is not None

    # 7. Uncorrelated SetOp inside EXISTS measures inner SetOp branches
    setop_sub = pgd.union(
        pgd.select(Room).columns(Room.room_id).where(Room.max_guests > 2),
        pgd.select(Room).columns(Room.room_id).where(Room.floor == 1),
    )
    sel_setop_exists = pgd.select(Region).where(pgd.exists(setop_sub))
    se_info = inspect_coverage(sel_setop_exists)
    assert len(se_info.branches) >= len(inspect_coverage(setop_sub).branches) + 2
    assert se_info.unprobeable_reason is None
