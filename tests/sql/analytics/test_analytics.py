from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest

import pgdorm as pg
from pgdorm.testing import (
    PgContainerInfo,
    SpecRecord,
    TestDB,
    render_scenario_readme,
    write_or_check_readme,
)
from tests.sql.analytics.schema import Employee, Sale


async def test_aliases_keyset_rollup_windows_qualify_and_row_locks(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    request: pytest.FixtureRequest,
) -> None:
    await pg_db.create_all(Employee, Sale)

    alice = await pg_db.one(
        pg.insert(Employee).values(Employee(name="Alice", department="eng")).returning(Employee)
    )
    bob = await pg_db.one(
        pg.insert(Employee)
        .values(Employee(name="Bob", department="eng", manager_id=alice.employee_id))
        .returning(Employee)
    )
    carol = await pg_db.one(
        pg.insert(Employee)
        .values(Employee(name="Carol", department="sales", manager_id=alice.employee_id))
        .returning(Employee)
    )

    await pg_db.execute(
        pg.insert_many(
            Sale,
            [
                Sale(
                    employee_id=bob.employee_id,
                    region="eu",
                    channel="web",
                    amount=Decimal("100.00"),
                    bonus=Decimal("10.00"),
                    paid=True,
                ),
                Sale(
                    employee_id=bob.employee_id,
                    region="eu",
                    channel="api",
                    amount=Decimal("250.00"),
                    bonus=None,
                    paid=True,
                ),
                Sale(
                    employee_id=carol.employee_id,
                    region="eu",
                    channel="web",
                    amount=Decimal("50.00"),
                    bonus=Decimal("5.00"),
                    paid=False,
                ),
                Sale(
                    employee_id=carol.employee_id,
                    region="us",
                    channel="web",
                    amount=Decimal("300.00"),
                    bonus=Decimal("30.00"),
                    paid=True,
                ),
            ],
        )
    )

    # 1. Self-join via typed `Table.alias("mgr")` (checked by JoinLint!)
    mgr = Employee.alias("mgr")
    q_self = (
        pg.select(Employee)
        .join(mgr, kind="left", on=(Employee.manager_id, mgr.employee_id))
        .columns(Employee.name, mgr.name)
        .order_by(Employee.employee_id.asc())
        .tag("sql.employee_managers")
    )
    assert await pg_db.all(q_self) == [
        ("Alice", None),
        ("Bob", "Alice"),
        ("Carol", "Alice"),
    ]

    # 2. Aggregates + FILTER (WHERE ...) + ROLLUP + GROUPING + HAVING
    total_paid = pg.sum(Sale.amount).filter(Sale.paid == True).alias("paid_total")  # noqa: E712
    q_rollup = (
        pg.select(Sale)
        .columns(
            Sale.region,
            pg.grouping(Sale.region).alias("is_grand_total"),
            pg.count().alias("cnt"),
            total_paid,
        )
        .group_by(pg.rollup(Sale.region))
        .having(pg.count() >= 1)
        .order_by(pg.col_ref("is_grand_total").asc(), Sale.region.asc(nulls_last=True))
        .tag("sql.sales_rollup")
    )
    rollup_rows = await pg_db.all(q_rollup)
    assert rollup_rows == [
        ("eu", 0, 3, Decimal("350.00")),
        ("us", 0, 1, Decimal("300.00")),
        (None, 1, 4, Decimal("650.00")),
    ]

    # 3. Window functions + `.qualify(...)` (deterministic PG subquery rewrite!)
    rn = (
        pg.row_number()
        .over(partition_by=[Sale.region], order_by=[Sale.amount.desc(), Sale.sale_id.asc()])
        .alias("rn")
    )
    running = (
        pg.sum(Sale.amount)
        .over(
            partition_by=[Sale.region],
            order_by=[Sale.amount.desc(), Sale.sale_id.asc()],
            frame="ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW",
        )
        .alias("running_total")
    )
    q_top1 = (
        pg.select(Sale)
        .columns(Sale.region, Sale.amount, rn, running)
        .qualify(rn == 1)
        .order_by(Sale.region.asc())
        .tag("sql.top_sale_per_region")
    )
    assert await pg_db.all(q_top1) == [
        ("eu", Decimal("250.00"), 1, Decimal("250.00")),
        ("us", Decimal("300.00"), 1, Decimal("300.00")),
    ]

    # 4. Row-value tuple keyset pagination: single constant SQL shape, zero OFFSET cliff!
    page1 = await pg_db.all(
        pg.select(Sale).order_by(Sale.region.asc(), Sale.sale_id.asc()).limit(2)
    )
    assert len(page1) == 2
    cursor = (page1[-1].region, page1[-1].sale_id)
    q_keyset = (
        pg.select(Sale)
        .where(pg.tuple_(Sale.region, Sale.sale_id) > cursor)
        .order_by(Sale.region.asc(), Sale.sale_id.asc())
        .limit(2)
        .tag("sql.sales_keyset_page")
    )
    page2 = await pg_db.all(q_keyset)
    assert len(page2) == 2
    assert [s.sale_id for s in page1] + [s.sale_id for s in page2] == sorted(
        [s.sale_id for s in (*page1, *page2)]
    )

    # 5. Row locking: FOR UPDATE SKIP LOCKED across two concurrent transactions!
    q_lock = (
        pg.select(Sale)
        .where(Sale.paid == True)  # noqa: E712
        .order_by(Sale.sale_id.asc())
        .limit(1)
        .for_update(skip_locked=True)
        .tag("sql.claim_sale")
    )
    async with pg_db.transaction() as tx1:
        first_claimed = await tx1.one(q_lock)
        async with pg_db.transaction() as tx2:
            second_claimed = await tx2.one(q_lock)
        assert second_claimed.sale_id != first_claimed.sale_id

    # 6. PG 19 `IGNORE NULLS` capability-gating (fails cleanly on PG 18, runs live on PG 19!)
    last_bonus = (
        pg.lag(Sale.bonus, ignore_nulls=True)
        .over(partition_by=[Sale.region], order_by=[Sale.sale_id.asc()])
        .alias("prev_nonnull_bonus")
    )
    q_pg19 = (
        pg.select(Sale)
        .columns(Sale.sale_id, last_bonus)
        .where(Sale.region == "eu")
        .order_by(Sale.sale_id.asc())
        .tag("sql.pg19_ignore_nulls")
    )
    compiled_19 = pg_db.compile(q_pg19)
    assert compiled_19.requires_pg19 is True
    assert "IGNORE NULLS" in compiled_19.sql
    if not pg_db.is_pg19:
        with pytest.raises(RuntimeError, match="PostgreSQL 19"):
            await pg_db.all(q_pg19)
    else:
        rows_19 = await pg_db.all(q_pg19)
        assert [b for _, b in rows_19] == [None, Decimal("10.00"), Decimal("10.00")]

    if pg_info.major_version == 18:
        plan_self = await pg_db.explain(q_self, disable_seqscan=True)
        plan_top1 = await pg_db.explain(q_top1, disable_seqscan=True)
        plan_lock = await pg_db.explain(q_lock, disable_seqscan=True)
        readme_md, schema_svg = render_scenario_readme(
            title="Advanced SQL: Aliases, ROLLUP, Windows (`QUALIFY`), Keyset & `FOR UPDATE`",
            overview=(
                "100%-PostgreSQL analytical & transactional query primitives: typed "
                "`Table.alias(...)` self-joins with `JoinLint`, `GROUP BY ROLLUP`/`CUBE` + "
                "`FILTER (WHERE ...)`, window functions with `.qualify(...)` subquery wrapping "
                "and PG 19 `IGNORE NULLS` capability gating, row-value tuple keyset pagination "
                "`(a, b) > ($1, $2)`, and `FOR UPDATE SKIP LOCKED` concurrency."
            ),
            tables=[Employee, Sale],
            records=[
                SpecRecord(
                    test_name="employee_managers_self_join",
                    sql=plan_self.sql,
                    rtts=1,
                    plan_summary=plan_self.summary(),
                ),
                SpecRecord(
                    test_name="top_sale_per_region_qualify",
                    sql=plan_top1.sql,
                    rtts=1,
                    plan_summary=plan_top1.summary(),
                ),
                SpecRecord(
                    test_name="claim_sale_skip_locked",
                    sql=plan_lock.sql,
                    rtts=1,
                    plan_summary=plan_lock.summary(),
                ),
            ],
            test_file="test_analytics.py",
        )
        write_or_check_readme(
            Path(__file__).with_name("README.md"),
            readme_md,
            svg_content=schema_svg,
            update=bool(request.config.getoption("--update-readmes")),
            check=bool(request.config.getoption("--check-readmes")),
        )


async def test_extended_aggregates_windows_expressions_and_row_locks(pg_db: TestDB) -> None:
    await pg_db.create_all(Employee, Sale)
    alice = await pg_db.one(
        pg.insert(Employee).values(Employee(name="Alice", department="eng")).returning(Employee)
    )
    await pg_db.execute(
        pg.insert_many(
            Sale,
            [
                Sale(
                    employee_id=alice.employee_id,
                    region="eu",
                    channel="web",
                    amount=Decimal("100.00"),
                    bonus=Decimal("10.00"),
                    paid=True,
                ),
                Sale(
                    employee_id=alice.employee_id,
                    region="eu",
                    channel="api",
                    amount=Decimal("200.00"),
                    bonus=None,
                    paid=True,
                ),
                Sale(
                    employee_id=alice.employee_id,
                    region="us",
                    channel="web",
                    amount=Decimal("300.00"),
                    bonus=Decimal("30.00"),
                    paid=False,
                ),
            ],
        )
    )

    # Aggregates: count(col, distinct), avg, min, max, cast(col), cast(expr), cast(lit)
    agg_row = await pg_db.one(
        pg.select(Sale).columns(
            pg.count(Sale.bonus, distinct=True).alias("distinct_bonuses"),
            pg.avg(Sale.amount).alias("avg_amt"),
            pg.min(Sale.amount).alias("min_amt"),
            pg.max(Sale.amount).alias("max_amt"),
            pg.cast(pg.max(Sale.amount), "text").alias("max_txt"),
            pg.cast(42, "text").alias("lit_txt"),
        )
    )
    assert agg_row[0] == 2
    assert agg_row[1] == Decimal("200.0000000000000000")
    assert agg_row[2] == Decimal("100.00")
    assert agg_row[3] == Decimal("300.00")
    assert agg_row[4] == "300.00"
    assert agg_row[5] == "42"

    # Plain GROUP BY Col and Expr, plus pg.cast(Col, ...) and cube(Expr)
    plain_grp = await pg_db.all(
        pg.select(Sale)
        .columns(Sale.region, pg.count().alias("n"))
        .group_by(Sale.region, pg.cast(Sale.paid, "text"))
    )
    assert len(plain_grp) == 2

    cube_expr_rows = await pg_db.all(
        pg.select(Sale)
        .columns(pg.cast(Sale.region, "text").alias("r"), pg.count().alias("n"))
        .group_by(pg.cube(pg.cast(Sale.region, "text")))
    )
    assert len(cube_expr_rows) == 3

    # CUBE and GROUPING SETS
    cube_rows = await pg_db.all(
        pg.select(Sale)
        .columns(Sale.region, Sale.channel, pg.count().alias("n"))
        .group_by(pg.cube(Sale.region, Sale.channel))
    )
    assert len(cube_rows) == 8

    gset_rows = await pg_db.all(
        pg.select(Sale)
        .columns(Sale.region, Sale.channel, pg.count().alias("n"))
        .group_by(pg.grouping_sets((Sale.region,), (Sale.channel,), ()))
    )
    assert len(gset_rows) == 5

    # Window functions: rank, dense_rank, lag(offset, default), lead(offset, default),
    # first_value, last_value, plus Expr ordering (.desc())
    part = [Sale.region]
    ord_amt = [Sale.amount.asc()]
    win_rows = await pg_db.all(
        pg.select(Sale)
        .columns(
            Sale.amount,
            pg.rank().over(partition_by=part, order_by=ord_amt).alias("rk"),
            pg.dense_rank().over(partition_by=part, order_by=ord_amt).alias("drk"),
            pg.lag(Sale.amount, offset=1, default=Decimal("0.00"))
            .over(partition_by=part, order_by=ord_amt)
            .alias("prev"),
            pg.lead(Sale.amount, offset=1, default=Decimal("0.00"))
            .over(partition_by=part, order_by=ord_amt)
            .alias("nxt"),
            pg.first_value(Sale.amount).over(partition_by=part, order_by=ord_amt).alias("fv"),
            pg.last_value(Sale.amount).over(partition_by=part, order_by=ord_amt).alias("lv"),
        )
        .where(Sale.region == "eu")
        .order_by(pg.col_ref("rk").desc())
    )
    assert [(r[0], r[1], r[2], r[3], r[4], r[5]) for r in win_rows] == [
        (Decimal("200.00"), 2, 2, Decimal("100.00"), Decimal("0.00"), Decimal("100.00")),
        (Decimal("100.00"), 1, 1, Decimal("0.00"), Decimal("200.00"), Decimal("100.00")),
    ]

    # Column & Expr operators: |, ~, !=, <, <=, is_null, is_not_null, is_distinct_from,
    # is_not_distinct_from, ilike, like, not_like, cast
    filtered = await pg_db.all(
        pg.select(Sale)
        .where(
            ((Sale.amount <= Decimal("200.00")) & (Sale.region != "ap")) | (~(Sale.paid == True))  # noqa: E712
        )
        .where(Sale.region.ilike("EU") | Sale.channel.ilike("WEB"))
        .order_by(Sale.amount.asc())
    )
    assert len(filtered) == 3

    non_null_bonuses = await pg_db.all(
        pg.select(Sale).where(Sale.bonus.is_not_null()).order_by(Sale.amount.asc())
    )
    assert len(non_null_bonuses) == 2

    # Expr-level operators & scalar literals across all inferred PG types
    amt_txt = Sale.amount.cast("text")
    expr_rows = await pg_db.all(
        pg.select(Sale)
        .where(
            amt_txt.like("%00%")
            & amt_txt.not_like("999%")
            & amt_txt.ilike("%00.00")
            & (Sale.bonus.cast("numeric").is_distinct_from(Decimal("10.00")))
            & (Sale.region.cast("text") != "ap")
            & (Sale.amount.cast("numeric") <= Decimal("300.00"))
            & (Sale.amount.cast("numeric") < Decimal("301.00"))
            & (Sale.amount.cast("numeric").is_not_null())
        )
        .order_by(Sale.amount.asc())
    )
    assert len(expr_rows) == 2

    null_check = await pg_db.all(
        pg.select(Sale).where(
            Sale.bonus.cast("numeric").is_null()
            | Sale.bonus.cast("numeric").is_not_distinct_from(Decimal("30.00"))
        )
    )
    assert len(null_check) == 2

    sample_uuid = UUID("12345678-1234-5678-1234-567812345678")
    sample_dt = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    lit_row = await pg_db.one(
        pg.select_expr(
            pg.lit(True),
            pg.lit(7),
            pg.lit(3.5),
            pg.lit(Decimal("9.99")),
            pg.lit(sample_uuid),
            pg.lit(sample_dt),
            pg.lit(b"\xde\xad"),
        )
    )
    assert lit_row == (True, 7, 3.5, Decimal("9.99"), sample_uuid, sample_dt, b"\xde\xad")

    # Column-to-column & column-to-expr comparisons, plus column-to-column UPDATE SET
    same_col = await pg_db.all(
        pg.select(Sale).where(
            (Sale.amount == Sale.amount)
            & (Sale.amount >= Sale.bonus.cast("numeric"))
            & (Sale.amount.cast("numeric") == Sale.amount)
            & (Sale.amount.cast("numeric") == Sale.amount.cast("numeric"))
        )
    )
    assert len(same_col) == 2

    # Row-level locking modes: FOR NO KEY UPDATE, FOR SHARE, FOR KEY SHARE
    async with pg_db.transaction() as tx:
        r1 = await tx.all(pg.select(Sale).for_no_key_update(skip_locked=True).limit(1))
        r2 = await tx.all(pg.select(Sale).for_share(nowait=True).limit(1))
        r3 = await tx.all(pg.select(Sale).for_key_share().limit(1))
        assert len(r1) == len(r2) == len(r3) == 1
        await tx.execute(
            pg.update(Sale).set(bonus=Sale.amount).where(Sale.sale_id == r1[0].sale_id)
        )
