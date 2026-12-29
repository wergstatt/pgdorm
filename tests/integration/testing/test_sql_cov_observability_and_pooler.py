"""Savepoint isolation, error fidelity, PgBouncer/ReadPool safety, and trace invariance."""

import json
from typing import Any

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm import typing as pgt
from pgdorm.query import StageOptions
from pgdorm.testing import TestDB, sql_coverage
from schema.core import StageRegionDepth
from tests.integration.testing._isolation_helpers import (
    _guest,
    _query_by_tag,
    _RecordingHook,
)
from tests.test_support.dorm import (
    Guest,
    Region,
    Species,
    StageGuestFeed,
)
from tests.test_support.factories import create_dorm_schema
from tests.test_support.pg_catalog import PgDatabase

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=19")]


@pytest.mark.pool_mode("direct")
@pytest.mark.parametrize("prepared_statements", [True, False], ids=["prep", "unnamed"])
async def test_observability_invariance_direct_mode(
    dorm_db: TestDB,
    prepared_statements: bool,
) -> None:
    await dorm_db.insert(_guest("obs-1@savanna.org", points=60))

    sel = (
        pgd.select(Guest)
        .columns(
            Guest.guest_id,
            pgd.case((Guest.peanut_points >= 50, pgd.lit("vip")), else_=pgd.lit("std")),
        )
        .where(Guest.email == "obs-1@savanna.org")
        .tag("safety.obs_sel")
    )
    upd = (
        pgd.update(Guest)
        .set(peanut_points=Guest.peanut_points + 1)
        .where(Guest.email == "obs-1@savanna.org")
        .returning(Guest.guest_id)
        .tag("safety.obs_upd")
    )

    base = await _capture_direct_observability(
        dorm_db.dsn, sel, upd, prepared_statements=prepared_statements, with_cov=False
    )
    probed = await _capture_direct_observability(
        dorm_db.dsn, sel, upd, prepared_statements=prepared_statements, with_cov=True
    )
    assert probed == base
    assert all("_pgdorm_cov" not in sql for sql in probed["sqls"])
    assert all("_pgdorm_cov" not in sql for sql in probed["hook_sqls"])


async def _capture_direct_observability(
    dsn: str,
    sel: pgt.Select[Any],
    upd: pgt.Executable[object],
    *,
    prepared_statements: bool,
    with_cov: bool,
) -> dict[str, Any]:
    hook = _RecordingHook()
    pool = await pgd.Pool.connect(
        dsn,
        max_size=1,
        pool_mode=pgd.enums.PoolMode.DIRECT,
        prepared_statements=prepared_statements,
        telemetry=hook,
    )
    try:
        before = pool.stats()
        if with_cov:
            with sql_coverage():
                tr = await _run_obs_queries(pool, sel, upd)
        else:
            tr = await _run_obs_queries(pool, sel, upd)
        after = pool.stats()
        return {
            "rtts": tr.rtts,
            "stmt_count": tr.statement_count,
            "sqls": [s.sql for s in tr.statements],
            "tags": [s.op_tag for s in tr.statements],
            "prep_hits": [s.prepared_hit for s in tr.statements],
            "hook_events": len(hook.events),
            "hook_syncs": [e.sync_count for e in hook.events],
            "hook_sqls": [s.sql for e in hook.events for s in e.statements],
            "stats_delta": (
                after.rtts_total - before.rtts_total,
                after.queries_executed - before.queries_executed,
                after.prepared_hits - before.prepared_hits,
                after.prepared_misses - before.prepared_misses,
                after.errors_total - before.errors_total,
            ),
        }
    finally:
        await pool.close()


async def _run_obs_queries(
    pool: pgd.Pool,
    sel: pgt.Select[Any],
    upd: pgt.Executable[object],
) -> pgt.Trace:
    async with pool.trace() as tr:
        await pool.all(sel)
        await pool.all(sel)
        async with pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
            pipe.add(upd)
            pipe.add(sel)
        # Also verify pool.stream() and tx.stream() keep trace/stats identical.
        _ = [b async for b in pool.stream(sel, batch_size=1)]
        async with pool.transaction() as tx:
            _ = [b async for b in tx.stream(sel, batch_size=1)]
    return tr


async def test_observability_invariance_transaction_pool_mode_with_search_path(
    dorm_db: TestDB,
) -> None:
    await dorm_db.insert(Region(code="OBS-TX", name="Obs Tx Region"))
    q = pgd.select(Region).where(Region.code == "OBS-TX").tag("safety.obs_tx_sel")

    async def _run(with_cov: bool) -> tuple[int, int, int, int]:
        hook = _RecordingHook()
        pool = await pgd.Pool.connect(
            dorm_db.dsn,
            max_size=1,
            search_path="core",
            pool_mode=pgd.enums.PoolMode.TRANSACTION,
            telemetry=hook,
        )
        try:
            before = pool.stats()
            if with_cov:
                with sql_coverage():
                    async with pool.trace() as tr:
                        assert (await pool.one(q)).code == "OBS-TX"
            else:
                async with pool.trace() as tr:
                    assert (await pool.one(q)).code == "OBS-TX"
            after = pool.stats()
            hook_stmts = sum(len(e.statements) for e in hook.events)
            return (
                tr.rtts,
                tr.statement_count,
                hook_stmts,
                after.queries_executed - before.queries_executed,
            )
        finally:
            await pool.close()

    assert await _run(with_cov=True) == await _run(with_cov=False)


@pytest.mark.pool_mode("direct")
async def test_observability_invariance_with_statement_timeout(
    dorm_db: TestDB,
) -> None:
    await dorm_db.insert(Region(code="OBS-TO", name="Timeout Region"))
    q = pgd.select(Region).where(Region.code == "OBS-TO").timeout(5.0).tag("safety.obs_timeout")

    async def _run(with_cov: bool) -> tuple[int, int, int]:
        pool = await pgd.Pool.connect(dorm_db.dsn, max_size=1, pool_mode=pgd.enums.PoolMode.DIRECT)
        try:
            before = pool.stats()
            if with_cov:
                with sql_coverage():
                    async with pool.trace() as tr:
                        assert (await pool.one(q)).code == "OBS-TO"
            else:
                async with pool.trace() as tr:
                    assert (await pool.one(q)).code == "OBS-TO"
            after = pool.stats()
            return (tr.rtts, tr.statement_count, after.queries_executed - before.queries_executed)
        finally:
            await pool.close()

    assert await _run(with_cov=True) == await _run(with_cov=False)

    # Probe savepoint disables statement_timeout locally for the shadow probe and rolls back
    # to restore the caller's exact transaction statement_timeout without leaking 0.
    with sql_coverage() as cov:
        async with dorm_db.transaction(
            pgd.TxOptions(local_settings={"statement_timeout": "40ms"})
        ) as tx:
            assert (
                await tx.one(pgd.select(Region).where(Region.code == "OBS-TO"))
            ).code == "OBS-TO"
            st = await tx.scalar(
                pgd.select_expr(pgd.func("current_setting", "statement_timeout", returns=str))
            )
            assert st == "40ms"
    assert cov.report().probe_error_queries == ()


async def test_pg_stat_statements_o1_shapes_under_sql_coverage(
    pg_db: TestDB,
) -> None:
    await create_dorm_schema(pg_db)
    (current_dbid,) = await pg_db.one(
        pgd.select(PgDatabase)
        .columns(PgDatabase.oid)
        .where(PgDatabase.datname == pgd.func("current_database"))
    )

    with sql_coverage() as cov:
        for batch_idx, size in enumerate((1, 5, 10)):
            batch = [
                _guest(f"stat-b{batch_idx}-{i}@savanna.org", points=i * 10) for i in range(size)
            ]
            await pg_db.all(
                pgd.insert_many(Guest, batch)
                .on_conflict_do_update(Guest.email, by_name=True)
                .returning(Guest.guest_id)
                .tag("safety.pgss_upsert")
            )

        for i in range(8):
            await pg_db.all(
                pgd.select(Guest)
                .where(Guest.email == f"stat-b2-{i}@savanna.org")
                .tag("safety.pgss_sel")
            )

        for size in (1, 3, 10):
            emails = [f"stat-b2-{i}@savanna.org" for i in range(size)]
            await pg_db.all(
                pgd.select(Guest).where(Guest.email.in_any(emails)).tag("safety.pgss_in_any")
            )

        for i in range(5):
            await pg_db.execute(
                pgd.update(Guest)
                .set(peanut_points=Guest.peanut_points + i)
                .where(Guest.email == f"stat-b2-{i}@savanna.org")
                .tag("safety.pgss_upd")
            )

    assert cov.report().probe_error_queries == ()

    # Inspect pg_stat_statements via typed SRF + row_to_json (ZERO local pg.Table).
    raw_rows = await pg_db.all(
        pgd.select_expr(pgd.func("row_to_json", pgd.func("pg_stat_statements", pgd.lit(True))))
    )
    entries: list[dict[str, Any]] = []
    for (raw_item,) in raw_rows:
        parsed = json.loads(raw_item) if isinstance(raw_item, str) else raw_item
        if isinstance(parsed, dict):
            entries.append(parsed)
    db_entries = [e for e in entries if str(e.get("dbid")) == str(current_dbid)]

    for tag, min_calls in (
        ("/* op:safety.pgss_sel */", 8),
        ("/* op:safety.pgss_in_any */", 3),
        ("/* op:safety.pgss_upd */", 5),
        ("/* op:safety.pgss_upsert */", 3),
    ):
        matched = [
            e
            for e in db_entries
            if tag in str(e.get("query", ""))
            and "pg_stat_statements" not in str(e.get("query", ""))
        ]
        assert len(matched) == 1, f"Expected O(1) user shape for {tag}, got {matched}"
        assert matched[0]["calls"] >= min_calls

    probe_entries = [
        e
        for e in db_entries
        if ("_cov" in str(e.get("query", "")) or "bool_or(" in str(e.get("query", "")))
        and "pg_stat_statements" not in str(e.get("query", ""))
        and "SAVEPOINT" not in str(e.get("query", ""))
    ]
    assert 1 <= len(probe_entries) <= 5, (
        f"Expected O(1) probe shapes (<= 5 across 4 distinct shapes), got {len(probe_entries)}: "
        f"{[e.get('query') for e in probe_entries]}"
    )


# ---------------------------------------------------------------------------
# Vector 5: PgBouncer / PoolMode.TRANSACTION staging + stale plan (0A000) recovery
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("prepared_statements", [True, False], ids=["prep", "unnamed"])
async def test_transaction_pool_mode_staging_merge_under_sql_coverage(
    dorm_db: TestDB,
    prepared_statements: bool,
) -> None:
    pool = await pgd.Pool.connect(
        dorm_db.dsn,
        max_size=2,
        pool_mode=pgd.enums.PoolMode.TRANSACTION,
        prepared_statements=prepared_statements,
    )
    try:
        merge_stmt = (
            pgd.merge(Guest)
            .using(StageGuestFeed)
            .on(Guest.email)
            .when_matched_update(peanut_points=StageGuestFeed.peanut_points)
            .when_not_matched_insert(
                email=StageGuestFeed.email,
                first_name=StageGuestFeed.first_name,
                last_name=StageGuestFeed.last_name,
                species_type_id=StageGuestFeed.species_type_id,
                peanut_points=StageGuestFeed.peanut_points,
            )
            .returning(pgd.fn.merge_action(), Guest.email, Guest.peanut_points)
            .tag("safety.tx_mode_merge")
        )
        with sql_coverage() as cov:
            async with (
                pool.trace() as tr1,
                pool.transaction() as tx,
                tx.pipeline(commit=True) as pipe,
            ):
                pipe.stage(
                    StageGuestFeed,
                    [
                        StageGuestFeed(
                            email="txm@savanna.org",
                            first_name="Tx",
                            last_name="Merge",
                            species_type_id=Species.SAVANNA,
                            peanut_points=10,
                        )
                    ],
                    StageOptions(analyze=False),
                )
                h1 = pipe.add(merge_stmt)
            assert tr1.rtts == 1
            assert h1.all() == [("INSERT", "txm@savanna.org", 10)]

            async with (
                pool.trace() as tr2,
                pool.transaction() as tx,
                tx.pipeline(commit=True) as pipe,
            ):
                pipe.stage(
                    StageGuestFeed,
                    [
                        StageGuestFeed(
                            email="txm@savanna.org",
                            first_name="Tx",
                            last_name="Merge",
                            species_type_id=Species.SAVANNA,
                            peanut_points=25,
                        )
                    ],
                    StageOptions(analyze=False),
                )
                h2 = pipe.add(merge_stmt)
            assert tr2.rtts == 1
            assert h2.all() == [("UPDATE", "txm@savanna.org", 25)]

        report = cov.report()
        assert report.probe_error_queries == ()
        q = _query_by_tag(report, "safety.tx_mode_merge")
        assert q.covered_count == q.total_count
    finally:
        await pool.close()


@pytest.mark.pool_mode("transaction")
async def test_transaction_pool_mode_stale_plan_0a000_recovery_under_sql_coverage(
    pg_db: TestDB,
) -> None:
    await pg_db.create_all(Region)
    await pg_db.insert(Region(code="SP-COV", name="Original"))

    pool = await pgd.Pool.connect(
        pg_db.dsn,
        max_size=1,
        search_path="core",
        pool_mode=pgd.enums.PoolMode.TRANSACTION,
        prepared_statements=True,
    )
    try:
        query = pgd.select(Region).where(Region.code == "SP-COV").tag("safety.stale_plan")
        with sql_coverage() as cov:
            assert (await pool.one(query)).name == "Original"

            await pgdm.apply_ddl(
                pg_db,
                pgdm.AlterColumnType(table="region", column="name", new_type="varchar(120)"),
                schema="core",
            )

            # Under real PgBouncer 1.21+, exec_probed_on_guard must recover from 0A000 via
            # unnamed fallback just like unprobed exec_batch_on_guard.
            assert (await pool.one(query)).name == "Original"

        assert cov.report().probe_error_queries == ()
    finally:
        await pool.close()


async def test_iterate_keyed_and_try_advisory_xact_lock_attribution(pg_db: TestDB) -> None:
    await pg_db.create_all(Region)
    root = await pg_db.one(
        pgd.insert(Region).values(Region(code="R-ROOT", name="Root")).returning(Region)
    )
    await pg_db.one(
        pgd.insert(Region)
        .values(Region(code="R-CHILD", name="Child", parent_region_id=root.region_id))
        .returning(Region)
    )

    def make_step(state: type[StageRegionDepth]) -> pgt.InsertFromSelect[StageRegionDepth]:
        return (
            pgd.insert(state)
            .from_select(
                pgd.select(state)
                .join(Region, on=Region.parent_region_id == state.region_id)
                .columns(Region.region_id, state.depth + pgd.lit(1))
            )
            .on_conflict_do_update(
                state.region_id,
                depth=pgd.excluded(state.depth),
                where=pgd.excluded(state.depth) < state.depth,
            )
            .tag("keyed.step")
        )

    seed_stmt = (
        pgd.select(Region)
        .where(Region.parent_region_id.is_null())
        .columns(Region.region_id, pgd.lit(0))
        .tag("keyed.seed")
    )

    with sql_coverage() as cov:
        async with pg_db.transaction() as tx:
            locked = await tx.try_advisory_xact_lock("cov-lock")
            assert locked is True

            res1 = await tx.iterate_keyed(StageRegionDepth, seed=seed_stmt, step=make_step)
            assert res1.row_count == 2
            # Re-seeding triggers internal reset_stmt which must stay hidden from user callsites.
            res2 = await tx.iterate_keyed(StageRegionDepth, seed=seed_stmt, step=make_step)
            assert res2.row_count == 2

    report = cov.report()
    assert report.probe_error_queries == ()
    assert report.unprobeable_queries == ()
    # Only the user's seed and step queries appear (no reset, count, or advisory lock leaks).
    assert len(report.queries) == 2
    assert any(q.op_tag == "keyed.step" for q in report.queries)
    assert any("parent_region_id IS NULL" in q.sql for q in report.queries)
    assert all("DELETE FROM" not in q.sql and "count(*)" not in q.sql for q in report.queries)
    for q in report.queries:
        assert q.callsites
        assert all("_keyed.py" not in cs.file for cs in q.callsites)
        assert all(
            cs.function == "test_iterate_keyed_and_try_advisory_xact_lock_attribution"
            for cs in q.callsites
        )
