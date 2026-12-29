import asyncio
from datetime import datetime, timedelta
from decimal import Decimal

import pytest

import pgdorm as pgd
from pgdorm.runtime import ExplainOptions, TxOptions
from pgdorm.testing import (
    PgContainerInfo,
    TestDB,
    assert_matches,
    contains,
    create,
    ge,
    gt,
    make_factory,
    not_none,
)
from tests.test_support.dorm import Dormitory, Region


@pytest.mark.integration
async def test_expanded_sqlstate_exceptions_and_pipeline_error_context(
    dorm_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    await create(dorm_db, Region, code="LOCK-1", name="Locked")

    # 1. Pipeline error carries stmt_index, op_tag, and SQL text
    async def _run_dup_pipeline() -> None:
        async with dorm_db.transaction() as tx, tx.pipeline() as pipe:
            pipe.add(
                pgd.insert(Region).values(Region(code="PIPE-OK", name="Ok")).tag("test.pipe_ok")
            )
            pipe.add(
                pgd.insert(Region).values(Region(code="LOCK-1", name="Dup")).tag("test.pipe_dup")
            )

    with pytest.raises(pgd.errors.UniqueViolationError) as dup_exc:
        await _run_dup_pipeline()
    assert_matches(
        dup_exc.value,
        sqlstate="23505",
        stmt_index=1,
        op_tag="test.pipe_dup",
        sql=not_none() & contains("INSERT INTO"),
    )
    assert "op:test.pipe_dup" in str(dup_exc.value)

    # 2. ReadOnlyTransactionError (25006) on read-only transaction attempting write
    with pytest.raises(pgd.errors.ReadOnlyTransactionError) as ro_exc:
        async with dorm_db.transaction(read_only=True) as ro_tx:
            await ro_tx._execute_compiled(
                ro_tx._compile(pgd.insert(Region).values(Region(code="RO-FAIL", name="Fail")))
            )
    assert ro_exc.value.sqlstate == "25006"

    # 3. LockNotAvailableError (55P03) via FOR UPDATE NOWAIT
    pool2 = await pgd.Pool.connect(dorm_db.dsn, max_size=2, pool_mode=pg_info.pool_mode)
    try:
        async with dorm_db.transaction() as holder:
            _ = await holder.one(pgd.select(Region).where(Region.code == "LOCK-1").for_update())
            with pytest.raises(pgd.errors.LockNotAvailableError) as lock_exc:
                async with pool2.transaction() as contender:
                    await contender.one(
                        pgd.select(Region).where(Region.code == "LOCK-1").for_update(nowait=True)
                    )
            assert lock_exc.value.sqlstate == "55P03"

        # 4. QueryCanceledError (57014) via statement_timeout
        with pytest.raises(pgd.errors.QueryCanceledError) as cancel_exc:
            await pool2.one(pgd.select_expr(pgd.func("pg_sleep", 2.0)).timeout(0.05))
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
            pipe.add(pgd.insert(Region).values(Region(code="CB-3", name="Three")))
        # 4. Fail-closed after pipeline(commit=True): on_commit, queries, pipelines, savepoints fail
        with pytest.raises(RuntimeError, match="already committed"):
            tx.on_commit(lambda: events.append("late_cb"))
        with pytest.raises(RuntimeError, match="already committed"):
            await tx.all(pgd.select(Region))
        with pytest.raises(RuntimeError, match="already committed"):
            await tx.execute(pgd.insert(Region).values(Region(code="CB-4", name="Four")))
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
            isolation=pgd.enums.IsolationLevel.SERIALIZABLE,
            deferrable=True,
        ),
        read_only=True,
    ) as ro_tx:
        rows = await ro_tx.all(pgd.select(Region))
        assert len(rows) >= 2


@pytest.mark.integration
@pytest.mark.pool_mode("direct")
async def test_pool_max_waiting_max_queries_drain_and_prepare_threshold(
    dorm_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    await create(dorm_db, Region, code="RES-1", name="Resilience")

    # 1. max_waiting=0 sheds load immediately when the single permit is held
    shed_pool = await pgd.Pool.connect(
        dorm_db.dsn,
        max_size=1,
        pool_mode=pgd.enums.PoolMode.DIRECT,
        config=pgd.PoolConfig(max_waiting=0),
    )
    try:
        async with shed_pool.transaction() as tx:
            _ = await tx.all(pgd.select(Region))
            with pytest.raises(pgd.errors.TooManyRequestsError):
                await shed_pool.all(pgd.select(Region))
    finally:
        await shed_pool.close()

    # 2. max_queries=2 retires connections after 2 queries + drain() retires idle conns
    cap_pool = await pgd.Pool.connect(
        dorm_db.dsn,
        max_size=1,
        pool_mode=pgd.enums.PoolMode.DIRECT,
        config=pgd.PoolConfig(max_queries=2, prepare_threshold=2),
    )
    try:
        async with cap_pool.trace() as tr1:
            _ = await cap_pool.all(pgd.select(Region).where(Region.code == "RES-1"))
        # First execution under prepare_threshold=2 runs unnamed (prepared_hit=False)
        assert tr1.statements[0].prepared_hit is False

        async with cap_pool.trace() as tr2:
            _ = await cap_pool.all(pgd.select(Region).where(Region.code == "RES-1"))
        # Second execution prepares and hits max_queries=2, closing the connection on return
        assert tr2.statements[0].prepared_hit is False
        assert cap_pool.stats().connections_closed >= 1

        # Fresh connection opened, then drain() closes it immediately
        _ = await cap_pool.all(pgd.select(Region))
        before_drain = cap_pool.stats().connections_closed
        cap_pool.drain()
        assert cap_pool.stats().connections_closed > before_drain
    finally:
        await cap_pool.close()

    # 3. stmt_cache_capacity=2 bounds per-connection LRU prepared statements and evicts cleanly
    lru_pool = await pgd.Pool.connect(
        dorm_db.dsn,
        max_size=1,
        pool_mode=pgd.enums.PoolMode.DIRECT,
        config=pgd.PoolConfig(stmt_cache_capacity=2),
    )
    try:
        q1 = pgd.select(Region).where(Region.code == "RES-1")
        q2 = pgd.select(Region).where(Region.name == "Resilience")
        q3 = pgd.select(Region).where(Region.region_id > 0)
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
        assert_matches(
            lru_pool.stats(),
            wall_us_total=ge(before_stats.wall_us_total) & gt(0),
            rtts_total=ge(before_stats.rtts_total + 2),
        )

        # 4. Typed TxOptions timeouts fuse into BEGIN + set_config in 0 extra RTTs
        async with (
            lru_pool.trace() as tr_tx,
            lru_pool.transaction(
                pgd.TxOptions(
                    statement_timeout=timedelta(seconds=10),
                    lock_timeout=timedelta(seconds=2),
                    idle_in_transaction_session_timeout=timedelta(seconds=5),
                )
            ) as tx,
        ):
            row = await tx.one(
                pgd.select_expr(
                    pgd.func("current_setting", "statement_timeout"),
                    pgd.func("current_setting", "lock_timeout"),
                    pgd.func("current_setting", "idle_in_transaction_session_timeout"),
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
    await make_factory(Dormitory).create_many(pg_db, [{"code": f"S-{i}"} for i in range(3)])

    # 1. PG 18 pg_restore_relation_stats via pool.simulate_scale()
    await pg_db.simulate_scale(Dormitory, relpages=1, reltuples=100_000.0)
    plan = await pg_db.explain(
        pgd.select(Dormitory).where(Dormitory.code == "S-1"),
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
            _ = await pg_db.one(pgd.select(Dormitory).where(Dormitory.code == f"S-{i}"))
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
        await pg_db.all(pgd.select(Dormitory))


@pytest.mark.integration
async def test_postgres_error_structured_diagnostics(dorm_db: TestDB) -> None:
    await create(dorm_db, Region, code="dup", name="Dup")
    with pytest.raises(pgd.errors.UniqueViolationError) as exc_info:
        await dorm_db.one(
            pgd.insert(Region).values(Region(code="dup", name="Dup")).returning(Region.region_id)
        )
    from pgdorm.migrate import snapshot_from_tables

    reg_uq = snapshot_from_tables(Region, schema="core").tables["region"].unique_constraints[0].name
    assert_matches(
        exc_info.value,
        sqlstate="23505",
        detail=not_none() & contains("dup"),
        schema_name="core",
        table_name="region",
        constraint_name=reg_uq,
        hint=None,
        column_name=None,
    )


@pytest.mark.integration
async def test_advisory_xact_locks_64bit_shared_try_and_validation(
    dorm_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    pool2 = await pgd.Pool.connect(dorm_db.dsn, max_size=2, pool_mode=pg_info.pool_mode)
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
    fresh = await pgd.Pool.connect(
        dsn,
        max_size=2,
        pool_mode=pg_info.pool_mode,
    )
    try:
        # 1. Cold 1-RTT binary decode for NUMRANGE, TSRANGE, MACADDR[], MACADDR8[], OID[]
        oid_q = pgd.select_expr(
            pgd.cast(pgd.lit("[1.25,9.50)"), "numrange", returns=pgd.types.Range[Decimal]),
            pgd.cast(
                pgd.lit("[2026-05-01 10:00:00,2026-05-01 12:00:00)"),
                "tsrange",
                returns=pgd.types.Range[datetime],
            ),
            pgd.cast(
                pgd.lit("{08:00:2b:01:02:03,aa:bb:cc:dd:ee:ff}"), "macaddr[]", returns=list[str]
            ),
            pgd.cast(pgd.lit("{08:00:2b:01:02:03:04:05}"), "macaddr8[]", returns=list[str]),
            pgd.cast(pgd.lit("{25,26}"), "oid[]", returns=list[int]),
        )
        async with fresh.trace() as tr:
            num_r, ts_r, macs, mac8s, oids = await fresh.one(oid_q)
        assert tr.rtts == 1
        assert num_r == pgd.types.Range(
            lower=Decimal("1.25"), upper=Decimal("9.50"), lower_inc=True, upper_inc=False
        )
        assert ts_r == pgd.types.Range(
            lower=datetime(2026, 5, 1, 10, 0, 0),
            upper=datetime(2026, 5, 1, 12, 0, 0),
            lower_inc=True,
            upper_inc=False,
        )
        assert macs == ["08:00:2b:01:02:03", "aa:bb:cc:dd:ee:ff"]
        assert mac8s == ["08:00:2b:01:02:03:04:05"]
        assert oids == [25, 26]

        # 2. Cold fused-COMMIT custom-type query runs in 1 RTT without binary decode errors
        custom_q = pgd.select_expr(
            pgd.lit(7),
            pgd.cast(pgd.lit("int4"), "custom:regtype", returns=str),
        )
        async with fresh.trace() as tr2, fresh.transaction() as tx, tx.pipeline(commit=True) as p:
            h = p.add(custom_q)
        assert tr2.rtts == 1
        assert h.one() == (7, "integer")
    finally:
        await fresh.close()


@pytest.mark.integration
@pytest.mark.pool_mode("direct")
async def test_pool_config_startup_timeouts_apply_at_zero_extra_rtts(
    dorm_db: TestDB,
) -> None:
    assert dorm_db.dsn is not None
    timed_pool = await pgd.Pool.connect(
        dorm_db.dsn,
        max_size=1,
        pool_mode=pgd.enums.PoolMode.DIRECT,
        config=pgd.PoolConfig(
            statement_timeout=timedelta(seconds=12),
            lock_timeout=timedelta(seconds=3),
            idle_in_transaction_session_timeout=timedelta(seconds=45),
        ),
    )
    try:
        async with timed_pool.trace() as tr:
            settings = await timed_pool.one(
                pgd.select_expr(
                    pgd.func("current_setting", "statement_timeout"),
                    pgd.func("current_setting", "lock_timeout"),
                    pgd.func("current_setting", "idle_in_transaction_session_timeout"),
                )
            )
        assert tr.rtts == 1
        assert settings == ("12s", "3s", "45s")

        # Per-transaction TxOptions overrides pool startup defaults and restores after COMMIT
        async with timed_pool.transaction(
            pgd.TxOptions(statement_timeout=timedelta(seconds=2))
        ) as tx:
            tx_stmt_timeout = await tx.scalar(pgd.func("current_setting", "statement_timeout"))
        assert tx_stmt_timeout == "2s"
        after_tx = await timed_pool.scalar(pgd.func("current_setting", "statement_timeout"))
        assert after_tx == "12s"
    finally:
        await timed_pool.close()

    # Tight PoolConfig.statement_timeout enforces cancellation with zero per-query .timeout()
    tight_pool = await pgd.Pool.connect(
        dorm_db.dsn,
        max_size=1,
        pool_mode=pgd.enums.PoolMode.DIRECT,
        config=pgd.PoolConfig(statement_timeout=0.05),
    )
    try:
        with pytest.raises(pgd.errors.QueryCanceledError) as cancel_exc:
            await tight_pool.one(pgd.select_expr(pgd.func("pg_sleep", 2.0)))
        assert cancel_exc.value.sqlstate == "57014"
    finally:
        await tight_pool.close()
