import asyncio

import pytest

import pgdorm as pg
from pgdorm.testing import PgContainerInfo, TestDB
from tests.integration.runtime.wire.schema import Account


@pytest.mark.integration
async def test_expanded_sqlstate_exceptions_and_pipeline_error_context(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    await pg_db.create_all(Account)
    await pg_db.insert(Account(code="LOCK-1", balance=100))

    # 1. Pipeline error carries stmt_index, op_tag, and SQL text
    async def _run_dup_pipeline() -> None:
        async with pg_db.transaction() as tx, tx.pipeline() as pipe:
            pipe.add(
                pg.insert(Account).values(Account(code="PIPE-OK", balance=10)).tag("test.pipe_ok")
            )
            pipe.add(
                pg.insert(Account).values(Account(code="LOCK-1", balance=20)).tag("test.pipe_dup")
            )

    with pytest.raises(pg.UniqueViolationError) as dup_exc:
        await _run_dup_pipeline()
    err = dup_exc.value
    assert err.sqlstate == "23505"
    expected_idx = 3 if pg_db.pool_mode == "transaction" else 2
    assert err.stmt_index == expected_idx
    assert err.op_tag == "test.pipe_dup"
    assert err.sql is not None
    assert "INSERT INTO" in err.sql
    assert "op:test.pipe_dup" in str(err)

    # 2. ReadOnlyTransactionError (25006) on read-only transaction attempting write
    with pytest.raises(pg.ReadOnlyTransactionError) as ro_exc:
        async with pg_db.transaction(read_only=True) as ro_tx:
            await ro_tx._rust.execute_compiled(
                ro_tx._compile(pg.insert(Account).values(Account(code="RO-FAIL", balance=1)))
            )
    assert ro_exc.value.sqlstate == "25006"

    # 3. LockNotAvailableError (55P03) via FOR UPDATE NOWAIT
    pool2 = await pg.Pool.connect(
        pg_info.dsn, max_size=2, search_path=pg_db.schema, pool_mode=pg_info.pool_mode
    )
    try:
        async with pg_db.transaction() as holder:
            _ = await holder.one(pg.select(Account).where(Account.code == "LOCK-1").for_update())
            with pytest.raises(pg.LockNotAvailableError) as lock_exc:
                async with pool2.transaction() as contender:
                    await contender.one(
                        pg.select(Account).where(Account.code == "LOCK-1").for_update(nowait=True)
                    )
            assert lock_exc.value.sqlstate == "55P03"

        # 4. QueryCanceledError (57014) via statement_timeout
        with pytest.raises(pg.QueryCanceledError) as cancel_exc:
            await pool2.one(pg.select_expr(pg.func("pg_sleep", 2.0)).timeout(0.05))
        assert cancel_exc.value.sqlstate == "57014"
    finally:
        await pool2.close()


@pytest.mark.integration
async def test_tx_on_commit_callbacks_savepoints_and_rollback(pg_db: TestDB) -> None:
    await pg_db.create_all(Account)
    events: list[str] = []

    async def _async_hook() -> None:
        await asyncio.sleep(0)
        events.append("async_outer")

    # 1. Outer commit runs sync + async callbacks FIFO; rolled-back savepoint discards inner
    async with pg_db.transaction() as tx:
        await tx.insert(Account(code="CB-1", balance=10))
        tx.on_commit(lambda: events.append("sync_outer"))

        async def _abort_sp() -> None:
            async with tx.savepoint():
                tx.on_commit(lambda: events.append("discarded_inner"))
                raise RuntimeError("abort_sp")

        with pytest.raises(RuntimeError, match="abort_sp"):
            await _abort_sp()
        tx.on_commit(_async_hook)
        assert events == []

    assert events == ["sync_outer", "async_outer"]

    # 2. Outer rollback discards all callbacks
    events.clear()

    async def _abort_tx() -> None:
        async with pg_db.transaction() as tx:
            await tx.insert(Account(code="CB-2", balance=20))
            tx.on_commit(lambda: events.append("should_not_run"))
            raise RuntimeError("abort_tx")

    with pytest.raises(RuntimeError, match="abort_tx"):
        await _abort_tx()
    assert events == []

    # 3. Fused tx.pipeline(commit=True) also fires on_commit callbacks cleanly
    async with pg_db.transaction() as tx:
        tx.on_commit(lambda: events.append("fused_commit"))
        async with tx.pipeline(commit=True) as pipe:
            pipe.add(pg.insert(Account).values(Account(code="CB-3", balance=30)))
    assert events == ["fused_commit"]


@pytest.mark.integration
@pytest.mark.pool_mode("direct")
async def test_pool_max_waiting_max_queries_drain_and_prepare_threshold(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    await pg_db.create_all(Account)
    await pg_db.insert(Account(code="RES-1", balance=50))

    # 1. max_waiting=0 sheds load immediately when the single permit is held
    shed_pool = await pg.Pool.connect(
        pg_info.dsn,
        max_size=1,
        max_waiting=0,
        search_path=pg_db.schema,
        pool_mode=pg.enums.PoolMode.DIRECT,
    )
    try:
        async with shed_pool.transaction() as tx:
            _ = await tx.all(pg.select(Account))
            with pytest.raises(pg.TooManyRequestsError):
                await shed_pool.all(pg.select(Account))
    finally:
        await shed_pool.close()

    # 2. max_queries=2 retires connections after 2 queries + drain() retires idle conns
    cap_pool = await pg.Pool.connect(
        pg_info.dsn,
        max_size=1,
        max_queries=2,
        prepare_threshold=2,
        search_path=pg_db.schema,
        pool_mode=pg.enums.PoolMode.DIRECT,
    )
    try:
        async with cap_pool.trace() as tr1:
            _ = await cap_pool.all(pg.select(Account).where(Account.code == "RES-1"))
        # First execution under prepare_threshold=2 runs unnamed (prepared_hit=False)
        assert tr1.statements[0].prepared_hit is False

        async with cap_pool.trace() as tr2:
            _ = await cap_pool.all(pg.select(Account).where(Account.code == "RES-1"))
        # Second execution prepares and hits max_queries=2, closing the connection on return
        assert tr2.statements[0].prepared_hit is False
        assert cap_pool.stats().connections_closed >= 1

        # Fresh connection opened, then drain() closes it immediately
        _ = await cap_pool.all(pg.select(Account))
        before_drain = cap_pool.stats().connections_closed
        cap_pool.drain()
        assert cap_pool.stats().connections_closed > before_drain
    finally:
        await cap_pool.close()


@pytest.mark.integration
@pytest.mark.pool_mode("direct")
async def test_simulate_scale_and_oid_drift_and_n_plus_1(pg_db: TestDB) -> None:
    await pg_db.create_all(Account)
    await pg_db.insert_many([Account(code=f"S-{i}", balance=i) for i in range(3)])

    # 1. PG 18 pg_restore_relation_stats via pool.simulate_scale()
    await pg_db.simulate_scale(Account, relpages=1, reltuples=100_000.0)
    plan = await pg_db.explain(
        pg.select(Account).where(Account.code == "S-1"),
        disable_seqscan=False,
    )
    from pgdorm.migrate import snapshot_from_tables

    acc_uq = (
        snapshot_from_tables(Account, schema=pg_db.schema)
        .tables["account"]
        .unique_constraints[0]
        .name
    )
    plan.assert_uses_index(acc_uq)

    # 2. Live Trace N+1 detection catches 3 sequential point queries
    async with pg_db.trace() as tr:
        for i in range(3):
            _ = await pg_db.one(pg.select(Account).where(Account.code == f"S-{i}"))
    with pytest.raises(AssertionError, match="Detected N\\+1"):
        tr.assert_no_n_plus_1(threshold=3)

    # 3. SK3 OID drift check catches out-of-band column type change clearly
    from pgdorm.migrate import AlterColumnType, apply_ddl

    await apply_ddl(
        pg_db,
        AlterColumnType(table="account", column="balance", new_type="text"),
    )
    with pytest.raises(ValueError, match='Schema drift hydrating column "balance"'):
        await pg_db.all(pg.select(Account))


@pytest.mark.integration
async def test_postgres_error_structured_diagnostics(pg_db: TestDB) -> None:
    await pg_db.create_all(Account)
    await pg_db.one(pg.insert(Account).values(Account(code="dup")).returning(Account.account_id))
    with pytest.raises(pg.UniqueViolationError) as exc_info:
        await pg_db.one(
            pg.insert(Account).values(Account(code="dup")).returning(Account.account_id)
        )
    err = exc_info.value
    assert err.sqlstate == "23505"
    assert err.detail is not None
    assert "dup" in err.detail
    assert err.schema_name == pg_db.schema
    assert err.table_name == "account"
    from pgdorm.migrate import snapshot_from_tables

    acc_uq = (
        snapshot_from_tables(Account, schema=pg_db.schema)
        .tables["account"]
        .unique_constraints[0]
        .name
    )
    assert err.constraint_name == acc_uq
    assert err.hint is None
    assert err.column_name is None
