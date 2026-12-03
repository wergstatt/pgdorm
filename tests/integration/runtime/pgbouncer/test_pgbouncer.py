import asyncio
import uuid

import pytest

import pgdorm as pg
from pgdorm.migrate import CreateSchema, DropSchema, apply_ddl
from pgdorm.testing import PgContainerInfo, TestDB
from tests.integration.runtime.pgbouncer.schema import (
    LedgerEntry,
    LedgerStageDelete,
    LedgerStageDrop,
    SharedCatalog,
    TenantItem,
)


async def test_transaction_pool_mode_guards_and_drop_staging(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    await pg_db.create_all(LedgerEntry)

    pool = await pg.Pool.connect(
        pg_info.dsn,
        max_size=2,
        search_path=pg_db.schema,
        pool_mode=pg.enums.PoolMode.TRANSACTION,
    )
    try:
        assert pool.pool_mode == "transaction"
        assert pool.prepared_statements is True

        # ON COMMIT DELETE ROWS relies on cross-tx session state -> fails loudly!
        with pytest.raises(ValueError, match=r"on_commit=OnCommit\.DROP"):
            async with pool.transaction() as tx:
                await tx.stage(
                    LedgerStageDelete,
                    [LedgerStageDelete(tenant_id="t1", code="BAD", amount=1)],
                )

        with pytest.raises(ValueError, match=r"on_commit=OnCommit\.DROP"):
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

        from pgdorm.migrate import snapshot_from_tables

        plan_select = await pool.explain(q_select, disable_seqscan=True)
        code_uq = (
            snapshot_from_tables(LedgerEntry, schema=pg_db.schema)
            .tables["ledger_entry"]
            .unique_constraints[0]
            .name
        )
        plan_select.assert_uses_index(code_uq)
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
        pool_mode=pg.enums.PoolMode.TRANSACTION,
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
        assert r1.amount == 77
        assert r2.amount == 77
        selects = [
            s for s in tr_q.statements if s.sql.startswith("SELECT") and "set_config" not in s.sql
        ]
        assert [s.prepared_hit for s in selects] == [False, False]
    finally:
        await pool.close()


@pytest.mark.pool_mode("transaction")
async def test_live_pgbouncer_multiplexing_and_rls_isolation(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    await pg_db.create_all(LedgerEntry)

    # Client pool (max_size=8) exceeds PgBouncer DEFAULT_POOL_SIZE=4 -> forces multiplexing!
    for use_prepared in (True, False):
        pool = await pg.Pool.connect(
            pg_info.dsn,
            max_size=8,
            search_path=pg_db.schema,
            pool_mode=pg.enums.PoolMode.TRANSACTION,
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


async def test_multi_schema_search_path_direct_and_transaction(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    pg_dsn = pg_info.dsn
    s1 = f"t_{uuid.uuid4().hex[:10]}_s1"
    s2 = f"t_{uuid.uuid4().hex[:10]}_s2"
    await apply_ddl(pg_db, CreateSchema(schema=s1), CreateSchema(schema=s2), schema=s1)
    try:
        p1 = await pg.Pool.connect(pg_dsn, search_path=s1)
        p2 = await pg.Pool.connect(pg_dsn, search_path=s2)
        try:
            await p1.create_all(TenantItem)
            await p2.create_all(SharedCatalog)
            await p1.one(
                pg.insert(TenantItem)
                .values(TenantItem(code="a1"))
                .returning(TenantItem.tenant_item_id)
            )
            await p2.one(
                pg.insert(SharedCatalog)
                .values(SharedCatalog(name="b1"))
                .returning(SharedCatalog.shared_catalog_id)
            )
        finally:
            await p1.close()
            await p2.close()

        direct_pool = await pg.Pool.connect(
            pg_dsn, search_path=[s1, s2], pool_mode=pg.enums.PoolMode.DIRECT
        )
        try:
            a_rows = await direct_pool.all(pg.select(TenantItem))
            b_rows = await direct_pool.all(pg.select(SharedCatalog))
            assert [r.code for r in a_rows] == ["a1"]
            assert [r.name for r in b_rows] == ["b1"]
        finally:
            await direct_pool.close()

        tx_pool = await pg.Pool.connect(
            pg_dsn, search_path=[s1, s2], pool_mode=pg.enums.PoolMode.TRANSACTION
        )
        try:
            async with tx_pool.transaction() as tx:
                a_rows = await tx.all(pg.select(TenantItem))
                b_rows = await tx.all(pg.select(SharedCatalog))
                assert [r.code for r in a_rows] == ["a1"]
                assert [r.name for r in b_rows] == ["b1"]
        finally:
            await tx_pool.close()
    finally:
        await apply_ddl(
            pg_db,
            DropSchema(schema=s1, if_exists=True, cascade=True),
            DropSchema(schema=s2, if_exists=True, cascade=True),
            schema=s1,
        )
