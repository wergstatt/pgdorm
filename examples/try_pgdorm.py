# /// script
# requires-python = ">=3.15"
# dependencies = ["pgdorm", "testcontainers[postgres]"]
# ///
"""60-second sandbox: 1-RTT pipeline, RETURNING OLD/NEW, caught SQL branch miss -> 100%, EXPLAIN."""

import asyncio
import os
from uuid import UUID

import pgdorm as pgd
from pgdorm import Col
from pgdorm.testing import PG19_IMAGE, assert_sql_cov, postgres_container, sql_coverage


class TierType(pgd.TypeTable, schema="demo"):
    STANDARD = 1
    VIP = 2


class Guest(pgd.Table, schema="demo"):
    guest_id: Col[int] = pgd.pk()
    public_id: Col[UUID] = pgd.public_id()
    email: Col[str] = pgd.col(unique=True)
    tier_type_id: Col[TierType] = pgd.col(default=TierType.STANDARD)
    points: Col[int] = pgd.col(default=0)


SCHEMA = pgd.Registry(TierType, Guest)
TIER_EXPR = pgd.case((Guest.points >= 50, pgd.lit("vip")), else_=pgd.lit("std"))


async def demo(dsn: str) -> None:
    async with await pgd.Pool.connect(dsn) as pool:
        await pool.drop_schema("demo", cascade=True)
        await pool.create_schema("demo")
        await pool.create_all(SCHEMA)

        # 1. 1-RTT transactional pipeline + PG 18 RETURNING OLD/NEW
        async with pool.trace() as tr, pool.transaction() as tx, tx.pipeline(commit=True) as p:
            h_ins = p.add(
                pgd.insert(Guest).values(Guest(email="ada@pg.dev", points=10)).returning(Guest)
            )
            h_upd = p.add(
                pgd.update(Guest)
                .set(points=Guest.points + 90, tier_type_id=TierType.VIP)
                .where(Guest.email == "ada@pg.dev")
                .returning(pgd.old(Guest.points), pgd.new(Guest.points))
            )
        assert tr.rtts == 1
        old_pts, new_pts = h_upd.one()
        print(
            f"1-RTT pipeline    : {tr.statement_count} stmts in {tr.rtts} RTT"
            f" | {h_ins.one().public_id}"
        )
        print(f"RETURNING OLD/NEW : {old_pts} -> {new_pts} points")

        # 2. Structural SQL AST Branch Coverage: Python hits 100% of lines, yet SQL misses a branch!
        tier_query = (
            pgd.select(Guest)
            .columns(Guest.email, TIER_EXPR)
            .where(Guest.points >= 0)
            .order_by(Guest.email.asc())
        )
        with sql_coverage() as cov_before:
            rows_before = await pool.all(tier_query)
        rep_before = cov_before.report()
        misses = [
            ln.strip().split(" (", 1)[0]
            for ln in rep_before.format_term(show_missing=True).splitlines()
            if "MISS " in ln
        ]
        print(
            f"\nSQL coverage (1 VIP fixture)  : "
            f"{rep_before.covered_branches}/{rep_before.total_branches}"
            f" ({rep_before.coverage_pct:.0f}%) | rows={rows_before}"
        )
        for line in misses:
            print(f"  {line}")

        # Add a standard-tier guest + negative-points row so every CASE & WHERE branch actually runs
        await pool.execute(
            pgd.insert_many(
                Guest,
                [
                    Guest(email="ben@pg.dev", points=15),
                    Guest(email="hold@pg.dev", points=-5),
                ],
            )
        )
        with sql_coverage() as cov_after:
            rows_after = await pool.all(tier_query)
        rep_after = cov_after.report()
        assert_sql_cov(rep_after, fail_under=100.0)
        print(
            f"SQL coverage (full fixtures)  : "
            f"{rep_after.covered_branches}/{rep_after.total_branches}"
            f" ({rep_after.coverage_pct:.0f}%) | rows={rows_after}"
        )

        # 3. Live EXPLAIN proof that PostgreSQL uses the unique index
        plan = await pool.explain(
            pgd.select(Guest).where(Guest.email == "ada@pg.dev"),
            pgd.ExplainOptions(disable_seqscan=True),
        )
        plan.assert_no_seq_scan()
        print(f"\nEXPLAIN index proof: {plan.summary()}")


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
