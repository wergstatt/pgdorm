from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any, NamedTuple

import pytest
from pydantic import BaseModel

import pgdorm as pg
from pgdorm import typing as pgt
from pgdorm.model import CustomType
from pgdorm.query import (
    compile_copy_from,
    compile_copy_to,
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
    CleaningTask,
    DoorEvent,
    DoorEventDefault,
    FrontDeskNote,
    Guest,
    Region,
    Room,
    SpeciesType,
    StageGuestFeed,
    Task,
)


class FilteredAccount(pg.Table, schema="public"):
    filtered_account_id: pg.Col[int] = pg.pk(default=pg.identity())
    name: pg.Col[str] = pg.col()
    active: pg.Col[bool] = pg.col(default=True)
    badge: pg.Col[Annotated[str, CustomType(pg_type="citext")]] = pg.col(default="std")
    created_at: pg.Col[datetime] = pg.col(default=pg.now())

    @classmethod
    def __default_filter__(cls) -> pg.Expr[bool]:
        return cls.active == True  # noqa: E712


class StageDel(pg.Table, temp=True, on_commit=pg.enums.OnCommit.DELETE_ROWS):
    email: pg.Col[str] = pg.col()
    first_name: pg.Col[str] = pg.col()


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
        pg.select(Charge)
        .columns(
            Charge.booking_id,
            pg.count(Charge.charge_id, distinct=True).alias("cnt"),
            pg.avg(Charge.unit_price).alias("avg_amt"),
            pg.grouping(Charge.booking_id).alias("grp"),
            pg.row_number()
            .over(partition_by=(Charge.booking_id,), order_by=(Charge.charge_id.asc(),))
            .alias("rn"),
            pg.rank().over(order_by=(Charge.unit_price.desc(),)).alias("rk"),
            pg.dense_rank().over(order_by=(Charge.unit_price.desc(),)).alias("drk"),
            pg.lag(Charge.unit_price).over(order_by=(Charge.charge_id.asc(),)).alias("lag0"),
            pg.lag(Charge.quantity, 2, 0).over(order_by=(Charge.charge_id.asc(),)).alias("lag2"),
            pg.lead(Charge.unit_price).over(order_by=(Charge.charge_id.asc(),)).alias("lead0"),
            pg.lead(Charge.quantity, default=0)
            .over(order_by=(Charge.charge_id.asc(),))
            .alias("lead1"),
            pg.first_value(Charge.unit_price).over(order_by=(Charge.charge_id.asc(),)).alias("fv"),
            pg.last_value(Charge.unit_price).over(order_by=(Charge.charge_id.asc(),)).alias("lv"),
        )
        .group_by(
            Charge.booking_id,
            expr_amt,
            pg.rollup(Charge.booking_id, expr_amt),
        )
        .qualify(pg.col_ref("rn", returns=int) <= 3)
        .qualify(pg.col_ref("rk", returns=int) >= 1)
        .order_by(Charge.booking_id.asc())
        .limit(10)
        .tag("analytics.summary")
        .timeout(timedelta(seconds=2))
    )
    compiled = compile_statement(q)
    assert "ROLLUP" in compiled.sql
    assert "QUALIFY" not in compiled.sql
    assert "/* op:analytics.summary */" in compiled.sql

    for locked in (
        pg.select(Guest).for_update(of=(Guest,), nowait=True),
        pg.select(Guest).for_no_key_update(skip_locked=True),
        pg.select(Guest).for_share(),
        pg.select(Guest).for_key_share(nowait=True),
    ):
        assert "FOR " in compile_statement(locked).sql

    with pytest.raises(ValueError, match="nowait=True and skip_locked=True"):
        pg.select(Guest).for_update(nowait=True, skip_locked=True)
    with pytest.raises(ValueError, match="positive finite duration"):
        pg.select(Guest).timeout(0)
    with pytest.raises(ValueError, match="positive finite duration"):
        pg.select(Guest).timeout(float("inf"))
    with pytest.raises(ValueError, match="non-empty reason"):
        pg.select(FilteredAccount).unfiltered(reason="   ")
    with pytest.raises(ValueError, match="non-empty reason"):
        pg.select(Guest).allow_seq_scan(reason="  ")

    q_seq = pg.select(Task).join(CleaningTask).allow_seq_scan(reason="batch")
    assert "JOIN" in compile_statement(q_seq).sql

    with pytest.raises(pg.JoinLintError, match="booking\\(primary_guest_id\\) -> guest"):
        pg.select(Booking).join(BookingGuest).join(Guest)

    cti_q = pg.select(Bath)
    assert "JOIN" in compile_statement(cti_q).sql
    assert "xmin" in compile_statement(pg.select(FrontDeskNote)).sql
    assert (
        compile_statement(
            pg.select(Booking)
            .join(BookingGuest)
            .join(Guest, via=BookingGuest.guest_id)
            .columns(Booking.booking_id, Guest.email)
        ).sql
        is not None
    )
    assert (
        compile_statement(pg.select(FilteredAccount).columns(FilteredAccount.badge)).sql is not None
    )
    assert compile_statement(pg.select(FilteredAccount).unfiltered(reason="audit")).sql is not None
    asof_filtered = compile_statement(
        pg.select(Guest)
        .asof_join(
            FilteredAccount,
            on_at=(Guest.created_at, FilteredAccount.created_at),
        )
        .allow_seq_scan(reason="test")
    ).sql
    assert "filtered_account.active =" in asof_filtered
    asof_unfiltered = compile_statement(
        pg.select(Guest)
        .asof_join(
            FilteredAccount,
            on_at=(Guest.created_at, FilteredAccount.created_at),
        )
        .unfiltered(reason="audit")
        .allow_seq_scan(reason="test")
    ).sql
    assert "filtered_account.active =" not in asof_unfiltered
    knn_unfiltered = compile_statement(
        pg.select(Guest)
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
    q_dc = pg.select(Guest).into(GuestSummaryDC)
    q_nt = pg.select(Guest).into(GuestSummaryNT)
    q_bm = pg.select(Guest).columns(Guest.guest_id, Guest.email).into(GuestSummaryBM)
    assert hydration_target(q_dc) is GuestSummaryDC
    assert hydration_target(q_nt) is GuestSummaryNT
    assert hydration_target(q_bm) is GuestSummaryBM
    assert hydration_target(pg.select(Guest)) is Guest
    assert hydration_target(pg.select(Guest).columns(Guest.email)) is None

    with pytest.raises(TypeError, match=r"is a pg\.Table"):
        pg.select(Guest).into(Guest)
    with pytest.raises(TypeError, match="requires a @dataclass"):
        pg.select(Guest).into(dict)
    with pytest.raises(pg.QueryBuildError, match="do not exist on Guest"):
        pg.select(Guest).into(BadSummaryDC)

    s1 = pg.select(Guest).where(Guest.guest_id == 1)
    s2 = pg.select(Guest).where(Guest.guest_id == 2)
    s_cols: Any = pg.select(Guest).columns(Guest.email)
    u = pg.union(s1, s2).union(s1).union_all(s1).intersect(s2).except_(s1)
    u2 = pg.union_all(s1, s2).order_by(Guest.guest_id.asc()).limit(5).tag("ops.u")
    assert hydration_target(u) is Guest
    assert hydration_target(pg.intersect(s1, s2).into(GuestSummaryDC)) is GuestSummaryDC
    assert hydration_target(pg.except_(s1, s_cols)) is None
    assert "UNION" in compile_statement(u).sql
    assert "LIMIT" in compile_statement(u2).sql

    base_cte = pg.cte("base_c", s1)
    rec = pg.recursive_cte(
        "walk",
        pg.select(Region).columns(Region.region_id),
        lambda ref: (
            pg.select(Region)
            .join_cte(ref, Region.parent_region_id, ref.col("region_id", int))
            .columns(Region.region_id)
        ),
        columns=("region_id",),
        search=(pg.enums.SearchOrder.DEPTH, ("region_id",), "order_seq"),
        cycle=(("region_id",), "is_cycle", "path"),
    )
    wq = pg.with_(base_cte, rec, query=pg.select(rec).columns(rec.col("region_id"))).tag("ops.cte")
    assert "WITH RECURSIVE" in compile_statement(wq).sql
    assert "SEARCH DEPTH FIRST" in compile_statement(wq).sql
    assert "CYCLE" in compile_statement(wq).sql
    assert hydration_target(wq) is None
    assert hydration_target(wq.into(GuestSummaryDC)) is GuestSummaryDC
    assert hydration_target(pg.with_(base_cte, query=s1)) is Guest

    dml_query = pg.delete(Guest).where(Guest.guest_id == 1)
    wwq = pg.with_(base_cte, query=dml_query)
    assert isinstance(wwq, pgt.WriteWithQuery)
    assert not isinstance(wwq, pgt.ReadQuery)
    assert "DELETE FROM" in compile_statement(wwq).sql

    lat = (
        pg.lateral_jsonb(
            Booking,
            Charge,
            on=(Booking.booking_id, Charge.booking_id),
            fields=(Charge.charge_id, ("amt", "unit_price")),
            alias="entries",
            child_order_by=(Charge.charge_id.asc(),),
        )
        .where(Booking.booking_id > 0)
        .order_by(Booking.booking_id.asc())
        .limit(5)
        .unfiltered(reason="admin")
        .tag("ops.lat")
    )
    assert hydration_target(lat) is None
    assert "LATERAL" in compile_statement(lat).sql
    with pytest.raises(ValueError, match="non-empty reason"):
        lat.unfiltered(reason=" ")


def test_dml_merge_cti_staging_copy_and_prepare() -> None:
    ins_curr = (
        pg.insert(Charge)
        .values(
            Charge(
                booking_id=pg.currval(Booking.booking_id),
                charge_kind_type_id=ChargeKindType.NIGHTLY_RATE,
                description="Night",
                unit_price=Decimal("10.00"),
            )
        )
        .on_conflict_do_select(Charge.charge_id, for_lock=pg.enums.RowLockMode.UPDATE)
        .returning(Charge)
        .tag("ops.ins")
    )
    assert "currval" in compile_statement(ins_curr).sql
    assert hydration_target(ins_curr) is Charge

    @dataclass(frozen=True, slots=True)
    class ChargeSummaryDC:
        charge_id: int
        description: str

    assert hydration_target(ins_curr.into(ChargeSummaryDC)) is ChargeSummaryDC
    with pytest.raises(pg.QueryBuildError, match="do not exist on Charge"):
        ins_curr.into(GuestSummaryDC)

    ins_note = (
        pg.insert(FrontDeskNote)
        .values(FrontDeskNote(dormitory_id=1, message="Hi"))
        .returning(FrontDeskNote)
    )
    assert "xmin" in compile_statement(ins_note).sql
    ins_badge = (
        pg.insert(FilteredAccount)
        .values(FilteredAccount(name="Ada"))
        .returning(FilteredAccount.badge)
    )
    assert compile_statement(ins_badge).sql is not None

    im = pg.insert_many(
        FilteredAccount,
        [
            FilteredAccount(name="A"),
            FilteredAccount(name="B", created_at=datetime(2026, 1, 1, tzinfo=UTC)),
        ],
    )
    assert "unnest(" in compile_statement(im).sql

    p_name = pg.param("nm", str)
    upd = (
        pg.update(FilteredAccount)
        .set(name=p_name, badge=FilteredAccount.name, active=pg.UNSET)
        .where(FilteredAccount.filtered_account_id == 1)
        .unfiltered(reason="admin")
        .returning(pg.old(FilteredAccount.name), pg.new(FilteredAccount.name))
    )
    assert "RETURNING" in compile_statement(upd).sql
    assert hydration_target(upd) is None
    assert hydration_target(pg.update(Guest).set(first_name="x").where(Guest.guest_id == 1)) is None

    upd_patch = (
        pg.update(Guest).patch(pg.Patch(Guest, first_name="patched")).where(Guest.guest_id == 1)
    )
    assert "UPDATE" in compile_statement(upd_patch).sql

    with pytest.raises(pg.QueryBuildError, match="Unknown columns"):
        pg.update(Guest).set(no_such_col=1)
    with pytest.raises(pg.QueryBuildError, match="generated column"):
        pg.update(Guest).set(full_name="X")
    with pytest.raises(pg.QueryBuildError, match="empty Patch"):
        pg.update(Guest).patch(pg.Patch(Guest))
    with pytest.raises(pg.UnsafeDmlError):
        compile_statement(pg.update(Guest).set(first_name="x"))
    with pytest.raises(pg.UnsafeDmlError):
        compile_statement(pg.delete(Guest))
    with pytest.raises(pg.UnsafeDmlError):
        pg.merge(DoorEventDefault)

    cti_ins = pg.insert(Bath).values(
        Bath(room_id=pg.currval(Room.room_id), installed_on=date(2026, 1, 1), capacity_liters=500)
    )
    assert "currval" in compile_statement(cti_ins).sql
    with pytest.raises(ValueError, match="owned by parent table"):
        compile_statement(
            pg.update(Bath).set(installed_on=date(2026, 1, 2)).where(Bath.room_fixture_id == 1)
        )
    assert (
        compile_statement(
            pg.update(Bath)
            .set(capacity_liters=600)
            .where(Bath.room_fixture_id == 1)
            .returning(Bath.capacity_liters)
        ).sql
        is not None
    )
    sub_hyd = pg.insert_subtype(Bath, room_fixture_id=1, capacity_liters=500).returning(Bath)
    sub_col = pg.insert_subtype(Bath, room_fixture_id=1, capacity_liters=500).returning(
        Bath.capacity_liters
    )
    assert "JOIN" in compile_statement(sub_hyd).sql
    assert "RETURNING" in compile_statement(sub_col).sql

    m_stmt = (
        pg.merge(Guest)
        .using(pg.select(StageGuestFeed))
        .on(Guest.email)
        .when_matched_delete()
        .when_not_matched_do_nothing()
        .returning(pg.merge_action(), Guest.guest_id)
    )
    assert "MERGE INTO" in compile_statement(m_stmt).sql

    assert "pg_temp" in compile_statement(pg.select(StageDel)).sql
    batch_del_default = compile_stage_batch(
        StageDel, [StageDel(email="a@herd.org", first_name="Ada")]
    )
    assert len(batch_del_default) == 3
    assert "ANALYZE" in batch_del_default[-1].sql
    batch_del = compile_stage_batch(
        StageDel,
        [StageDel(email="a@herd.org", first_name="Ada")],
        index_on=(StageDel.email,),
        analyze=True,
    )
    assert len(batch_del) == 4
    batch_drop = compile_stage_batch(
        StageGuestFeed,
        [],
        pool_mode=pg.enums.PoolMode.TRANSACTION,
        index_on=(StageGuestFeed.email,),
        analyze=False,
    )
    assert len(batch_drop) == 2
    assert (
        len(
            compile_stage_batch(
                StageGuestFeed, [], pool_mode=pg.enums.PoolMode.TRANSACTION, analyze=False
            )
        )
        == 1
    )
    with pytest.raises(ValueError, match="temp=True"):
        compile_stage_batch(Guest, [])
    with pytest.raises(ValueError, match=r"pool_mode=PoolMode\.TRANSACTION"):
        compile_stage_batch(StageDel, [], pool_mode=pg.enums.PoolMode.TRANSACTION)

    seed_sql, _ = compile_type_table_seed(SpeciesType)
    assert "ON CONFLICT" in seed_sql
    part_ddl = compile_create_partition(DoorEvent, name="door_event_p1", default=True)
    assert "PARTITION OF" in part_ddl.sql

    copy_sel_all, _ = compile_copy_to(pg.select(FilteredAccount).unfiltered(reason="export"))
    copy_sel_cols, _ = compile_copy_to(
        pg.select(FilteredAccount)
        .unfiltered(reason="export")
        .columns(FilteredAccount.filtered_account_id, FilteredAccount.name)
    )
    assert "COPY (" in copy_sel_all
    assert "COPY (" in copy_sel_cols
    with pytest.raises(ValueError, match="parameter-free Select"):
        compile_copy_to(pg.select(Guest).where(Guest.guest_id == 1))
    c_copy = pg.cte("c1", pg.select(Guest))
    with pytest.raises(ValueError, match="Table-backed Select"):
        compile_copy_to(pg.select(c_copy).columns(c_copy.col("guest_id")))
    with pytest.raises(ValueError, match="column projections"):
        compile_copy_to(pg.select(Guest).columns(pg.count()))

    for mode in (
        pg.enums.CopyOnError.STOP,
        pg.enums.CopyOnError.IGNORE,
        pg.enums.CopyOnError.SET_NULL,
    ):
        sql_cf, _, _, _ = compile_copy_from(Guest, on_error=mode)
        assert "FROM STDIN" in sql_cf
    sql_cf_cols, _, _, _ = compile_copy_from(Guest, columns=(Guest.first_name,))
    assert "first_name" in sql_cf_cols

    class OnlyIdentity(pg.Table, schema="public"):
        only_identity_id: pg.Col[int] = pg.pk(default=pg.identity())

    with pytest.raises(ValueError, match="No writable columns"):
        compile_copy_from(OnlyIdentity)

    pq_stmt = pg.prepare(pg.select(Guest).where(Guest.guest_id == pg.param("gid", int)))
    assert pq_stmt.param_names == ("gid",)
    assert "SELECT" in pq_stmt.sql
    bq_read = pq_stmt.bind(1)
    assert hydration_target(bq_read) is Guest
    assert "desk.guest" in compile_statement(bq_read, search_path="s1").sql
    assert "desk.guest" in compile_statement(bq_read, search_path="s1").sql  # cache hit

    pq_fn = pg.prepare(
        lambda gid, nm: pg.update(Guest).set(first_name=nm).where(Guest.guest_id == gid)
    )
    bq_write = pq_fn.bind(1, nm="bob")
    assert compile_statement(bq_write).sql.startswith("UPDATE")

    with pytest.raises(TypeError, match="takes at most"):
        pq_stmt.bind(1, 2)
    with pytest.raises(TypeError, match="multiple values"):
        pq_stmt.bind(1, gid=2)
    with pytest.raises(TypeError, match="does not support \\*args"):
        pg.prepare(lambda *_args: pg.select(Guest))


def test_compile_lock_table_batch_rules_and_ordering() -> None:
    from datetime import timedelta

    from pgdorm.query import compile_lock_table_batch
    from tests.test_support.dorm import Booking, CardPayment, Room, SecurityDeskLog

    qs = compile_lock_table_batch(
        (Room, Booking, CardPayment),
        mode=pg.enums.TableLockMode.SHARE_ROW_EXCLUSIVE,
        timeout="2s",
    )
    assert len(qs) == 2
    assert "set_config($1, $2, $3)" in qs[0].sql
    assert qs[1].sql == (
        "LOCK TABLE desk.booking, desk.payment, ops.room IN SHARE ROW EXCLUSIVE MODE"
    )

    qs_td = compile_lock_table_batch(
        (Booking, Room),
        mode=pg.enums.TableLockMode.EXCLUSIVE,
        timeout=timedelta(milliseconds=250),
    )
    assert len(qs_td) == 2
    assert qs_td[1].sql == "LOCK TABLE desk.booking, ops.room IN EXCLUSIVE MODE"

    qs_nw = compile_lock_table_batch(
        (Room,),
        mode=pg.enums.TableLockMode.ACCESS_EXCLUSIVE,
        nowait=True,
        reason="cut over staging swap",
    )
    assert len(qs_nw) == 1
    assert qs_nw[0].sql == "LOCK TABLE ops.room IN ACCESS EXCLUSIVE MODE NOWAIT"

    with pytest.raises(ValueError, match="at least one"):
        compile_lock_table_batch((), mode=pg.enums.TableLockMode.SHARE, nowait=True)
    with pytest.raises(TypeError, match=r"concrete pg\.Table"):
        compile_lock_table_batch((SecurityDeskLog,), mode=pg.enums.TableLockMode.SHARE, nowait=True)
    with pytest.raises(ValueError, match="cannot combine timeout= with nowait=True"):
        compile_lock_table_batch(
            (Room,), mode=pg.enums.TableLockMode.SHARE, timeout="1s", nowait=True
        )
    with pytest.raises(ValueError, match=r"requires either timeout=.* or nowait=True"):
        compile_lock_table_batch((Room,), mode=pg.enums.TableLockMode.SHARE)
    with pytest.raises(ValueError, match="ACCESS_EXCLUSIVE requires a non-empty reason"):
        compile_lock_table_batch((Room,), mode=pg.enums.TableLockMode.ACCESS_EXCLUSIVE, nowait=True)
    with pytest.raises(ValueError, match="> 0ms"):
        compile_lock_table_batch((Room,), mode=pg.enums.TableLockMode.SHARE, timeout=timedelta(0))
    with pytest.raises(ValueError, match="non-empty PostgreSQL duration"):
        compile_lock_table_batch((Room,), mode=pg.enums.TableLockMode.SHARE, timeout="   ")
