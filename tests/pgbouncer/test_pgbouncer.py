import asyncio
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
from tests.pgbouncer.schema import LedgerEntry, LedgerStageDelete, LedgerStageDrop


async def test_transaction_pool_mode_guards_and_drop_staging(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    request: pytest.FixtureRequest,
) -> None:
    await pg_db.create_all(LedgerEntry)

    pool = await pg.Pool.connect(
        pg_info.dsn,
        max_size=2,
        search_path=pg_db.schema,
        pool_mode="transaction",
    )
    try:
        assert pool.pool_mode == "transaction"
        assert pool.prepared_statements is True

        # ON COMMIT DELETE ROWS relies on cross-tx session state -> fails loudly!
        with pytest.raises(ValueError, match="on_commit='drop'"):
            async with pool.transaction() as tx:
                await tx.stage(
                    LedgerStageDelete,
                    [LedgerStageDelete(tenant_id="t1", code="BAD", amount=1)],
                )

        with pytest.raises(ValueError, match="on_commit='drop'"):
            async with pool.transaction() as tx, tx.pipeline() as pipe:
                pipe.stage(
                    LedgerStageDelete,
                    [LedgerStageDelete(tenant_id="t1", code="BAD", amount=1)],
                )

        merge_stmt = (
            pg.merge(LedgerEntry)
            .using(LedgerStageDrop)
            .on(LedgerEntry.code)
            .when_matched_update(amount=LedgerStageDrop.amount)
            .when_not_matched_insert(
                tenant_id=LedgerStageDrop.tenant_id,
                code=LedgerStageDrop.code,
                amount=LedgerStageDrop.amount,
            )
            .returning(pg.merge_action(), LedgerEntry.code, LedgerEntry.amount)
            .tag("pgbouncer.merge_drop_stage")
        )

        # ON COMMIT DROP staging + MERGE runs cleanly in 1 RTT across consecutive txns
        async with (
            pool.trace() as tr1,
            pool.transaction() as tx,
            tx.pipeline(commit=True) as pipe,
        ):
            pipe.stage(
                LedgerStageDrop,
                [
                    LedgerStageDrop(tenant_id="acme", code="L-1", amount=100),
                    LedgerStageDrop(tenant_id="acme", code="L-2", amount=200),
                ],
                analyze=False,
            )
            h1 = pipe.add(merge_stmt)
        assert tr1.rtts == 1
        assert h1.all() == [("INSERT", "L-1", 100), ("INSERT", "L-2", 200)]

        async with (
            pool.trace() as tr2,
            pool.transaction() as tx,
            tx.pipeline(commit=True) as pipe,
        ):
            pipe.stage(
                LedgerStageDrop,
                [LedgerStageDrop(tenant_id="acme", code="L-1", amount=150)],
                analyze=False,
            )
            h2 = pipe.add(merge_stmt)
        assert tr2.rtts == 1
        assert h2.all() == [("UPDATE", "L-1", 150)]

        q_select = (
            pg.select(LedgerEntry).where(LedgerEntry.code == "L-1").tag("pgbouncer.select_by_code")
        )
        assert (await pool.one(q_select)).amount == 150

        if pg_info.major_version == 18:
            plan_select = await pool.explain(q_select, disable_seqscan=True)
            plan_select.assert_uses_index("ledger_entry_code_key")
            readme_md, schema_svg = render_scenario_readme(
                title="PgBouncer Transaction Pooling & Unnamed-Statement Mode",
                overview=(
                    "Transaction-pooler safety (`pool_mode='transaction'`): omits startup "
                    "`options` (08P01), rejects cross-transaction `on_commit='delete_rows'` "
                    "staging tables loudly, executes `on_commit='drop'` staging + `MERGE` "
                    "and RLS `set_config(..., true)` in 1 RTT, and supports "
                    "`prepared_statements=False` for `max_prepared_statements = 0` proxies."
                ),
                tables=[LedgerEntry, LedgerStageDrop],
                records=[
                    SpecRecord(
                        test_name="select_by_code",
                        sql=plan_select.sql,
                        rtts=1,
                        plan_summary=plan_select.summary(),
                    ),
                ],
                test_file="test_pgbouncer.py",
            )
            write_or_check_readme(
                Path(__file__).with_name("README.md"),
                readme_md,
                svg_content=schema_svg,
                update=bool(request.config.getoption("--update-readmes")),
                check=bool(request.config.getoption("--check-readmes")),
            )
    finally:
        await pool.close()


async def test_unnamed_prepared_statements_mode(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    await pg_db.create_all(LedgerEntry)

    pool = await pg.Pool.connect(
        pg_info.dsn,
        max_size=2,
        search_path=pg_db.schema,
        pool_mode="transaction",
        prepared_statements=False,
    )
    try:
        assert pool.prepared_statements is False

        # 1-RTT transaction pipeline with RLS local_settings + INSERT + COMMIT using unnamed ""
        async with (
            pool.trace() as tr_ins,
            pool.transaction(local_settings={"app.tenant_id": "t-unnamed"}) as tx,
            tx.pipeline(commit=True) as pipe,
        ):
            h = pipe.add(
                pg.insert(LedgerEntry)
                .values(LedgerEntry(tenant_id="t-unnamed", code="U-1", amount=77))
                .returning(LedgerEntry)
            )
        assert tr_ins.rtts == 1
        assert h.one().amount == 77

        # Repeated identical queries never cache named statements (`prepared_hit == False`)
        q = pg.select(LedgerEntry).where(LedgerEntry.code == "U-1")
        async with pool.trace() as tr_q:
            r1 = await pool.one(q)
            r2 = await pool.one(q)
        assert r1.amount == 77 and r2.amount == 77
        assert [s.prepared_hit for s in tr_q.statements] == [False, False]
    finally:
        await pool.close()


async def test_live_pgbouncer_multiplexing_and_rls_isolation(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    if not pg_info.pgbouncer:
        pytest.skip("Run with `--pgbouncer` to verify live PgBouncer multiplexing")

    await pg_db.create_all(LedgerEntry)

    # Client pool (max_size=8) exceeds PgBouncer DEFAULT_POOL_SIZE=4 -> forces multiplexing!
    for use_prepared in (True, False):
        pool = await pg.Pool.connect(
            pg_info.dsn,
            max_size=8,
            search_path=pg_db.schema,
            pool_mode="transaction",
            prepared_statements=use_prepared,
        )
        try:
            prefix = "prep" if use_prepared else "unnamed"

            async def worker(
                idx: int,
                *,
                active_pool: pg.Pool = pool,
                tag: str = prefix,
            ) -> tuple[str, int]:
                tenant = f"tenant-{tag}-{idx}"
                async with active_pool.transaction(local_settings={"app.tenant_id": tenant}) as tx:
                    await tx.execute(
                        pg.insert(LedgerEntry).values(
                            LedgerEntry(tenant_id=tenant, code=f"{tag}-{idx}", amount=idx)
                        )
                    )
                    [(seen_tenant, pid)] = await tx.all(
                        pg.select_expr(
                            pg.func("current_setting", pg.lit("app.tenant_id")),
                            pg.func("pg_backend_pid"),
                        )
                    )
                    assert isinstance(pid, int)
                    return str(seen_tenant), pid

            results = await asyncio.gather(*(worker(i) for i in range(12)))
            expected_tenants = [f"tenant-{prefix}-{i}" for i in range(12)]
            assert [t for t, _ in results] == expected_tenants
            distinct_pids = {pid for _, pid in results}
            # PgBouncer DEFAULT_POOL_SIZE=4 serves all 12 concurrent txns over <= 4 PG backends
            assert 1 <= len(distinct_pids) <= 4
        finally:
            await pool.close()
