from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

import pytest

import pgdorm as pgd
from pgdorm._compat import frozendict
from pgdorm.query._internal import compile_create_partition, extract_coverage_cols, hydration_target
from tests.test_support.dorm import (
    DoorEvent,
    Guest,
    GuestReview,
    Region,
    Species,
    StageGuestFeed,
)

pytestmark = pytest.mark.unit


@dataclass(frozen=True, kw_only=True, slots=True)
class _MergeAuditRow:
    guest_id: int
    email: str
    merge_action: str


def test_merge_on_never_and_cte_source_compilation() -> None:
    u = pgd.unnest(
        email=["a@dorm.test", "b@dorm.test"],
        first_name=["Ada", "Ben"],
        last_name=["Lovelace", "Trunk"],
        title=["Warm", "Quiet"],
        body=["Great stay", "Peaceful"],
        score=[Decimal(5), Decimal(4)],
    )
    inp = pgd.cte("input", pgd.select(u))

    # Standalone Merge.using(cte).on_never() auto-hoists the read CTE and emits SourceCol.
    base_merge = (
        pgd.merge(Guest)
        .using(inp)
        .on_never()
        .when_not_matched_insert(
            email=inp[Guest.email],
            first_name=inp[Guest.first_name],
            last_name=inp[Guest.last_name],
        )
    )
    merge_stmt = base_merge.returning(
        Guest.guest_id,
        inp[GuestReview.title],
        inp[GuestReview.body].alias("review_body"),
        pgd.fn.merge_action(),
    )
    compiled = pgd.compile(merge_stmt)
    assert "WITH input AS (" in compiled.sql
    assert "USING input AS s\nON FALSE" in compiled.sql
    assert "VALUES (s.email, s.first_name, s.last_name)" in compiled.sql
    assert "RETURNING\n  t.guest_id,\n  s.title,\n  s.body AS review_body,\n  merge_action()" in (
        compiled.sql
    )
    # Coverage extraction walks MergeCteSource without error.
    not_null, _ = extract_coverage_cols(merge_stmt)
    assert any(tbl == "guest" for tbl, _ in not_null)

    # Writable CTE wrapping Merge feeding Insert.from_select preserves GuestReview hydration.
    review_cols = (GuestReview.guest_id, GuestReview.title, GuestReview.body, GuestReview.score)
    src_cols = (Guest.guest_id, GuestReview.title, GuestReview.body, GuestReview.score)
    ins_parent = pgd.cte(
        "ins_parent",
        base_merge.returning(Guest.guest_id, *(inp[c] for c in src_cols[1:])),
    )
    child_stmt = pgd.with_(
        inp,
        ins_parent,
        query=pgd.insert(GuestReview)
        .from_select(
            pgd.select(ins_parent).columns(*(ins_parent[c] for c in src_cols)),
            columns=review_cols,
        )
        .returning(GuestReview),
    )
    child_sql = pgd.compile(child_stmt).sql
    assert "WITH input AS (" in child_sql
    assert "ins_parent AS (\n  MERGE INTO desk.guest AS t\n  USING input AS s\n  ON FALSE" in (
        child_sql
    )
    assert "INSERT INTO desk.guest_review (guest_id, title, body, score)" in child_sql
    assert hydration_target(child_stmt) is GuestReview


def test_merge_cte_on_keys_by_name_and_validations() -> None:
    src_cte = pgd.cte(
        "guest_stage",
        pgd.select(StageGuestFeed).columns(
            StageGuestFeed.email,
            StageGuestFeed.first_name,
            StageGuestFeed.last_name,
            StageGuestFeed.species_type_id,
            StageGuestFeed.email.alias("alt_email"),
        ),
    )

    # Single-col .on(Target.col) and pair .on((Target.col, cte[col])) + by_name=True on CTE.
    q_single = pgd.compile(
        pgd.merge(Guest)
        .using(src_cte)
        .on(Guest.email)
        .when_matched_update(by_name=True, exclude=["alt_email"])
        .when_not_matched_insert(by_name=True, exclude=["alt_email"])
    )
    assert "USING guest_stage AS s\nON t.email = s.email" in q_single.sql

    q_pair = pgd.compile(
        pgd.merge(Guest)
        .using(src_cte)
        .on((Guest.email, src_cte[StageGuestFeed.email.alias("alt_email")]))
        .when_matched_update(
            first_name=src_cte[StageGuestFeed.first_name],
            where=(src_cte[StageGuestFeed.first_name] != ""),
        )
        .returning(
            Guest.guest_id,
            pgd.old(Guest.first_name),
            pgd.new(Guest.last_name),
            pgd.fn.merge_action(),
            (Guest.peanut_points + 1).alias("next_pts"),
        )
    )
    assert "ON t.email = s.alt_email" in q_pair.sql
    assert "WHEN MATCHED AND s.first_name <> $1 THEN" in q_pair.sql

    # WriteCte wrapping Merge returning Old, New, MergeAction, SourceCol, and aliased Expr.
    m_cte = pgd.cte(
        "merged_guests",
        pgd.merge(Guest)
        .using(src_cte)
        .on(Guest.email)
        .when_matched_update(first_name=src_cte[StageGuestFeed.first_name])
        .returning(
            Guest.guest_id,
            src_cte[StageGuestFeed.email],
            pgd.old(Guest.first_name),
            pgd.new(Guest.last_name),
            pgd.fn.merge_action(),
            (Guest.peanut_points + 1).alias("next_pts"),
        ),
    )
    assert "merge_action" in m_cte._projected_cols
    assert m_cte._projected_cols["merge_action"] == "text"
    assert m_cte._projected_cols["next_pts"] == "int8"

    # Merge using WriteCte inside with_() compiles cleanly and walks WriteCte in coverage.
    ins_regions = pgd.cte(
        "ins_regions",
        pgd.insert(Region)
        .values(
            [Region(code="R1", name="North"), Region(code="R2", name="South")],
        )
        .returning(Region.region_id, Region.code, Region.name),
    )
    merge_from_wcte = pgd.with_(
        ins_regions,
        query=pgd.merge(Region)
        .using(ins_regions)
        .on(Region.code)
        .when_matched_update(name=ins_regions[Region.name])
        .returning(Region.region_id, ins_regions[Region.code]),
    )
    wcte_sql = pgd.compile(merge_from_wcte).sql
    assert "WITH ins_regions AS (\n  INSERT INTO core.region" in wcte_sql
    assert "USING ins_regions AS s\nON t.code = s.code" in wcte_sql
    assert "RETURNING t.region_id, s.code" in wcte_sql
    not_null, _ = extract_coverage_cols(merge_from_wcte)
    assert any(tbl == "region" for tbl, _ in not_null)

    # Merge.returning with Table, Unnest, and Select sources resolves source_col & hydration.
    ret_tbl = (
        pgd.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_not_matched_insert(by_name=True)
        .returning(Guest.guest_id, StageGuestFeed.email, pgd.fn.merge_action())
        .into(_MergeAuditRow)
    )
    ret_tbl_sql = pgd.compile(ret_tbl).sql
    assert "RETURNING t.guest_id, s.email, merge_action()" in ret_tbl_sql
    assert hydration_target(ret_tbl) is not None

    ret_unnest = (
        pgd.merge(Guest)
        .using_rows(
            [
                StageGuestFeed(
                    email="u@dorm.test",
                    first_name="U",
                    last_name="Row",
                    species_type_id=Species.SAVANNA,
                )
            ]
        )
        .on(Guest.email)
        .when_not_matched_insert(by_name=True)
        .returning(Guest.guest_id, StageGuestFeed.email)
    )
    assert "RETURNING t.guest_id, s.email" in pgd.compile(ret_unnest).sql

    ret_sel = (
        pgd.merge(Guest)
        .using(pgd.select(StageGuestFeed))
        .on(Guest.email)
        .when_not_matched_insert(by_name=True)
        .returning(Guest.guest_id, StageGuestFeed.email)
    )
    assert "RETURNING t.guest_id, s.email" in pgd.compile(ret_sel).sql

    # Unbound WriteCte used directly in Merge.using(...) raises helpful QueryBuildError.
    with pytest.raises(pgd.errors.QueryBuildError, match="Writable CTE 'ins_regions'"):
        pgd.compile(
            pgd.merge(Region)
            .using(ins_regions)
            .on(Region.code)
            .when_matched_update(name=ins_regions[Region.name])
        )

    # Validation errors for on_never / on / CTE columns / by_name / not_matched_by_source.
    with pytest.raises(pgd.errors.QueryBuildError, match="cannot be combined"):
        pgd.merge(Guest).using(src_cte).on(Guest.email).on_never()
    with pytest.raises(pgd.errors.QueryBuildError, match="cannot be combined"):
        pgd.merge(Guest).using(src_cte).on_never().on(Guest.email)
    with pytest.raises(pgd.errors.QueryBuildError, match="on_never"):
        pgd.compile(
            pgd.merge(Guest)
            .using(src_cte)
            .when_not_matched_insert(email=src_cte[StageGuestFeed.email])
        )
    with pytest.raises(pgd.errors.QueryBuildError, match="not projected by CTE"):
        pgd.merge(Guest).using(src_cte).on(Guest.guest_id)
    other_cte = pgd.cte("other_stage", pgd.select(Region).columns(Region.code))
    with pytest.raises(pgd.errors.QueryBuildError, match="does not belong to source CTE"):
        pgd.merge(Guest).using(src_cte).on((Guest.email, other_cte[Region.code]))
    with pytest.raises(pgd.errors.QueryBuildError, match="does not belong to source CTE"):
        pgd.merge(Guest).using(Guest).on((Guest.email, other_cte[Region.code]))
    with pytest.raises(pgd.errors.QueryBuildError, match="cannot reference source column"):
        pgd.merge(Guest).using(src_cte).on(Guest.email).when_not_matched_by_source_update(
            first_name=src_cte[StageGuestFeed.first_name]
        )
    empty_proj_cte = pgd.cte("unaliased_stage", pgd.select_expr(pgd.lit(1)))
    with pytest.raises(pgd.errors.QueryBuildError, match="project named columns"):
        pgd.merge(Guest).using(empty_proj_cte).on_never().when_not_matched_insert(by_name=True)

    # Merge.returning with unaliased Expr still builds and maps col name as None.
    unaliased_ret = (
        pgd.merge(Guest)
        .using(src_cte)
        .on(Guest.email)
        .when_matched_update(first_name=src_cte[StageGuestFeed.first_name])
        .returning(Guest.peanut_points + 1)
    )
    assert hydration_target(unaliased_ret) is None

    # Merge.returning with CteRef source exercises non-(Cte, WriteCte) branch in coverage helper.
    rec_cte = pgd.recursive_cte(
        "r_tree",
        pgd.select(Region).columns(Region.region_id, Region.code),
        lambda self: pgd.select(self).columns(self[Region.region_id], self[Region.code]),
    )
    # Using CteRef via recursive_cte is not a Merge source normally, test CteRef directly:
    from pgdorm.query import CteRef

    ref = CteRef(name="r_ref", _projected_cols=frozendict({"code": "text"}))
    ref_merge = (
        pgd.merge(Region)
        .using(ref)
        .on(Region.code)
        .when_matched_update(name=ref[Region.code])
        .returning(Region.region_id, ref[Region.code])
    )
    assert "RETURNING t.region_id, s.code" in pgd.compile(ref_merge).sql
    extract_coverage_cols(ref_merge)
    assert rec_cte.recursive


def test_insert_many_in_writable_cte() -> None:
    ins_cte = pgd.cte(
        "new_regions",
        pgd.insert(Region)
        .values(
            [Region(code="E1", name="East"), Region(code="W1", name="West")],
        )
        .returning(Region.region_id, Region.code),
    )
    q = pgd.with_(
        ins_cte,
        query=pgd.select(ins_cte).columns(ins_cte[Region.region_id], ins_cte[Region.code]),
    )
    compiled = pgd.compile(q)
    assert "WITH new_regions AS (\n  INSERT INTO core.region (code, name, parent_region_id)" in (
        compiled.sql
    )
    assert "FROM unnest(" in compiled.sql
    assert "RETURNING region_id, code" in compiled.sql
    assert "SELECT region_id, code\nFROM new_regions" in compiled.sql


def test_percent_rank_cume_dist_and_create_partition_if_not_exists() -> None:
    q = pgd.select(GuestReview).columns(
        GuestReview.title,
        pgd.fn.percent_rank().over(order_by=[GuestReview.score.asc()]).alias("pct_rank"),
        pgd.fn.cume_dist().over(order_by=[GuestReview.score.asc()]).alias("cum_dist"),
    )
    compiled = pgd.compile(q)
    assert "percent_rank() OVER (ORDER BY score ASC) AS pct_rank" in compiled.sql
    assert "cume_dist() OVER (ORDER BY score ASC) AS cum_dist" in compiled.sql

    bounds = pgd.PartitionBounds.range(
        datetime(2026, 1, 1, tzinfo=UTC),
        datetime(2026, 2, 1, tzinfo=UTC),
    )
    ddl_default = compile_create_partition(
        DoorEvent,
        name="door_event_2026_01",
        bounds=bounds,
    )
    assert "CREATE TABLE IF NOT EXISTS security.door_event_2026_01" in ddl_default.sql

    ddl_strict = compile_create_partition(
        DoorEvent,
        name="door_event_2026_01",
        bounds=bounds,
        if_not_exists=False,
    )
    assert "CREATE TABLE security.door_event_2026_01" in ddl_strict.sql
    assert "IF NOT EXISTS" not in ddl_strict.sql
