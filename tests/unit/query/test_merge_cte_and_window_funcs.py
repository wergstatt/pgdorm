from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

import pgdorm as pg
from pgdorm.query import (
    compile_create_partition,
    extract_coverage_cols,
    hydration_target,
)
from tests.test_support.dorm import (
    Booking,
    BookingChannelType,
    BookingStatusType,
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
    u = pg.unnest(
        email=["a@dorm.test", "b@dorm.test"],
        first_name=["Ada", "Ben"],
        last_name=["Lovelace", "Trunk"],
        title=["Warm", "Quiet"],
        body=["Great stay", "Peaceful"],
        score=[Decimal(5), Decimal(4)],
    )
    inp = pg.cte("input", pg.select(u))

    # Standalone Merge.using(cte).on_never() auto-hoists the read CTE and emits SourceCol.
    merge_stmt = (
        pg.merge(Guest)
        .using(inp)
        .on_never()
        .when_not_matched_insert(
            email=inp[Guest.email],
            first_name=inp[Guest.first_name],
            last_name=inp[Guest.last_name],
        )
        .returning(
            Guest.guest_id,
            inp[GuestReview.title],
            inp[GuestReview.body].alias("review_body"),
            pg.merge_action(),
        )
    )
    compiled = pg.compile(merge_stmt)
    assert "WITH input AS (" in compiled.sql
    assert "USING input AS s\nON FALSE" in compiled.sql
    assert "VALUES (s.email, s.first_name, s.last_name)" in compiled.sql
    assert "RETURNING\n  t.guest_id,\n  s.title,\n  s.body AS review_body,\n  merge_action()" in (
        compiled.sql
    )
    # Coverage extraction walks MergeCteSource without error.
    not_null, _ = extract_coverage_cols(merge_stmt)
    assert any(tbl == "guest" for tbl, _ in not_null)

    # Writable CTE wrapping Merge with SourceCol + TargetCol + Old/New + MergeAction + Expr.
    ins_parent = pg.cte(
        "ins_parent",
        pg.merge(Guest)
        .using(inp)
        .on_never()
        .when_not_matched_insert(
            email=inp[Guest.email],
            first_name=inp[Guest.first_name],
            last_name=inp[Guest.last_name],
        )
        .returning(
            Guest.guest_id,
            inp[GuestReview.title],
            inp[GuestReview.body],
            inp[GuestReview.score],
        ),
    )
    child_stmt = pg.with_(
        inp,
        ins_parent,
        query=pg.insert(GuestReview)
        .from_select(
            pg.select(ins_parent).columns(
                ins_parent[Guest.guest_id],
                ins_parent[GuestReview.title],
                ins_parent[GuestReview.body],
                ins_parent[GuestReview.score],
            ),
            columns=[
                GuestReview.guest_id,
                GuestReview.title,
                GuestReview.body,
                GuestReview.score,
            ],
        )
        .returning(GuestReview),
    )
    child_sql = pg.compile(child_stmt).sql
    assert "WITH input AS (" in child_sql
    assert "ins_parent AS (\n  MERGE INTO desk.guest AS t\n  USING input AS s\n  ON FALSE" in (
        child_sql
    )
    assert "INSERT INTO desk.guest_review (guest_id, title, body, score)" in child_sql
    assert hydration_target(child_stmt) is GuestReview


def test_merge_cte_on_keys_by_name_and_validations() -> None:
    src_cte = pg.cte(
        "guest_stage",
        pg.select(StageGuestFeed).columns(
            StageGuestFeed.email,
            StageGuestFeed.first_name,
            StageGuestFeed.last_name,
            StageGuestFeed.species_type_id,
            StageGuestFeed.email.alias("alt_email"),
        ),
    )

    # Single-col .on(Target.col) and pair .on((Target.col, cte[col])) + by_name=True on CTE.
    q_single = pg.compile(
        pg.merge(Guest)
        .using(src_cte)
        .on(Guest.email)
        .when_matched_update(by_name=True, exclude=["alt_email"])
        .when_not_matched_insert(by_name=True, exclude=["alt_email"])
    )
    assert "USING guest_stage AS s\nON t.email = s.email" in q_single.sql

    q_pair = pg.compile(
        pg.merge(Guest)
        .using(src_cte)
        .on((Guest.email, src_cte[StageGuestFeed.email.alias("alt_email")]))
        .when_matched_update(
            first_name=src_cte[StageGuestFeed.first_name],
            where=(src_cte[StageGuestFeed.first_name] != ""),
        )
        .returning(
            Guest.guest_id,
            pg.old(Guest.first_name),
            pg.new(Guest.last_name),
            pg.merge_action(),
            (Guest.peanut_points + 1).alias("next_pts"),
        )
    )
    assert "ON t.email = s.alt_email" in q_pair.sql
    assert "WHEN MATCHED AND s.first_name <> $1 THEN" in q_pair.sql

    # WriteCte wrapping Merge returning Old, New, MergeAction, SourceCol, and aliased Expr.
    m_cte = pg.cte(
        "merged_guests",
        pg.merge(Guest)
        .using(src_cte)
        .on(Guest.email)
        .when_matched_update(first_name=src_cte[StageGuestFeed.first_name])
        .returning(
            Guest.guest_id,
            src_cte[StageGuestFeed.email],
            pg.old(Guest.first_name),
            pg.new(Guest.last_name),
            pg.merge_action(),
            (Guest.peanut_points + 1).alias("next_pts"),
        ),
    )
    assert "merge_action" in m_cte._projected_cols
    assert m_cte._projected_cols["merge_action"] == "text"
    assert m_cte._projected_cols["next_pts"] == "int8"

    # Merge using WriteCte inside with_() compiles cleanly and walks WriteCte in coverage.
    ins_regions = pg.cte(
        "ins_regions",
        pg.insert_many(
            Region,
            [Region(code="R1", name="North"), Region(code="R2", name="South")],
        ).returning(Region.region_id, Region.code, Region.name),
    )
    merge_from_wcte = pg.with_(
        ins_regions,
        query=pg.merge(Region)
        .using(ins_regions)
        .on(Region.code)
        .when_matched_update(name=ins_regions[Region.name])
        .returning(Region.region_id, ins_regions[Region.code]),
    )
    wcte_sql = pg.compile(merge_from_wcte).sql
    assert "WITH ins_regions AS (\n  INSERT INTO core.region" in wcte_sql
    assert "USING ins_regions AS s\nON t.code = s.code" in wcte_sql
    assert "RETURNING t.region_id, s.code" in wcte_sql
    not_null, _ = extract_coverage_cols(merge_from_wcte)
    assert any(tbl == "region" for tbl, _ in not_null)

    # Merge.returning with Table, Unnest, and Select sources resolves source_col & hydration.
    ret_tbl = (
        pg.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_not_matched_insert(by_name=True)
        .returning(Guest.guest_id, StageGuestFeed.email, pg.merge_action())
        .into(_MergeAuditRow)
    )
    ret_tbl_sql = pg.compile(ret_tbl).sql
    assert "RETURNING t.guest_id, s.email, merge_action()" in ret_tbl_sql
    assert hydration_target(ret_tbl) is not None

    ret_unnest = (
        pg.merge(Guest)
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
    assert "RETURNING t.guest_id, s.email" in pg.compile(ret_unnest).sql

    ret_sel = (
        pg.merge(Guest)
        .using(pg.select(StageGuestFeed))
        .on(Guest.email)
        .when_not_matched_insert(by_name=True)
        .returning(Guest.guest_id, StageGuestFeed.email)
    )
    assert "RETURNING t.guest_id, s.email" in pg.compile(ret_sel).sql

    # Unbound WriteCte used directly in Merge.using(...) raises helpful QueryBuildError.
    with pytest.raises(pg.QueryBuildError, match="Writable CTE 'ins_regions'"):
        pg.compile(
            pg.merge(Region)
            .using(ins_regions)
            .on(Region.code)
            .when_matched_update(name=ins_regions[Region.name])
        )

    # Validation errors for on_never / on / CTE columns / by_name / not_matched_by_source.
    with pytest.raises(pg.QueryBuildError, match="cannot be combined"):
        pg.merge(Guest).using(src_cte).on(Guest.email).on_never()
    with pytest.raises(pg.QueryBuildError, match="cannot be combined"):
        pg.merge(Guest).using(src_cte).on_never().on(Guest.email)
    with pytest.raises(pg.QueryBuildError, match="on_never"):
        pg.compile(
            pg.merge(Guest)
            .using(src_cte)
            .when_not_matched_insert(email=src_cte[StageGuestFeed.email])
        )
    with pytest.raises(pg.QueryBuildError, match="not projected by CTE"):
        pg.merge(Guest).using(src_cte).on(Guest.guest_id)
    other_cte = pg.cte("other_stage", pg.select(Region).columns(Region.code))
    with pytest.raises(pg.QueryBuildError, match="does not belong to source CTE"):
        pg.merge(Guest).using(src_cte).on((Guest.email, other_cte[Region.code]))
    with pytest.raises(pg.QueryBuildError, match="does not belong to source CTE"):
        pg.merge(Guest).using(Guest).on((Guest.email, other_cte[Region.code]))
    with pytest.raises(pg.QueryBuildError, match="cannot reference source column"):
        pg.merge(Guest).using(src_cte).on(Guest.email).when_not_matched_by_source_update(
            first_name=src_cte[StageGuestFeed.first_name]
        )
    empty_proj_cte = pg.cte("unaliased_stage", pg.select_expr(pg.lit(1)))
    with pytest.raises(pg.QueryBuildError, match="project named columns"):
        pg.merge(Guest).using(empty_proj_cte).on_never().when_not_matched_insert(by_name=True)

    # Merge.returning with unaliased Expr still builds and maps col name as None.
    unaliased_ret = (
        pg.merge(Guest)
        .using(src_cte)
        .on(Guest.email)
        .when_matched_update(first_name=src_cte[StageGuestFeed.first_name])
        .returning(Guest.peanut_points + 1)
    )
    assert hydration_target(unaliased_ret) is None

    # Merge.returning with CteRef source exercises non-(Cte, WriteCte) branch in coverage helper.
    rec_cte = pg.recursive_cte(
        "r_tree",
        pg.select(Region).columns(Region.region_id, Region.code),
        lambda self: pg.select(self).columns(self[Region.region_id], self[Region.code]),
    )
    # Using CteRef via recursive_cte is not a Merge source normally, test CteRef directly:
    from pgdorm.query import CteRef

    ref = CteRef(name="r_ref", _projected_cols=frozendict({"code": "text"}))
    ref_merge = (
        pg.merge(Region)
        .using(ref)
        .on(Region.code)
        .when_matched_update(name=ref[Region.code])
        .returning(Region.region_id, ref[Region.code])
    )
    assert "RETURNING t.region_id, s.code" in pg.compile(ref_merge).sql
    extract_coverage_cols(ref_merge)
    assert rec_cte.recursive


def test_insert_many_in_writable_cte() -> None:
    ins_cte = pg.cte(
        "new_regions",
        pg.insert_many(
            Region,
            [Region(code="E1", name="East"), Region(code="W1", name="West")],
        ).returning(Region.region_id, Region.code),
    )
    q = pg.with_(
        ins_cte,
        query=pg.select(ins_cte).columns(ins_cte[Region.region_id], ins_cte[Region.code]),
    )
    compiled = pg.compile(q)
    assert "WITH new_regions AS (\n  INSERT INTO core.region (code, name, parent_region_id)" in (
        compiled.sql
    )
    assert "FROM unnest(" in compiled.sql
    assert "RETURNING region_id, code" in compiled.sql
    assert "SELECT region_id, code\nFROM new_regions" in compiled.sql


def test_percent_rank_cume_dist_and_create_partition_if_not_exists() -> None:
    q = pg.select(GuestReview).columns(
        GuestReview.title,
        pg.percent_rank().over(order_by=[GuestReview.score.asc()]).alias("pct_rank"),
        pg.cume_dist().over(order_by=[GuestReview.score.asc()]).alias("cum_dist"),
    )
    compiled = pg.compile(q)
    assert "percent_rank() OVER (ORDER BY score ASC) AS pct_rank" in compiled.sql
    assert "cume_dist() OVER (ORDER BY score ASC) AS cum_dist" in compiled.sql

    bounds = pg.PartitionBounds.range(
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


def test_on_conflict_stamp_merge_defaults_cte_hoist_and_prepare_cache() -> None:
    # 1. Explicit updated_at in ON CONFLICT DO UPDATE must not emit a duplicate SET updated_at.
    now_ts = datetime(2026, 6, 1, tzinfo=UTC)
    b = Booking(
        dormitory_id=1,
        primary_guest_id=1,
        booking_status_type_id=BookingStatusType.PENDING,
        booking_channel_type_id=BookingChannelType.DIRECT,
        stay=pg.Range(date(2026, 7, 1), date(2026, 7, 2)),
        reference_code="REF-STAMP",
    )
    oc_sql = pg.compile(
        pg.insert(Booking)
        .values(b)
        .on_conflict_do_update(Booking.reference_code, updated_at=now_ts)
    ).sql
    assert oc_sql.count("updated_at = ") == 1

    # 2. Merge.using_rows preserves mixed omitted default_sql columns and rejects mixed row types.
    g_default = Guest(
        email="d1@dorm.test",
        first_name="A",
        last_name="B",
        species_type_id=Species.SAVANNA,
    )
    g_explicit = Guest(
        email="d2@dorm.test",
        first_name="C",
        last_name="D",
        species_type_id=Species.SAVANNA,
        created_at=now_ts,  # ty: ignore[unknown-argument]
    )
    merge_sql = pg.compile(
        pg.merge(Guest)
        .using_rows([g_default, g_explicit])
        .on(Guest.email)
        .when_matched_update(peanut_points=Guest.peanut_points)
    ).sql
    assert "CASE WHEN" in merge_sql
    with pytest.raises(TypeError, match="expected homogeneous Guest rows"):
        pg.merge(Guest).using_rows([g_default, Region(code="XX", name="Nope")])

    # 3. Unbound CTEs inside HAVING, ON expr, semi_join ON, UPDATE/DELETE WHERE are hoisted.
    c_reg = pg.cte("c_reg", pg.select(Region).columns(Region.region_id))
    cte_exists = pg.exists(pg.select(c_reg).columns(c_reg[Region.region_id]))
    q_having = (
        pg.select(Booking)
        .columns(Booking.dormitory_id, pg.count())
        .group_by(Booking.dormitory_id)
        .having(cte_exists)
    )
    assert pg.compile(q_having).sql.startswith("WITH c_reg AS (")
    q_join_on = (
        pg.select(Booking)
        .columns(Booking.booking_id)
        .join(Region, on=(Booking.dormitory_id == Region.region_id) & cte_exists)
    )
    assert pg.compile(q_join_on).sql.startswith("WITH c_reg AS (")
    q_semi = (
        pg.select(Booking)
        .columns(Booking.booking_id)
        .semi_join(Region, on=(Booking.dormitory_id == Region.region_id) & cte_exists)
    )
    assert pg.compile(q_semi).sql.startswith("WITH c_reg AS (")
    q_upd = pg.update(Region).set(name="Z").where(cte_exists)
    assert pg.compile(q_upd).sql.startswith("WITH c_reg AS (")
    q_del = pg.delete(Region).where(cte_exists)
    assert pg.compile(q_del).sql.startswith("WITH c_reg AS (")

    # 4. PreparedQuery._cache stays bounded across many distinct search_path values.
    pq = pg.prepare(lambda rid: pg.select(Region).where(Region.region_id == rid))
    for i in range(70):
        pq._template(search_path=f"tenant_{i}")
    assert len(pq._cache) <= 64
    assert pq._template(search_path="tenant_69").sql is not None


@dataclass(frozen=True, kw_only=True, slots=True)
class _StatusTransitionRow:
    prev: str
    curr: str
    op: str


def test_returning_ref_alias_across_dml_merge_cte_and_dto() -> None:
    # UPDATE returning aliased OLD/NEW avoids output column collisions.
    upd = (
        pg.update(Guest)
        .set(first_name="Jumbo")
        .where(Guest.guest_id == 1)
        .returning(
            pg.old(Guest.first_name).alias("prev"),
            pg.new(Guest.first_name).alias("curr"),
        )
    )
    assert pg.compile(upd).sql.endswith("RETURNING OLD.first_name AS prev, NEW.first_name AS curr")

    # Re-aliasing replaces the previous output alias instead of nesting.
    upd_realiased = (
        pg.update(Guest)
        .set(first_name="Jumbo")
        .where(Guest.guest_id == 1)
        .returning(pg.old(Guest.first_name).alias("first").alias("prev status"))
    )
    assert pg.compile(upd_realiased).sql.endswith('RETURNING OLD.first_name AS "prev status"')

    # DELETE returning aliased OLD.
    delete_stmt = (
        pg.delete(Guest)
        .where(Guest.guest_id == 1)
        .returning(pg.old(Guest.first_name).alias("removed_name"))
    )
    assert pg.compile(delete_stmt).sql.endswith("RETURNING OLD.first_name AS removed_name")

    # MERGE returning aliased OLD/NEW/merge_action() into a DTO and a WriteCte.
    merge_stmt = (
        pg.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(first_name=StageGuestFeed.first_name)
        .returning(
            pg.old(Guest.first_name).alias("prev"),
            pg.new(Guest.first_name).alias("curr"),
            pg.merge_action().alias("op"),
        )
    )
    assert pg.compile(merge_stmt).sql.endswith(
        "RETURNING OLD.first_name AS prev, NEW.first_name AS curr, merge_action() AS op"
    )
    assert hydration_target(merge_stmt.into(_StatusTransitionRow)) is _StatusTransitionRow

    audit_cte = pg.cte("guest_audit", merge_stmt)
    assert dict(audit_cte._projected_cols) == {
        "prev": "text",
        "curr": "text",
        "op": "text",
    }
    cte_sql = pg.compile(
        pg.with_(
            audit_cte,
            query=pg.select(audit_cte).columns(
                audit_cte[Guest.first_name.alias("prev")],
                audit_cte[Guest.first_name.alias("curr")],
                audit_cte[Guest.first_name.alias("op")],
            ),
        )
    ).sql
    assert "RETURNING OLD.first_name AS prev, NEW.first_name AS curr, merge_action() AS op" in (
        cte_sql
    )
    assert "SELECT prev, curr, op" in cte_sql

    # Reserved keyword aliases are quoted cleanly.
    reserved = (
        pg.update(Guest)
        .set(first_name="Jumbo")
        .where(Guest.guest_id == 1)
        .returning(pg.new(Guest.first_name).alias("order"))
    )
    assert pg.compile(reserved).sql.endswith('RETURNING NEW.first_name AS "order"')

    # Empty / whitespace aliases fail eagerly with QueryBuildError.
    for bad in ("", "   "):
        with pytest.raises(pg.QueryBuildError, match="non-empty alias name"):
            pg.old(Guest.first_name).alias(bad)
        with pytest.raises(pg.QueryBuildError, match="non-empty alias name"):
            pg.new(Guest.first_name).alias(bad)
        with pytest.raises(pg.QueryBuildError, match="non-empty alias name"):
            pg.merge_action().alias(bad)
