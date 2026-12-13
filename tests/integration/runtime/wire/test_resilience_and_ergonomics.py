import asyncio
from datetime import date

import pytest

import pgdorm as pg
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.dorm import Dormitory, Region


@pytest.mark.integration
async def test_expanded_sqlstate_exceptions_and_pipeline_error_context(
    dorm_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    await dorm_db.insert(Region(code="LOCK-1", name="Locked"))

    # 1. Pipeline error carries stmt_index, op_tag, and SQL text
    async def _run_dup_pipeline() -> None:
        async with dorm_db.transaction() as tx, tx.pipeline() as pipe:
            pipe.add(
                pg.insert(Region).values(Region(code="PIPE-OK", name="Ok")).tag("test.pipe_ok")
            )
            pipe.add(
                pg.insert(Region).values(Region(code="LOCK-1", name="Dup")).tag("test.pipe_dup")
            )

    with pytest.raises(pg.UniqueViolationError) as dup_exc:
        await _run_dup_pipeline()
    err = dup_exc.value
    assert err.sqlstate == "23505"
    assert err.stmt_index == 2
    assert err.op_tag == "test.pipe_dup"
    assert err.sql is not None
    assert "INSERT INTO" in err.sql
    assert "op:test.pipe_dup" in str(err)

    # 2. ReadOnlyTransactionError (25006) on read-only transaction attempting write
    with pytest.raises(pg.ReadOnlyTransactionError) as ro_exc:
        async with dorm_db.transaction(read_only=True) as ro_tx:
            await ro_tx._rust.execute_compiled(
                ro_tx._compile(pg.insert(Region).values(Region(code="RO-FAIL", name="Fail")))
            )
    assert ro_exc.value.sqlstate == "25006"

    # 3. LockNotAvailableError (55P03) via FOR UPDATE NOWAIT
    pool2 = await pg.Pool.connect(dorm_db.dsn, max_size=2, pool_mode=pg_info.pool_mode)
    try:
        async with dorm_db.transaction() as holder:
            _ = await holder.one(pg.select(Region).where(Region.code == "LOCK-1").for_update())
            with pytest.raises(pg.LockNotAvailableError) as lock_exc:
                async with pool2.transaction() as contender:
                    await contender.one(
                        pg.select(Region).where(Region.code == "LOCK-1").for_update(nowait=True)
                    )
            assert lock_exc.value.sqlstate == "55P03"

        # 4. QueryCanceledError (57014) via statement_timeout
        with pytest.raises(pg.QueryCanceledError) as cancel_exc:
            await pool2.one(pg.select_expr(pg.func("pg_sleep", 2.0)).timeout(0.05))
        assert cancel_exc.value.sqlstate == "57014"
    finally:
        await pool2.close()


@pytest.mark.integration
async def test_tx_on_commit_callbacks_savepoints_and_rollback(dorm_db: TestDB) -> None:
    events: list[str] = []

    async def _async_hook() -> None:
        await asyncio.sleep(0)
        events.append("async_outer")

    # 1. Outer commit runs sync + async callbacks FIFO; rolled-back savepoint discards inner
    async with dorm_db.transaction() as tx:
        await tx.insert(Region(code="CB-1", name="One"))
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
        async with dorm_db.transaction() as tx:
            await tx.insert(Region(code="CB-2", name="Two"))
            tx.on_commit(lambda: events.append("should_not_run"))
            raise RuntimeError("abort_tx")

    with pytest.raises(RuntimeError, match="abort_tx"):
        await _abort_tx()
    assert events == []

    # 3. Fused tx.pipeline(commit=True) also fires on_commit callbacks cleanly
    async with dorm_db.transaction() as tx:
        tx.on_commit(lambda: events.append("fused_commit"))
        async with tx.pipeline(commit=True) as pipe:
            pipe.add(pg.insert(Region).values(Region(code="CB-3", name="Three")))
        # 4. Fail-closed after pipeline(commit=True): on_commit, queries, pipelines, savepoints fail
        with pytest.raises(RuntimeError, match="already committed"):
            tx.on_commit(lambda: events.append("late_cb"))
        with pytest.raises(RuntimeError, match="already committed"):
            await tx.all(pg.select(Region))
        with pytest.raises(RuntimeError, match="already committed"):
            await tx.execute(pg.insert(Region).values(Region(code="CB-4", name="Four")))
        with pytest.raises(RuntimeError, match="already committed"):
            await tx.get(Region, 1)
        with pytest.raises(RuntimeError, match="already committed"):
            await tx.insert_many([])
        with pytest.raises(RuntimeError, match="already committed"):
            async with tx.pipeline():
                pass  # pragma: no cover
        with pytest.raises(RuntimeError, match="already finished"):
            async with tx.savepoint():
                pass  # pragma: no cover
    assert events == ["fused_commit"]

    # 5. SERIALIZABLE READ ONLY DEFERRABLE succeeds end-to-end on PostgreSQL
    async with dorm_db.transaction(
        isolation=pg.enums.IsolationLevel.SERIALIZABLE,
        read_only=True,
        deferrable=True,
    ) as ro_tx:
        rows = await ro_tx.all(pg.select(Region))
        assert len(rows) >= 2


@pytest.mark.integration
@pytest.mark.pool_mode("direct")
async def test_pool_max_waiting_max_queries_drain_and_prepare_threshold(
    dorm_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    await dorm_db.insert(Region(code="RES-1", name="Resilience"))

    # 1. max_waiting=0 sheds load immediately when the single permit is held
    shed_pool = await pg.Pool.connect(
        dorm_db.dsn,
        max_size=1,
        max_waiting=0,
        pool_mode=pg.enums.PoolMode.DIRECT,
    )
    try:
        async with shed_pool.transaction() as tx:
            _ = await tx.all(pg.select(Region))
            with pytest.raises(pg.TooManyRequestsError):
                await shed_pool.all(pg.select(Region))
    finally:
        await shed_pool.close()

    # 2. max_queries=2 retires connections after 2 queries + drain() retires idle conns
    cap_pool = await pg.Pool.connect(
        dorm_db.dsn,
        max_size=1,
        max_queries=2,
        prepare_threshold=2,
        pool_mode=pg.enums.PoolMode.DIRECT,
    )
    try:
        async with cap_pool.trace() as tr1:
            _ = await cap_pool.all(pg.select(Region).where(Region.code == "RES-1"))
        # First execution under prepare_threshold=2 runs unnamed (prepared_hit=False)
        assert tr1.statements[0].prepared_hit is False

        async with cap_pool.trace() as tr2:
            _ = await cap_pool.all(pg.select(Region).where(Region.code == "RES-1"))
        # Second execution prepares and hits max_queries=2, closing the connection on return
        assert tr2.statements[0].prepared_hit is False
        assert cap_pool.stats().connections_closed >= 1

        # Fresh connection opened, then drain() closes it immediately
        _ = await cap_pool.all(pg.select(Region))
        before_drain = cap_pool.stats().connections_closed
        cap_pool.drain()
        assert cap_pool.stats().connections_closed > before_drain
    finally:
        await cap_pool.close()


@pytest.mark.integration
@pytest.mark.pool_mode("direct")
async def test_simulate_scale_and_oid_drift_and_n_plus_1(pg_db: TestDB) -> None:
    await pg_db.create_all(Region, Dormitory)
    await pg_db.insert_many(
        [
            Dormitory(
                code=f"S-{i}",
                name=f"Scale {i}",
                city="Berlin",
                country="DE",
                timezone="Europe/Berlin",
                opened_on=date(2025, 1, 1),
            )
            for i in range(3)
        ]
    )

    # 1. PG 18 pg_restore_relation_stats via pool.simulate_scale()
    await pg_db.simulate_scale(Dormitory, relpages=1, reltuples=100_000.0)
    plan = await pg_db.explain(
        pg.select(Dormitory).where(Dormitory.code == "S-1"),
        disable_seqscan=False,
    )
    from pgdorm.migrate import snapshot_from_tables

    dorm_uq = (
        snapshot_from_tables(Dormitory, schema="core")
        .tables["dormitory"]
        .unique_constraints[0]
        .name
    )
    plan.assert_uses_index(dorm_uq)

    # 2. Live Trace N+1 detection catches 3 sequential point queries
    async with pg_db.trace() as tr:
        for i in range(3):
            _ = await pg_db.one(pg.select(Dormitory).where(Dormitory.code == f"S-{i}"))
    with pytest.raises(AssertionError, match="Detected N\\+1"):
        tr.assert_no_n_plus_1(threshold=3)

    # 3. SK3 OID drift check catches out-of-band column type change clearly
    from pgdorm.migrate import AlterColumnType, apply_ddl

    await apply_ddl(
        pg_db,
        AlterColumnType(table="dormitory", column="city_tax", new_type="text"),
        schema="core",
    )
    with pytest.raises(ValueError, match='Schema drift hydrating column "city_tax"'):
        await pg_db.all(pg.select(Dormitory))


@pytest.mark.integration
async def test_postgres_error_structured_diagnostics(dorm_db: TestDB) -> None:
    await dorm_db.one(
        pg.insert(Region).values(Region(code="dup", name="Dup")).returning(Region.region_id)
    )
    with pytest.raises(pg.UniqueViolationError) as exc_info:
        await dorm_db.one(
            pg.insert(Region).values(Region(code="dup", name="Dup")).returning(Region.region_id)
        )
    err = exc_info.value
    assert err.sqlstate == "23505"
    assert err.detail is not None
    assert "dup" in err.detail
    assert err.schema_name == "core"
    assert err.table_name == "region"
    from pgdorm.migrate import snapshot_from_tables

    reg_uq = snapshot_from_tables(Region, schema="core").tables["region"].unique_constraints[0].name
    assert err.constraint_name == reg_uq
    assert err.hint is None
    assert err.column_name is None
