from decimal import Decimal
from pathlib import Path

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
