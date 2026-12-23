import asyncio
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest

import pgdorm as pg
from pgdorm.runtime import ExplainOptions, TxOptions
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
    assert err.stmt_index == 1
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
        with pytest.raises(RuntimeError, match="already committed"):
            async with tx.savepoint():
                pass  # pragma: no cover
    assert events == ["fused_commit"]

    # 5. SERIALIZABLE READ ONLY DEFERRABLE succeeds end-to-end on PostgreSQL
    async with dorm_db.transaction(
        TxOptions(
            isolation=pg.enums.IsolationLevel.SERIALIZABLE,
            deferrable=True,
        ),
        read_only=True,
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
        pool_mode=pg.enums.PoolMode.DIRECT,
        config=pg.PoolConfig(max_waiting=0),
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
        pool_mode=pg.enums.PoolMode.DIRECT,
        config=pg.PoolConfig(max_queries=2, prepare_threshold=2),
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

    # 3. stmt_cache_capacity=2 bounds per-connection LRU prepared statements and evicts cleanly
    lru_pool = await pg.Pool.connect(
        dorm_db.dsn,
        max_size=1,
        pool_mode=pg.enums.PoolMode.DIRECT,
        config=pg.PoolConfig(stmt_cache_capacity=2),
    )
    try:
        q1 = pg.select(Region).where(Region.code == "RES-1")
        q2 = pg.select(Region).where(Region.name == "Resilience")
        q3 = pg.select(Region).where(Region.region_id > 0)
        _ = await lru_pool.all(q1)
        _ = await lru_pool.all(q2)
        async with lru_pool.trace() as tr_hit:
            _ = await lru_pool.all(q1)
        assert tr_hit.statements[0].prepared_hit is True
        # Third distinct shape evicts LRU (q2), keeping q1 warm
        before_stats = lru_pool.stats()
        _ = await lru_pool.all(q3)
        async with lru_pool.trace() as tr_evicted:
            _ = await lru_pool.all(q2)
        assert tr_evicted.statements[0].prepared_hit is False
        after_stats = lru_pool.stats()
        assert after_stats.wall_us_total >= before_stats.wall_us_total
        assert after_stats.wall_us_total > 0
        assert after_stats.rtts_total >= before_stats.rtts_total + 2

        # 4. Typed TxOptions timeouts fuse into BEGIN + set_config in 0 extra RTTs
        async with (
            lru_pool.trace() as tr_tx,
            lru_pool.transaction(
                pg.TxOptions(
                    statement_timeout=timedelta(seconds=10),
                    lock_timeout=timedelta(seconds=2),
                    idle_in_transaction_session_timeout=timedelta(seconds=5),
                )
            ) as tx,
        ):
            row = await tx.one(
                pg.select_expr(
                    pg.func("current_setting", "statement_timeout"),
                    pg.func("current_setting", "lock_timeout"),
                    pg.func("current_setting", "idle_in_transaction_session_timeout"),
                )
            )
        assert row == ("10s", "2s", "5s")
        # 1 RTT for fused BEGIN+set_config+SELECT, 1 RTT for COMMIT
        assert tr_tx.rtts == 2
    finally:
        await lru_pool.close()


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
        ExplainOptions(disable_seqscan=False),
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


@pytest.mark.integration
async def test_advisory_xact_locks_64bit_shared_try_and_validation(
    dorm_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    pool2 = await pg.Pool.connect(dorm_db.dsn, max_size=2, pool_mode=pg_info.pool_mode)
    try:
        # 1. String key uses 64-bit hashtextextended(key, 0) and blocks exclusive contention
        async with dorm_db.trace() as tr, dorm_db.transaction() as tx1:
            await tx1.advisory_xact_lock("dorm:billing:invoice-42")
            async with pool2.transaction() as tx2:
                assert await tx2.try_advisory_xact_lock("dorm:billing:invoice-42") is False
                assert (
                    await tx2.try_advisory_xact_lock("dorm:billing:invoice-42", shared=True)
                    is False
                )
        assert any("hashtextextended" in s.sql for s in tr.statements)

        # 2. Shared locks allow concurrent shared readers but reject exclusive contender
        async with dorm_db.transaction() as tx1:
            await tx1.advisory_xact_lock(9_000_000_000_001, shared=True)
            async with pool2.transaction() as tx2:
                assert await tx2.try_advisory_xact_lock(9_000_000_000_001, shared=True) is True
                assert await tx2.try_advisory_xact_lock(9_000_000_000_001) is False

        # 3. 32-bit (int, int) pair keys work cleanly and contend across transactions
        async with dorm_db.transaction() as tx1:
            assert await tx1.try_advisory_xact_lock((101, 202)) is True
            async with pool2.transaction() as tx2:
                assert await tx2.try_advisory_xact_lock((101, 202)) is False
                assert await tx2.try_advisory_xact_lock((101, 203)) is True

        # 4. Out-of-range and invalid key types raise cleanly
        async with dorm_db.transaction() as tx:
            for bad_int in (1 << 63, -(1 << 63) - 1):
                with pytest.raises(ValueError, match="64-bit signed BIGINT"):
                    await tx.advisory_xact_lock(bad_int)
            for bad_pair in ((1 << 31, 0), (0, -(1 << 31) - 1)):
                with pytest.raises(ValueError, match="32-bit signed INTEGER"):
                    await tx.try_advisory_xact_lock(bad_pair)
            for bad_key in (True, False, (True, 1), (1, False), (1,), 1.5):
                with pytest.raises(TypeError, match="Advisory lock key must be"):
                    await tx.advisory_xact_lock(bad_key)  # ty: ignore[invalid-argument-type]
    finally:
        await pool2.close()


@pytest.mark.integration
async def test_binary_range_array_oids_and_cold_1rtt_custom_result_formats(
    dorm_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    sep = "&" if "?" in dorm_db.dsn else "?"
    dsn = f"{dorm_db.dsn}{sep}keepalives=1&keepalives_idle=30&load_balance_hosts=random"
    fresh = await pg.Pool.connect(
        dsn,
        max_size=2,
        pool_mode=pg_info.pool_mode,
    )
    try:
        # 1. Cold 1-RTT binary decode for NUMRANGE, TSRANGE, MACADDR[], MACADDR8[], OID[]
        oid_q = pg.select_expr(
            pg.cast(pg.lit("[1.25,9.50)"), "numrange", returns=pg.Range[Decimal]),
            pg.cast(
                pg.lit("[2026-05-01 10:00:00,2026-05-01 12:00:00)"),
                "tsrange",
                returns=pg.Range[datetime],
            ),
            pg.cast(
                pg.lit("{08:00:2b:01:02:03,aa:bb:cc:dd:ee:ff}"), "macaddr[]", returns=list[str]
            ),
            pg.cast(pg.lit("{08:00:2b:01:02:03:04:05}"), "macaddr8[]", returns=list[str]),
            pg.cast(pg.lit("{25,26}"), "oid[]", returns=list[int]),
        )
        async with fresh.trace() as tr:
            num_r, ts_r, macs, mac8s, oids = await fresh.one(oid_q)
        assert tr.rtts == 1
        assert num_r == pg.Range(
            lower=Decimal("1.25"), upper=Decimal("9.50"), lower_inc=True, upper_inc=False
        )
        assert ts_r == pg.Range(
            lower=datetime(2026, 5, 1, 10, 0, 0),
            upper=datetime(2026, 5, 1, 12, 0, 0),
            lower_inc=True,
            upper_inc=False,
        )
        assert macs == ["08:00:2b:01:02:03", "aa:bb:cc:dd:ee:ff"]
        assert mac8s == ["08:00:2b:01:02:03:04:05"]
        assert oids == [25, 26]

        # 2. Cold fused-COMMIT custom-type query runs in 1 RTT without binary decode errors
        custom_q = pg.select_expr(
            pg.lit(7),
            pg.cast(pg.lit("int4"), "custom:regtype", returns=str),
        )
        async with fresh.trace() as tr2, fresh.transaction() as tx, tx.pipeline(commit=True) as p:
            h = p.add(custom_q)
        assert tr2.rtts == 1
        assert h.one() == (7, "integer")
    finally:
        await fresh.close()
