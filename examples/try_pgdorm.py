# /// script
# requires-python = ">=3.15"
# dependencies = ["pgdorm", "testcontainers[postgres]"]
# ///
"""60-second sandbox: 1-RTT pipeline, RETURNING OLD/NEW, SQL coverage & EXPLAIN."""

import asyncio
import os
from uuid import UUID

import pgdorm as pg
from pgdorm import Col
from pgdorm.testing import PG19_IMAGE, assert_sql_cov, postgres_container, sql_coverage


class TierType(pg.TypeTable, schema="demo"):
    STANDARD = 1
    VIP = 2


class Guest(pg.Table, schema="demo"):
    guest_id: Col[int] = pg.pk()
    public_id: Col[UUID] = pg.public_id()
    email: Col[str] = pg.col(unique=True)
    tier_type_id: Col[TierType] = pg.col(default=TierType.STANDARD)
    points: Col[int] = pg.col(default=0)


SCHEMA = pg.Registry(TierType, Guest)


async def demo(dsn: str) -> None:
    async with await pg.Pool.connect(dsn) as pool:
        await pool.drop_schema("demo", cascade=True)
        await pool.create_schema("demo")
        await pool.create_all(SCHEMA)

        # 1-RTT transactional pipeline + PG 18 RETURNING OLD/NEW + live SQL branch coverage
        with sql_coverage() as cov:
            async with pool.trace() as tr, pool.transaction() as tx, tx.pipeline(commit=True) as p:
                h_ins = p.add(
                    pg.insert(Guest).values(Guest(email="ada@pg.dev", points=10)).returning(Guest)
                )
                h_upd = p.add(
                    pg.update(Guest)
                    .set(points=Guest.points + 90, tier_type_id=TierType.VIP)
                    .where(Guest.email == "ada@pg.dev")
                    .returning(pg.old(Guest.points), pg.new(Guest.points))
                )
                tier_expr = pg.case((Guest.points >= 50, pg.lit("vip")), else_=pg.lit("std"))
                h_sel = p.add(
                    pg.select(Guest)
                    .columns(Guest.email, tier_expr)
                    .where(Guest.email.in_any(["ada@pg.dev", "ghost@pg.dev"]))
                )
        assert tr.rtts == 1
        old_pts, new_pts = h_upd.one()
        report = cov.report()
        assert_sql_cov(report, fail_under=50.0)
        plan = await pool.explain(
            pg.select(Guest).where(Guest.email == "ada@pg.dev"),
            pg.ExplainOptions(disable_seqscan=True),
        )
        plan.assert_no_seq_scan()

        print(
            f"1-RTT pipeline: {tr.statement_count} stmts in {tr.rtts} RTT | {h_ins.one().public_id}"
        )
        print(f"RETURNING OLD/NEW: {old_pts} -> {new_pts} | rows={h_sel.all()}")
        print(f"SQL AST branch coverage: {report.covered_branches}/{report.total_branches}")
        print(f"EXPLAIN index proof: {plan.summary()}")


def main() -> None:
    if dsn := os.environ.get("DATABASE_URL"):
        asyncio.run(demo(dsn))
        return
    with postgres_container(image=PG19_IMAGE) as pg_ctr:
        host, port = pg_ctr.get_container_host_ip(), pg_ctr.get_exposed_port(5432)
        asyncio.run(
            demo(f"postgresql://{pg_ctr.username}:{pg_ctr.password}@{host}:{port}/{pg_ctr.dbname}")
        )


if __name__ == "__main__":
    main()
