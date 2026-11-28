from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import IntEnum
from typing import Annotated, Any, NamedTuple

import pytest
from pydantic import BaseModel

import pgdorm as pg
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


class StatusEnum(IntEnum):
    OPEN = 1
    CLOSED = 2


class StatusEnumType(pg.TypeTable, enum=StatusEnum):
    status_enum_type_id: pg.Col[StatusEnum] = pg.pk()


class Account(pg.Table, optimistic_lock=True, default_filter=lambda t: t.active == True):  # noqa: E712
    account_id: pg.Col[int] = pg.pk(default=pg.identity())
    name: pg.Col[str] = pg.col()
    active: pg.Col[bool] = pg.col(default=True)
    badge: pg.Col[Annotated[str, CustomType(pg_type="citext")]] = pg.col(default="std")
    created_at: pg.Col[datetime] = pg.col(default=pg.now())
    upper_name: pg.Col[str] = pg.generated("upper(name)", mode="stored")


class Ledger(pg.Table, optimistic_lock=True):
    ledger_id: pg.Col[int] = pg.pk(default=pg.identity())
    account_id: pg.Col[int] = pg.fk(Account.account_id)
    reviewer_id: pg.Col[int] = pg.fk(Account.account_id)
    amount: pg.Col[int] = pg.col(default=0)
    note: pg.Col[str | None] = pg.col(default=None)


class UnindexedRef(pg.Table):
    unindexed_ref_id: pg.Col[int] = pg.pk(default=pg.identity())
    account_id: pg.Col[int] = pg.fk(Account.account_id, auto_index=False)


class StageDel(pg.Table, temp=True, on_commit="delete_rows"):
    account_id: pg.Col[int] = pg.col()
    name: pg.Col[str] = pg.col()


class StageDrop(pg.Table, temp=True, on_commit="drop"):
    account_id: pg.Col[int] = pg.col()
    name: pg.Col[str] = pg.col()


class OnlyIdentity(pg.Table):
    only_identity_id: pg.Col[int] = pg.pk(default=pg.identity())


class ReadonlyReport(pg.Table, read_only=True):
    label: pg.Col[str] = pg.col()


class BaseItem(pg.Table):
    base_item_id: pg.Col[int] = pg.pk(default=pg.identity())
    account_id: pg.Col[int] = pg.fk(Account.account_id)
    title: pg.Col[str] = pg.col()


class SubItem(BaseItem, joined=True):
    detail: pg.Col[str] = pg.col()


class EventPart(pg.Table, partition_by=pg.PartitionBy.range("day_key")):
    event_part_id: pg.Col[int] = pg.pk(default=pg.identity())
    day_key: pg.Col[int] = pg.pk()


@dataclass
class AcctSummaryDC:
    account_id: int
    name: str


class AcctSummaryNT(NamedTuple):
    account_id: int
    name: str


class AcctSummaryBM(BaseModel):
    account_id: int
    name: str


@dataclass
class BadSummaryDC:
    nonexistent_col: int


def test_agg_windows_grouping_and_select_clauses() -> None:
    expr_amt = Ledger.amount + 1
    q = (
        pg.select(Ledger)
        .columns(
            Ledger.account_id,
            pg.count(Ledger.ledger_id, distinct=True).alias("cnt"),
            pg.avg(Ledger.amount).alias("avg_amt"),
            pg.grouping(Ledger.account_id).alias("grp"),
            pg.row_number()
            .over(partition_by=(Ledger.account_id,), order_by=(Ledger.ledger_id.asc(),))
            .alias("rn"),
            pg.rank().over(order_by=(Ledger.amount.desc(),)).alias("rk"),
            pg.dense_rank().over(order_by=(Ledger.amount.desc(),)).alias("drk"),
            pg.lag(Ledger.amount).over(order_by=(Ledger.ledger_id.asc(),)).alias("lag0"),
            pg.lag(Ledger.amount, 2, 0, ignore_nulls=True)
            .over(order_by=(Ledger.ledger_id.asc(),))
            .alias("lag2"),
            pg.lead(Ledger.amount).over(order_by=(Ledger.ledger_id.asc(),)).alias("lead0"),
            pg.lead(Ledger.amount, default=0, ignore_nulls=False)
            .over(order_by=(Ledger.ledger_id.asc(),))
            .alias("lead1"),
            pg.first_value(Ledger.amount, ignore_nulls=True)
            .over(order_by=(Ledger.ledger_id.asc(),))
            .alias("fv"),
            pg.last_value(Ledger.amount, ignore_nulls=False)
            .over(order_by=(Ledger.ledger_id.asc(),))
            .alias("lv"),
        )
        .group_by(
            Ledger.account_id,
            expr_amt,
            pg.rollup(Ledger.account_id, expr_amt),
            pg.cube(Ledger.account_id),
            pg.grouping_sets((Ledger.account_id,), ()),
        )
        .qualify(pg.col_ref("rn", returns=int) <= 3)
        .qualify(pg.col_ref("rk", returns=int) >= 1)
        .order_by(Ledger.account_id.asc())
        .limit(10)
        .tag("analytics.summary")
        .timeout(timedelta(seconds=2))
    )
    compiled = compile_statement(q)
    assert "ROLLUP" in compiled.sql and "CUBE" in compiled.sql and "GROUPING SETS" in compiled.sql
    assert "QUALIFY" not in compiled.sql
    assert "/* op:analytics.summary */" in compiled.sql

    for locked in (
        pg.select(Account).for_update(of=(Account,), nowait=True),
        pg.select(Account).for_no_key_update(skip_locked=True),
        pg.select(Account).for_share(),
        pg.select(Account).for_key_share(nowait=True),
    ):
        assert "FOR " in compile_statement(locked).sql

    with pytest.raises(ValueError, match="nowait=True and skip_locked=True"):
        pg.select(Account).for_update(nowait=True, skip_locked=True)
    with pytest.raises(ValueError, match="positive finite duration"):
        pg.select(Account).timeout(0)
    with pytest.raises(ValueError, match="positive finite duration"):
        pg.select(Account).timeout(float("inf"))
    with pytest.raises(ValueError, match="non-empty reason"):
        pg.select(Account).unfiltered(reason="   ")
    with pytest.raises(ValueError, match="non-empty reason"):
        pg.select(Account).allow_seq_scan(reason="  ")

    q_seq = pg.select(UnindexedRef).join(Account).allow_seq_scan(reason="batch")
    assert "JOIN" in compile_statement(q_seq).sql

    with pytest.raises(pg.JoinLintError, match="ledger\\(account_id\\) -> account"):
        pg.select(Ledger).join(Account)

    cti_q = pg.select(SubItem)
    assert "JOIN" in compile_statement(cti_q).sql
    assert '"xmin"' in compile_statement(pg.select(Account)).sql
    assert (
        compile_statement(
            pg.select(Ledger)
            .join(Account, via=Ledger.account_id)
            .columns(Ledger.ledger_id, Account.badge)
        ).sql
        is not None
    )
    assert compile_statement(pg.select(Account).unfiltered(reason="audit")).sql is not None


def test_into_row_models_set_ops_ctes_lateral_and_nested_records() -> None:
    q_dc = pg.select(Account).into(AcctSummaryDC)
    q_nt = pg.select(Account).into(AcctSummaryNT)
    q_bm = pg.select(Account).columns(Account.account_id, Account.name).into(AcctSummaryBM)
    assert hydration_target(q_dc) is AcctSummaryDC
    assert hydration_target(q_nt) is AcctSummaryNT
    assert hydration_target(q_bm) is AcctSummaryBM
    assert hydration_target(pg.select(Account)) is Account
    assert hydration_target(pg.select(Account).columns(Account.name)) is None

    with pytest.raises(TypeError, match=r"is a pg\.Table"):
        pg.select(Account).into(Account)
    with pytest.raises(TypeError, match="requires a @dataclass"):
        pg.select(Account).into(dict)
    with pytest.raises(pg.QueryBuildError, match="do not exist on Account"):
        pg.select(Account).into(BadSummaryDC)

    s1 = pg.select(Account).where(Account.account_id == 1)
    s2 = pg.select(Account).where(Account.account_id == 2)
    s_cols: Any = pg.select(Account).columns(Account.name)
    u = pg.union(s1, s2).union(s1).union_all(s1).intersect(s2).except_(s1)
    u2 = pg.union_all(s1, s2).order_by(Account.account_id.asc()).limit(5).tag("ops.u")
    assert hydration_target(u) is Account
    assert hydration_target(pg.intersect(s1, s2).into(AcctSummaryDC)) is AcctSummaryDC
    assert hydration_target(pg.except_(s1, s_cols)) is None
    assert "UNION" in compile_statement(u).sql
    assert "LIMIT" in compile_statement(u2).sql

    base_cte = pg.cte("base_c", s1)
    rec = pg.recursive_cte(
        "walk",
        pg.select(Account).columns(Account.account_id),
        lambda ref: (
            pg.select(Account)
            .join_cte(ref, Account.account_id, ref.col("account_id", int))
            .columns(Account.account_id)
        ),
        columns=("account_id",),
        search=("depth", ("account_id",), "order_seq"),
        cycle=(("account_id",), "is_cycle", "path"),
    )
    wq = pg.with_(base_cte, rec, query=pg.select(rec).columns(rec.col("account_id"))).tag("ops.cte")
    assert "WITH RECURSIVE" in compile_statement(wq).sql
    assert "SEARCH DEPTH FIRST" in compile_statement(wq).sql
    assert "CYCLE" in compile_statement(wq).sql
    assert hydration_target(wq) is None
    assert hydration_target(wq.into(AcctSummaryDC)) is AcctSummaryDC
    assert hydration_target(pg.with_(base_cte, query=s1)) is Account

    bad_query: Any = pg.delete(Account).where(Account.account_id == 1)
    with pytest.raises(TypeError, match="only accepts SELECT or SetOp"):
        pg.with_(base_cte, query=bad_query)

    lat = (
        pg.lateral_jsonb(
            Account,
            Ledger,
            on=(Account.account_id, Ledger.account_id),
            fields=(Ledger.ledger_id, ("amt", "amount")),
            alias="entries",
            child_order_by=(Ledger.ledger_id.asc(),),
        )
        .where(Account.account_id > 0)
        .order_by(Account.account_id.asc())
        .limit(5)
        .unfiltered(reason="admin")
        .tag("ops.lat")
    )
    assert hydration_target(lat) is None
    assert "LATERAL" in compile_statement(lat).sql
    with pytest.raises(ValueError, match="non-empty reason"):
        lat.unfiltered(reason=" ")

    nr = (
        pg.nested_records(
            Account,
            Ledger,
            on=(Account.account_id, Ledger.account_id),
            child_order_by=(Ledger.ledger_id.asc(),),
        )
        .where(Account.account_id > 0)
        .order_by(Account.account_id.asc())
        .limit(5)
        .unfiltered(reason="admin")
        .tag("ops.nr")
    )
    assert hydration_target(nr) == (Account, Ledger)
    assert "ARRAY(" in compile_statement(nr).sql
    nr_plain = pg.nested_records(
        BaseItem, UnindexedRef, on=(BaseItem.account_id, UnindexedRef.account_id)
    )
    assert "ARRAY(" in compile_statement(nr_plain).sql
    with pytest.raises(ValueError, match="non-empty reason"):
        nr.unfiltered(reason="")


def test_dml_merge_cti_staging_copy_and_prepare() -> None:
    ins_curr = (
        pg.insert(Ledger)
        .values(Ledger(account_id=pg.currval(Account.account_id), reviewer_id=1, amount=10))
        .on_conflict_do_select(Ledger.ledger_id, for_lock="update")
        .returning(Ledger)
        .tag("ops.ins")
    )
    assert "currval" in compile_statement(ins_curr).sql
    assert hydration_target(ins_curr) is Ledger
    assert hydration_target(ins_curr.into(AcctSummaryDC)) is AcctSummaryDC

    ins_acct = pg.insert(Account).values(Account(name="Ada")).returning(Account)
    assert '"xmin"' in compile_statement(ins_acct).sql
    ins_badge = pg.insert(Account).values(Account(name="Ada")).returning(Account.badge)
    assert compile_statement(ins_badge).sql is not None

    im = pg.insert_many(
        Account,
        [
            Account(name="A"),
            Account(name="B", created_at=datetime(2026, 1, 1, tzinfo=UTC)),
        ],
    )
    assert "unnest(" in compile_statement(im).sql

    p_name = pg.param("nm", str)
    upd = (
        pg.update(Account)
        .set(name=p_name, badge=Account.name, active=pg.UNSET)
        .where(Account.account_id == 1)
        .unfiltered(reason="admin")
        .returning(pg.old(Account.name), pg.new(Account.name))
    )
    assert "RETURNING" in compile_statement(upd).sql
    assert hydration_target(upd) is None
    assert hydration_target(pg.update(Account).set(name="x").where(Account.account_id == 1)) is None

    upd_patch = (
        pg.update(Account).patch(pg.Patch(Account, name="patched")).where(Account.account_id == 1)
    )
    assert "UPDATE" in compile_statement(upd_patch).sql

    with pytest.raises(AttributeError, match="Unknown columns"):
        pg.update(Account).set(no_such_col=1)
    with pytest.raises(ValueError, match="generated column"):
        pg.update(Account).set(upper_name="X")
    with pytest.raises(ValueError, match="empty Patch"):
        pg.update(Account).patch(pg.Patch(Account))
    with pytest.raises(pg.UnsafeDmlError):
        compile_statement(pg.update(Account).set(name="x"))
    with pytest.raises(pg.UnsafeDmlError):
        compile_statement(pg.delete(Account))
    with pytest.raises(pg.UnsafeDmlError):
        pg.merge(ReadonlyReport)

    cti_ins = pg.insert(SubItem).values(
        SubItem(account_id=pg.currval(Account.account_id), title="t", detail="d")
    )
    assert "currval" in compile_statement(cti_ins).sql
    with pytest.raises(ValueError, match="owned by parent table"):
        compile_statement(pg.update(SubItem).set(title="x").where(SubItem.base_item_id == 1))
    assert (
        compile_statement(
            pg.update(SubItem)
            .set(detail="y")
            .where(SubItem.base_item_id == 1)
            .returning(SubItem.detail)
        ).sql
        is not None
    )
    sub_hyd = pg.insert_subtype(SubItem, base_item_id=1, detail="d").returning(SubItem)
    sub_col = pg.insert_subtype(SubItem, base_item_id=1, detail="d").returning(SubItem.detail)
    assert "JOIN" in compile_statement(sub_hyd).sql
    assert "RETURNING" in compile_statement(sub_col).sql

    m_stmt = (
        pg.merge(Account)
        .using(pg.select(StageDrop))
        .on(Account.account_id)
        .when_matched_delete()
        .when_not_matched_do_nothing()
        .returning(pg.merge_action(), Account.account_id)
    )
    assert "MERGE INTO" in compile_statement(m_stmt).sql

    assert "pg_temp" in compile_statement(pg.select(StageDel)).sql
    batch_del = compile_stage_batch(
        StageDel,
        [StageDel(account_id=1, name="x")],
        index_on=(StageDel.account_id,),
        analyze=True,
    )
    assert len(batch_del) == 4
    batch_drop = compile_stage_batch(
        StageDrop,
        [],
        pool_mode="transaction",
        index_on=(StageDrop.account_id,),
        analyze=False,
    )
    assert len(batch_drop) == 2
    assert len(compile_stage_batch(StageDrop, [], pool_mode="transaction", analyze=False)) == 1
    with pytest.raises(ValueError, match="temp=True"):
        compile_stage_batch(Account, [])
    with pytest.raises(ValueError, match="pool_mode='transaction'"):
        compile_stage_batch(StageDel, [], pool_mode="transaction")

    seed_sql, _ = compile_type_table_seed(StatusEnumType)
    assert "ON CONFLICT" in seed_sql
    part_ddl = compile_create_partition(EventPart, name="event_part_p1", default=True)
    assert "PARTITION OF" in part_ddl.sql

    copy_sel_all, _ = compile_copy_to(pg.select(Account).unfiltered(reason="export"))
    copy_sel_cols, _ = compile_copy_to(
        pg.select(Account).unfiltered(reason="export").columns(Account.account_id, Account.name)
    )
    assert "COPY (" in copy_sel_all and "COPY (" in copy_sel_cols
    with pytest.raises(ValueError, match="parameter-free Select"):
        compile_copy_to(pg.select(Account).where(Account.account_id == 1))
    with pytest.raises(ValueError, match="Table-backed Select"):
        compile_copy_to(pg.select(pg.cte("c1", pg.select(Account))))
    with pytest.raises(ValueError, match="column projections"):
        compile_copy_to(pg.select(Account).unfiltered(reason="x").columns(pg.count()))

    for mode in ("stop", "ignore", "set_null"):
        sql_cf, _, _, _ = compile_copy_from(Account, on_error=mode)
        assert "FROM STDIN" in sql_cf
    sql_cf_cols, _, _, _ = compile_copy_from(Account, columns=(Account.name,))
    assert '"name"' in sql_cf_cols
    with pytest.raises(ValueError, match="No writable columns"):
        compile_copy_from(OnlyIdentity)

    pq_stmt = pg.prepare(pg.select(Account).where(Account.account_id == pg.param("aid", int)))
    assert pq_stmt.param_names == ("aid",)
    assert "SELECT" in pq_stmt.sql
    bq_read = pq_stmt.bind(1)
    assert hydration_target(bq_read) is Account
    assert '"s1"' in compile_statement(bq_read, search_path="s1").sql
    assert '"s1"' in compile_statement(bq_read, search_path="s1").sql  # cache hit

    pq_fn = pg.prepare(
        lambda aid, nm: pg.update(Account).set(name=nm).where(Account.account_id == aid)
    )
    bq_write = pq_fn.bind(1, nm="bob")
    assert compile_statement(bq_write).sql.startswith("UPDATE")

    with pytest.raises(TypeError, match="takes at most"):
        pq_stmt.bind(1, 2)
    with pytest.raises(TypeError, match="multiple values"):
        pq_stmt.bind(1, aid=2)
    with pytest.raises(TypeError, match="does not support \\*args"):
        pg.prepare(lambda *args: pg.select(Account))
