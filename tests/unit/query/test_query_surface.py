from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any, NamedTuple

import pytest
from pydantic import BaseModel

import pgdorm as pgd
from pgdorm import typing as pgt
from pgdorm.model import CustomType
from pgdorm.query import StageOptions
from pgdorm.query._internal import (
    compile_create_partition,
    compile_stage_batch,
    compile_statement,
    compile_type_table_seed,
    hydration_target,
)
from tests.test_support.dorm import (
    Bath,
    Booking,
    BookingGuest,
    Charge,
    ChargeKindType,
    DoorEvent,
    DoorEventDefault,
    FrontDeskNote,
    Guest,
    GuestReviewArchive,
    Region,
    RoomFixture,
    SpeciesType,
    StageGuestFeed,
)


class FilteredAccount(pgd.Table, schema="public"):
    filtered_account_id: pgd.Col[int] = pgd.pk()
    name: pgd.Col[str] = pgd.col()
    active: pgd.Col[bool] = pgd.col(default=True)
    badge: pgd.Col[Annotated[str, CustomType(pg_type="citext")]] = pgd.col(default="std")
    created_at: pgd.Col[datetime] = pgd.col(default=pgd.fn.now())

    @classmethod
    def __default_filter__(cls) -> pgd.Expr[bool]:
        return cls.active.is_true()


class StageDel(pgd.Table, temp=pgd.enums.OnCommit.DELETE_ROWS):
    email: pgd.Col[str] = pgd.col()
    first_name: pgd.Col[str] = pgd.col()


@dataclass
class GuestSummaryDC:
    guest_id: int
    email: str


class GuestSummaryNT(NamedTuple):
    guest_id: int
    email: str


class GuestSummaryBM(BaseModel):
    guest_id: int
    email: str


@dataclass
class BadSummaryDC:
    nonexistent_col: int


def test_agg_windows_grouping_and_select_clauses() -> None:
    expr_amt = Charge.quantity + 1
    q = (
        pgd.select(Charge)
        .columns(
            Charge.booking_id,
            pgd.fn.count(Charge.charge_id, distinct=True).alias("cnt"),
            pgd.fn.avg(Charge.unit_price).alias("avg_amt"),
            pgd.fn.grouping(Charge.booking_id).alias("grp"),
            pgd.fn.row_number()
            .over(partition_by=(Charge.booking_id,), order_by=(Charge.charge_id.asc(),))
            .alias("rn"),
            pgd.fn.rank().over(order_by=(Charge.unit_price.desc(),)).alias("rk"),
            pgd.fn.dense_rank().over(order_by=(Charge.unit_price.desc(),)).alias("drk"),
            pgd.fn.lag(Charge.unit_price).over(order_by=(Charge.charge_id.asc(),)).alias("lag0"),
            pgd.fn.lag(Charge.quantity, 2, 0)
            .over(order_by=(Charge.charge_id.asc(),))
            .alias("lag2"),
            pgd.fn.lead(Charge.unit_price).over(order_by=(Charge.charge_id.asc(),)).alias("lead0"),
            pgd.fn.lead(Charge.quantity, default=0)
            .over(order_by=(Charge.charge_id.asc(),))
            .alias("lead1"),
            pgd.fn.first_value(Charge.unit_price)
            .over(order_by=(Charge.charge_id.asc(),))
            .alias("fv"),
            pgd.fn.last_value(Charge.unit_price)
            .over(order_by=(Charge.charge_id.asc(),))
            .alias("lv"),
        )
        .group_by(
            Charge.booking_id,
            expr_amt,
            pgd.fn.rollup(Charge.booking_id, expr_amt),
        )
        .order_by(Charge.booking_id.asc())
        .limit(10)
        .tag("analytics.summary")
        .timeout(timedelta(seconds=2))
    )
    compiled = compile_statement(q)
    assert "ROLLUP" in compiled.sql
    assert "/* op:analytics.summary */" in compiled.sql

    for locked in (
        pgd.select(Guest).for_update(of=(Guest,), nowait=True),
        pgd.select(Guest).for_no_key_update(skip_locked=True),
        pgd.select(Guest).for_share(),
        pgd.select(Guest).for_key_share(nowait=True),
    ):
        assert "FOR " in compile_statement(locked).sql

    with pytest.raises(pgd.errors.QueryBuildError, match="nowait=True and skip_locked=True"):
        pgd.select(Guest).for_update(nowait=True, skip_locked=True)
    with pytest.raises(ValueError, match="positive finite duration"):
        pgd.select(Guest).timeout(0)
    with pytest.raises(ValueError, match="positive finite duration"):
        pgd.select(Guest).timeout(float("inf"))
    with pytest.raises(pgd.errors.QueryBuildError, match="non-empty reason"):
        pgd.select(FilteredAccount).unfiltered(reason="   ")
    with pytest.raises(pgd.errors.QueryBuildError, match="non-empty reason"):
        pgd.select(Guest).allow_seq_scan(reason="  ")

    q_seq = pgd.select(Guest).join(GuestReviewArchive).allow_seq_scan(reason="batch")
    assert "JOIN" in compile_statement(q_seq).sql

    with pytest.raises(pgd.errors.JoinLintError, match="booking\\(primary_guest_id\\) -> guest"):
        pgd.select(Booking).join(BookingGuest).join(Guest)

    fixture_q = pgd.select(Bath).join(RoomFixture)
    assert "JOIN" in compile_statement(fixture_q).sql
    assert "xmin" in compile_statement(pgd.select(FrontDeskNote)).sql
    assert (
        compile_statement(
            pgd.select(Booking)
            .join(BookingGuest)
            .join(Guest, via=BookingGuest.guest_id)
            .columns(Booking.booking_id, Guest.email)
        ).sql
        is not None
    )
    assert (
        compile_statement(pgd.select(FilteredAccount).columns(FilteredAccount.badge)).sql
        is not None
    )
    assert compile_statement(pgd.select(FilteredAccount).unfiltered(reason="audit")).sql is not None
    asof_filtered = compile_statement(
        pgd.select(Guest)
        .asof_join(
            FilteredAccount,
            on_at=(Guest.created_at, FilteredAccount.created_at),
        )
        .allow_seq_scan(reason="test")
    ).sql
    assert "filtered_account.active IS TRUE" in asof_filtered
    asof_unfiltered = compile_statement(
        pgd.select(Guest)
        .asof_join(
            FilteredAccount,
            on_at=(Guest.created_at, FilteredAccount.created_at),
        )
        .unfiltered(reason="audit")
        .allow_seq_scan(reason="test")
    ).sql
    assert "filtered_account.active IS TRUE" not in asof_unfiltered
    knn_unfiltered = compile_statement(
        pgd.select(Guest)
        .knn_join(
            FilteredAccount,
            on_at=(Guest.created_at, FilteredAccount.created_at),
            k=2,
        )
        .unfiltered(reason="audit")
        .allow_seq_scan(reason="test")
    ).sql
    assert "filtered_account.active =" not in knn_unfiltered


def test_into_row_models_set_ops_ctes_and_lateral() -> None:
    q_dc = pgd.select(Guest).into(GuestSummaryDC)
    q_nt = pgd.select(Guest).into(GuestSummaryNT)
    q_bm = pgd.select(Guest).columns(Guest.guest_id, Guest.email).into(GuestSummaryBM)
    from pgdorm.query._internal import FlatIntoTarget, TuplePostTarget

    for q_m, m_cls in ((q_dc, GuestSummaryDC), (q_nt, GuestSummaryNT), (q_bm, GuestSummaryBM)):
        m_t = hydration_target(q_m)
        assert isinstance(m_t, FlatIntoTarget)
        assert (m_t.model_cls, dict(m_t.posts)) == (
            m_cls,
            {
                "guest_id": (None, None, True, False, None, f"{m_cls.__name__}.guest_id"),
                "email": (
                    None,
                    Guest.email.type_decorator,
                    True,
                    False,
                    None,
                    f"{m_cls.__name__}.email",
                ),
            },
        )
    assert hydration_target(pgd.select(Guest)) is Guest
    assert hydration_target(pgd.select(Guest).columns(Guest.first_name)) is None
    em_t = hydration_target(pgd.select(Guest).columns(Guest.email))
    assert isinstance(em_t, TuplePostTarget)
    assert em_t.posts == ((None, Guest.email.type_decorator, False, False, None, "guest.email"),)

    with pytest.raises(TypeError, match=r"is a pg\.Table"):
        pgd.select(Guest).into(Guest)
    with pytest.raises(TypeError, match="requires a @dataclass"):
        pgd.select(Guest).into(dict)
    with pytest.raises(pgd.errors.QueryBuildError, match="do not exist on Guest"):
        pgd.select(Guest).into(BadSummaryDC)

    s1 = pgd.select(Guest).where(Guest.guest_id == 1)
    s2 = pgd.select(Guest).where(Guest.guest_id == 2)
    s_cols: Any = pgd.select(Guest).columns(Guest.email)
    u = (
        pgd.union(s1, s2)
        .union(s1)
        .union_all(s1)
        .intersect(s2)
        .intersect_all(s1)
        .except_(s1)
        .except_all(s2)
    )
    chained = s1.union(s2).union_all(s1).intersect(s2).intersect_all(s1).except_(s2).except_all(s1)
    assert "INTERSECT ALL" in compile_statement(pgd.intersect_all(s1, s2)).sql
    assert "EXCEPT ALL" in compile_statement(pgd.except_all(s1, s2)).sql
    assert "INTERSECT ALL" in compile_statement(chained).sql
    assert "EXCEPT ALL" in compile_statement(chained).sql
    assert hydration_target(chained) is Guest
    assert "UNION ALL" in compile_statement(s1.union_all(s2)).sql
    assert "INTERSECT" in compile_statement(s1.intersect(s2)).sql
    assert "INTERSECT ALL" in compile_statement(s1.intersect_all(s2)).sql
    assert "EXCEPT" in compile_statement(s1.except_(s2)).sql
    assert "EXCEPT ALL" in compile_statement(s1.except_all(s2)).sql
    u2 = pgd.union_all(s1, s2).order_by(Guest.guest_id.asc()).limit(5).tag("ops.u")
    assert hydration_target(u) is Guest
    inter_t = hydration_target(pgd.intersect(s1, s2).into(GuestSummaryDC))
    assert isinstance(inter_t, FlatIntoTarget)
    assert (inter_t.model_cls, dict(inter_t.posts)) == (
        GuestSummaryDC,
        {
            "guest_id": (None, None, True, False, None, "GuestSummaryDC.guest_id"),
            "email": (
                None,
                Guest.email.type_decorator,
                True,
                False,
                None,
                "GuestSummaryDC.email",
            ),
        },
    )
    assert hydration_target(pgd.except_(s1, s_cols)) is None
    assert "UNION" in compile_statement(u).sql
    assert "LIMIT" in compile_statement(u2).sql

    from pgdorm.query import CycleClause, SearchClause

    base_cte = pgd.cte("base_c", s1)
    rec = pgd.recursive_cte(
        "walk",
        pgd.select(Region).columns(Region.region_id),
        lambda ref: (
            pgd.select(Region)
            .join_cte(ref, Region.parent_region_id, ref[Region.region_id])
            .columns(Region.region_id)
        ),
        columns=("region_id",),
        search=SearchClause(
            order=pgd.enums.SearchOrder.DEPTH, by=(Region.region_id,), set_col="order_seq"
        ),
        cycle=CycleClause(columns=(Region.region_id,), set_col="is_cycle", using_col="path"),
    )
    wq = pgd.with_(base_cte, rec, query=pgd.select(rec).columns(rec[Region.region_id])).tag(
        "ops.cte"
    )
    assert "WITH RECURSIVE" in compile_statement(wq).sql
    assert "SEARCH DEPTH FIRST" in compile_statement(wq).sql
    assert "CYCLE" in compile_statement(wq).sql
    assert hydration_target(wq) is None
    wq_into_t = hydration_target(wq.into(GuestSummaryDC))
    assert isinstance(wq_into_t, FlatIntoTarget)
    assert wq_into_t.model_cls is GuestSummaryDC
    assert hydration_target(pgd.with_(base_cte, query=s1)) is Guest

    dml_query = pgd.delete(Guest).where(Guest.guest_id == 1)
    wwq = pgd.with_(base_cte, query=dml_query)
    assert isinstance(wwq, pgt.WriteWithQuery)
    assert not isinstance(wwq, pgt.ReadQuery)
    assert "DELETE FROM" in compile_statement(wwq).sql

    with pytest.raises(ValueError, match="non-empty reason"):
        pgd.select(Booking).unfiltered(reason=" ")


def test_dml_merge_cti_staging_copy_and_prepare() -> None:
    ins_curr = (
        pgd.insert(Charge)
        .values(
            Charge(
                booking_id=pgd.fn.currval(Booking.booking_id),
                charge_kind_type_id=ChargeKindType.NIGHTLY_RATE,
                description="Night",
                unit_price=Decimal("10.00"),
            )
        )
        .on_conflict_do_select(Charge.charge_id, for_lock=pgd.enums.RowLockMode.UPDATE)
        .returning(Charge)
        .tag("ops.ins")
    )
    assert "currval" in compile_statement(ins_curr).sql
    assert hydration_target(ins_curr) is Charge

    @dataclass(frozen=True, slots=True)
    class ChargeSummaryDC:
        charge_id: int
        description: str

    from pgdorm.query._internal import FlatIntoTarget

    charge_t = hydration_target(ins_curr.into(ChargeSummaryDC))
    assert isinstance(charge_t, FlatIntoTarget)
    assert charge_t.model_cls is ChargeSummaryDC
    with pytest.raises(pgd.errors.QueryBuildError, match="do not exist on Charge"):
        ins_curr.into(GuestSummaryDC)

    ins_note = (
        pgd.insert(FrontDeskNote)
        .values(FrontDeskNote(dormitory_id=1, message="Hi"))
        .returning(FrontDeskNote)
    )
    assert "xmin" in compile_statement(ins_note).sql
    ins_badge = (
        pgd.insert(FilteredAccount)
        .values(FilteredAccount(name="Ada"))
        .returning(FilteredAccount.badge)
    )
    assert compile_statement(ins_badge).sql is not None

    im = pgd.insert_many(
        FilteredAccount,
        [
            FilteredAccount(name="A"),
            FilteredAccount(name="B", created_at=datetime(2026, 1, 1, tzinfo=UTC)),
        ],
    )
    assert "unnest(" in compile_statement(im).sql

    p_name = pgd.param("nm", str)
    upd = (
        pgd.update(FilteredAccount)
        .set(name=p_name, badge=FilteredAccount.name, active=pgd.UNSET)
        .where(FilteredAccount.filtered_account_id == 1)
        .unfiltered(reason="admin")
        .returning(pgd.old(FilteredAccount.name), pgd.new(FilteredAccount.name))
    )
    assert "RETURNING" in compile_statement(upd).sql
    assert hydration_target(upd) is None
    assert (
        hydration_target(pgd.update(Guest).set(first_name="x").where(Guest.guest_id == 1)) is None
    )

    upd_patch = (
        pgd.update(Guest).patch(pgd.Patch(Guest, first_name="patched")).where(Guest.guest_id == 1)
    )
    assert "UPDATE" in compile_statement(upd_patch).sql

    with pytest.raises(pgd.errors.QueryBuildError, match="Unknown columns"):
        pgd.update(Guest).set(no_such_col=1)
    with pytest.raises(pgd.errors.QueryBuildError, match="generated column"):
        pgd.update(Guest).set(full_name="X")
    with pytest.raises(pgd.errors.QueryBuildError, match="empty Patch"):
        pgd.update(Guest).patch(pgd.Patch(Guest))
    with pytest.raises(pgd.errors.UnsafeDmlError):
        compile_statement(pgd.update(Guest).set(first_name="x"))
    with pytest.raises(pgd.errors.UnsafeDmlError):
        compile_statement(pgd.delete(Guest))
    with pytest.raises(pgd.errors.UnsafeDmlError):
        pgd.merge(DoorEventDefault)

    assert (
        compile_statement(
            pgd.update(Bath)
            .set(capacity_liters=600)
            .where(Bath.room_fixture_id == 1)
            .returning(Bath.capacity_liters)
        ).sql
        is not None
    )

    m_stmt = (
        pgd.merge(Guest)
        .using(pgd.select(StageGuestFeed))
        .on(Guest.email)
        .when_matched_delete()
        .when_not_matched_do_nothing()
        .returning(pgd.fn.merge_action(), Guest.guest_id)
    )
    assert "MERGE INTO" in compile_statement(m_stmt).sql

    assert "pg_temp" in compile_statement(pgd.select(StageDel)).sql
    batch_del_default = compile_stage_batch(
        StageDel, [StageDel(email="a@herd.org", first_name="Ada")]
    )
    assert len(batch_del_default) == 3
    assert "ANALYZE" in batch_del_default[-1].sql
    batch_del = compile_stage_batch(
        StageDel,
        [StageDel(email="a@herd.org", first_name="Ada")],
        StageOptions(index_on=(StageDel.email,), analyze=True),
    )
    assert len(batch_del) == 4
    batch_drop = compile_stage_batch(
        StageGuestFeed,
        [],
        StageOptions(index_on=(StageGuestFeed.email,), analyze=False),
        pool_mode=pgd.enums.PoolMode.TRANSACTION,
    )
    assert len(batch_drop) == 2
    assert (
        len(
            compile_stage_batch(
                StageGuestFeed,
                [],
                StageOptions(analyze=False),
                pool_mode=pgd.enums.PoolMode.TRANSACTION,
            )
        )
        == 1
    )
    with pytest.raises(ValueError, match=r"temp=OnCommit\.\*"):
        compile_stage_batch(Guest, [])
    with pytest.raises(ValueError, match=r"pool_mode=PoolMode\.TRANSACTION"):
        compile_stage_batch(StageDel, [], pool_mode=pgd.enums.PoolMode.TRANSACTION)

    seed_sql, _ = compile_type_table_seed(SpeciesType)
    assert "ON CONFLICT" in seed_sql
    part_ddl = compile_create_partition(
        DoorEvent, name="door_event_p1", bounds=pgd.PartitionBounds.default()
    )
    assert "PARTITION OF" in part_ddl.sql

    pq_stmt = pgd.prepare(pgd.select(Guest).where(Guest.guest_id == pgd.param("gid", int)))
    assert pq_stmt.param_names == ("gid",)
    assert "SELECT" in pq_stmt.sql
    bq_read = pq_stmt.bind(1)
    assert hydration_target(bq_read) is Guest
    assert "desk.guest" in compile_statement(bq_read, search_path="s1").sql
    assert "desk.guest" in compile_statement(bq_read, search_path="s1").sql  # cache hit

    pq_fn = pgd.prepare(
        lambda gid, nm: pgd.update(Guest).set(first_name=nm).where(Guest.guest_id == gid)
    )
    bq_write = pq_fn.bind(1, nm="bob")
    assert compile_statement(bq_write).sql.startswith("UPDATE")

    with pytest.raises(TypeError, match="takes at most"):
        pq_stmt.bind(1, 2)
    with pytest.raises(TypeError, match="multiple values"):
        pq_stmt.bind(1, gid=2)
    with pytest.raises(TypeError, match="does not support \\*args"):
        pgd.prepare(lambda *_args: pgd.select(Guest))


def test_query_internal_bridge_is_disjoint_from_public_query_facade() -> None:
    import pgdorm.query as pq
    import pgdorm.query._internal as pqi

    pqi_public = {k for k in vars(pqi) if not k.startswith("_")}
    assert set(pq.__all__).isdisjoint(pqi_public)
    assert len(pq.__all__) == 119
    for sym in (
        "compile_stage_batch",
        "compile_lock_table_batch",
        "compile_type_table_seed",
        "extract_coverage_cols",
        "prepare_copy_in",
        "build_keyed_fixpoint_plan",
    ):
        assert hasattr(pqi, sym)
        assert not hasattr(pq, sym)
