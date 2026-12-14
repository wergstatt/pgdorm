# Structural SQL AST branch coverage: WHERE/CASE/JOIN/DML probes, trace safety, and report merge.

import asyncio
import os

import pgdorm as pg
from _seed import seed_lisbon_dorm
from pgdorm.testing import (
    ProxyStats,
    SqlBranch,
    SqlBranchKind,
    SqlCallsite,
    SqlCoverageProxy,
    SqlCoverageRecorder,
    SqlCoverageReport,
    SqlQueryCoverage,
    inspect_coverage,
    sql_coverage,
)
from schema import ACT2_TABLES, DATABASE_URL, Dormitory, Guest, Room, Species

SCHEMA = "ex_sql_branch_coverage"


async def prove_where_and_case_branches(pool: pg.Pool) -> SqlCoverageReport:
    # Measure WHERE, CASE, COALESCE, NULLIF, and LEFT JOIN branches without altering pool.trace().
    tier = pg.case(
        (Guest.peanut_points >= 50, pg.lit("vip")),
        else_=pg.lit("standard"),
    )
    guest_summary = (
        pg.select(Guest)
        .columns(
            Guest.guest_id,
            tier,
            pg.coalesce(Guest.phone, pg.lit("no-phone")),
            pg.nullif(Guest.country, pg.lit("PT")),
        )
        .where((Guest.country == "PT") | (Guest.peanut_points >= 0))
        .order_by(Guest.guest_id.asc())
        .tag("desk.guest_branch_summary")
    )
    room_coverage_q = (
        pg.select(Dormitory)
        .left_join(Room)
        .columns(Dormitory.code, Room.number)
        .order_by(Dormitory.dormitory_id.asc())
    )

    with sql_coverage() as cov:
        assert isinstance(cov, SqlCoverageRecorder)
        async with pool.trace() as tr:
            rows = await pool.all(guest_summary)
        assert tr.rtts == 1
        assert tr.statement_count == 1
        await pool.all(room_coverage_q)

    report = cov.report()
    first_query: SqlQueryCoverage = report.queries[0]
    first_branch: SqlBranch = first_query.branches[0]
    first_callsite: SqlCallsite = first_query.callsites[0]
    kinds = {b.kind for q in report.queries for b in q.branches}
    assert SqlBranchKind.CASE_ARM in kinds
    assert SqlBranchKind.JOIN_MATCH in kinds
    assert first_branch.branch_id
    assert first_callsite.function == "prove_where_and_case_branches"
    print(
        f"read queries={len(report.queries)}, rows={len(rows)}, "
        f"rtts={tr.rtts}, probe_errors={len(report.probe_error_queries)}"
    )
    # => read queries=2, rows=3, rtts=1, probe_errors=0
    return report


async def prove_dml_upsert_and_read_pool(pool: pg.Pool) -> SqlCoverageReport:
    # Probe UPDATE (0-row + matched), ON CONFLICT (inserted + conflicted), and ReadPool in 1 RTT.
    ro = pool.read_only()
    with sql_coverage() as cov:
        async with pool.trace() as tr, pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
            h_hit = pipe.add(
                pg.update(Guest)
                .set(peanut_points=Guest.peanut_points + 10)
                .where(Guest.email == "jumbo@savanna.org")
                .returning(Guest.guest_id)
            )
            h_miss = pipe.add(
                pg.update(Guest)
                .set(peanut_points=Guest.peanut_points + 10)
                .where(Guest.email == "nobody@savanna.org")
                .returning(Guest.guest_id)
            )
        assert tr.rtts == 1
        assert len(h_hit.all()) == 1
        assert h_miss.all() == []

        upsert_batch = [
            Guest(
                email="jumbo@savanna.org",
                first_name="Jumbo",
                last_name="Kalahari",
                species_type_id=Species.SAVANNA,
                country="KE",
                peanut_points=75,
            ),
            Guest(
                email="nala@okavango.org",
                first_name="Nala",
                last_name="Delta",
                species_type_id=Species.SAVANNA,
                country="BW",
                peanut_points=10,
            ),
        ]
        await pool.all(
            pg.insert_many(Guest, upsert_batch)
            .on_conflict_do_update(Guest.email, by_name=True)
            .returning(Guest.email)
        )
        await ro.one(pg.select(Guest).where(Guest.email == "nala@okavango.org"))

    report = cov.report()
    dml_kinds = {b.kind for q in report.queries for b in q.covered_branches}
    assert SqlBranchKind.DML_MATCH in dml_kinds
    assert SqlBranchKind.ON_CONFLICT_OUTCOME in dml_kinds
    print(f"dml+read covered={report.covered_branches}/{report.total_branches} in {tr.rtts} RTT")
    # => dml+read covered=8/8 in 1 RTT
    return report


async def merge_and_enforce_reports(
    read_report: SqlCoverageReport,
    write_report: SqlCoverageReport,
) -> None:
    # Merge reports across suites, round-trip JSON, and enforce a minimum SQL branch floor.
    combined = read_report.merge(write_report)
    roundtripped = SqlCoverageReport.from_json(combined.to_json())
    assert roundtripped.covered_branches == combined.covered_branches
    assert roundtripped.total_branches == combined.total_branches
    summary = combined.format_term(show_missing=True)
    assert "TOTAL:" in summary
    combined.assert_min_coverage(50.0)
    lines = summary.splitlines()
    misses = [ln.strip().split(" (", 1)[0] for ln in lines if "MISS " in ln]
    for line in (lines[0], *misses, lines[-1].rsplit(" (", 1)[0]):
        print(line)
    # => pgdorm SQL Branch Coverage
    # => MISS where_clause:filtered_out — country = $1 OR peanut_points >= $2
    # => MISS where_predicate:true — country = $1
    # => MISS where_predicate:unknown — country = $1
    # => MISS where_predicate:false — peanut_points >= $1
    # => MISS case_arm:when[0] — peanut_points >= $1
    # => MISS coalesce_arg:arg[0] — phone
    # => MISS nullif_outcome:equal — nullif(country, $1)
    # => MISS join_match:unmatched — LEFT JOIN room
    # => TOTAL: 15/23 branches (65.2%) across 5 queries


def inspect_static_coverage() -> None:
    # Statically inspect verifiable and acknowledged unprobeable queries without PostgreSQL.
    verifiable = pg.inspect_coverage(pg.select(Guest).where(Guest.peanut_points >= 50))
    assert verifiable.is_probeable is True
    assert verifiable.probe_sql is not None
    unprobeable = inspect_coverage(
        pg.select_expr(pg.func("uuidv7")).allow_unprobeable(reason="volatile uuidv7 generation")
    )
    assert unprobeable.is_probeable is False
    assert unprobeable.unprobeable_ack_reason == "volatile uuidv7 generation"
    print(
        f"inspect branches={len(verifiable.branches)} "
        f"reason={unprobeable.unprobeable_reason} "
        f"ack={unprobeable.unprobeable_ack_reason!r}"
    )
    # => inspect branches=2 reason=volatile_function:uuidv7 ack='volatile uuidv7 generation'


async def probe_via_wire_proxy() -> None:
    # Measure SQL AST branch coverage across the PG v3 wire via SqlCoverageProxy.
    upstream_dsn = os.environ.get("DATABASE_URL", DATABASE_URL)
    async with SqlCoverageProxy(upstream_dsn) as proxy:
        async with await pg.Pool.connect(proxy.dsn, max_size=2) as proxied:
            rows = await proxied.all(pg.select(Guest).where(Guest.peanut_points >= 50))
        stats: ProxyStats = proxy.stats()
        report = proxy.report()
    assert len(rows) == 1
    assert stats.queries_probed >= 1
    assert stats.probe_errors == 0
    assert report.covered_branches == report.total_branches
    print(
        f"wire proxy probed={stats.queries_probed}, "
        f"covered={report.covered_branches}/{report.total_branches}, "
        f"errors={stats.probe_errors}"
    )
    # => wire proxy probed=1, covered=2/2, errors=0


async def setup(pool: pg.Pool) -> None:
    await pool.create_all(*ACT2_TABLES)
    await seed_lisbon_dorm(pool)


async def run(pool: pg.Pool, _: None) -> None:
    read_report = await prove_where_and_case_branches(pool)
    write_report = await prove_dml_upsert_and_read_pool(pool)
    await merge_and_enforce_reports(read_report, write_report)
    inspect_static_coverage()
    await probe_via_wire_proxy()


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await setup(pool)
        await run(pool, None)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
