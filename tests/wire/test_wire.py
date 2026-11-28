import asyncio
from datetime import timedelta
from pathlib import Path

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import (
    PgContainerInfo,
    SpecRecord,
    TestDB,
    render_scenario_readme,
    write_or_check_readme,
)
from tests.wire.schema import Account, StageTransfer, Transfer


async def test_mid_pipeline_failure_recovers_on_single_connection(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    await pg_db.create_all(Account)

    pool = await pg.Pool.connect(
        pg_info.dsn, max_size=1, search_path=pg_db.schema, pool_mode=pg_info.pool_mode
    )
    try:
        # 5-statement pipeline inside tx where stmt #3 violates UNIQUE(code) (SQLSTATE 23505)
        with pytest.raises(pg.UniqueViolationError) as exc_info:
            async with pool.transaction() as tx, tx.pipeline() as p:
                p.add(pg.insert(Account).values(Account(code="A1", balance=10)))
                p.add(pg.insert(Account).values(Account(code="A2", balance=20)))
                p.add(pg.insert(Account).values(Account(code="A1", balance=99)))
                p.add(pg.insert(Account).values(Account(code="A3", balance=30)))
                p.add(pg.insert(Account).values(Account(code="A4", balance=40)))
        assert exc_info.value.sqlstate == "23505"
        assert exc_info.value.table == "account"
        assert exc_info.value.constraint == "account_code_key"
        assert exc_info.value.detail is not None and "A1" in exc_info.value.detail

        # Transaction rolled back cleanly; exact same max_size=1 connection is healthy!
        assert await pool.all(pg.select(Account)) == []
        inserted = await pool.one(
            pg.insert(Account).values(Account(code="OK", balance=50)).returning(Account)
        )
        assert inserted.code == "OK" and inserted.balance == 50
    finally:
        await pool.close()


async def test_duplicate_cold_statements_in_single_pipeline(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    await pg_db.create_all(Account)

    pool = await pg.Pool.connect(
        pg_info.dsn, max_size=1, search_path=pg_db.schema, pool_mode=pg_info.pool_mode
    )
    try:
        async with pool.trace() as tr, pool.transaction() as tx, tx.pipeline(commit=True) as p:
            h1 = p.add(
                pg.insert(Account).values(Account(code="C1", balance=100)).returning(Account)
            )
            h2 = p.add(
                pg.insert(Account).values(Account(code="C2", balance=200)).returning(Account)
            )

        assert h1.one().code == "C1"
        assert h2.one().code == "C2"
        # BEGIN + 2 identical cold INSERTs + COMMIT all in 1 RTT; 2nd INSERT reuses 1st Parse!
        assert tr.rtts == 1
        inserts = [s for s in tr.statements if s.sql.startswith("INSERT")]
        assert len(inserts) == 2
        assert [s.prepared_hit for s in inserts] == [False, True]
    finally:
        await pool.close()


async def test_stale_plan_auto_recovery_deallocate_and_alter(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    await pg_db.create_all(Account)
    await pg_db.execute(pg.insert(Account).values(Account(code="S1", balance=42)))

    pool = await pg.Pool.connect(
        pg_info.dsn, max_size=1, search_path=pg_db.schema, pool_mode=pg_info.pool_mode
    )
    try:
        q = pg.select(Account).where(Account.code == "S1").tag("wire.stale_plan_select")

        # 1. Warm up prepared statement cache
        first = await pool.one(q)
        assert first.balance == 42
        async with pool.trace() as tr_warm:
            second = await pool.one(q)
        assert second.balance == 42
        assert tr_warm.statements[0].prepared_hit is True

        # 2. DEALLOCATE ALL triggers SQLSTATE 26000 on direct connections -> transparent recovery!
        #    (PgBouncer manages server prepared statements itself and drops client on DEALLOCATE.)
        if not pg_info.pgbouncer:
            await pool._deallocate_all()
            after_dealloc = await pool.one(q)
            assert after_dealloc.code == "S1" and after_dealloc.balance == 42

        # 3. ALTER COLUMN TYPE int8 -> int4 triggers SQLSTATE 0A000 (cached plan must not
        #    change result type) -> transparent eviction & auto-retry (and stays healthy
        #    on subsequent calls even under PgBouncer's SQL-deduplicated PGBOUNCER_N cache)!
        await pgm.apply_ddl(
            pool,
            pgm.AlterColumnType(
                table="account", column="balance", old_type="bigint", new_type="integer"
            ),
            online=False,
        )
        after_alter = await pool.one(q)
        assert after_alter.code == "S1" and after_alter.balance == 42
        after_alter_again = await pool.one(q)
        assert after_alter_again.code == "S1" and after_alter_again.balance == 42
    finally:
        await pool.close()


async def test_typed_postgres_error_subclasses(pg_db: TestDB) -> None:
    await pg_db.create_all(Account, Transfer)

    # ForeignKeyViolationError (23503) exposes table + constraint + detail
    with pytest.raises(pg.ForeignKeyViolationError) as fk_exc:
        await pg_db.execute(
            pg.insert(Transfer).values(Transfer(from_account_id=999, to_account_id=999, amount=10))
        )
    assert isinstance(fk_exc.value, pg.IntegrityError)
    assert isinstance(fk_exc.value, pg.PostgresError)
    assert fk_exc.value.sqlstate == "23503"
    assert fk_exc.value.table == "transfer"
    assert fk_exc.value.constraint is not None

    # NotNullViolationError (23502) exposes table + column
    class _Raw:
        class Account(pg.Table, strict_pk=False):
            code: pg.Col[str | None] = pg.col(default=None)
            balance: pg.Col[int] = pg.col(default=0)

    RawAccount = _Raw.Account

    with pytest.raises(pg.NotNullViolationError) as nn_exc:
        await pg_db.execute(pg.insert(RawAccount).values(RawAccount(code=None, balance=0)))
    assert nn_exc.value.sqlstate == "23502"
    assert nn_exc.value.table == "account"
    assert nn_exc.value.column == "code"


async def test_temp_table_rollback_recreation_on_single_connection(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    if pg_info.pgbouncer:
        pytest.skip("ON COMMIT DELETE ROWS requires direct/session pooling")
    pool = await pg.Pool.connect(
        pg_info.dsn, max_size=1, search_path=pg_db.schema, pool_mode=pg_info.pool_mode
    )
    try:
        # Tx 1 creates pg_temp.stage_transfers and rolls back: must NOT mark conn initialized!
        with pytest.raises(RuntimeError, match="abort-tx1"):
            async with pool.transaction() as tx:
                async with tx.pipeline() as p:
                    p.stage(StageTransfer, [StageTransfer(code="X", delta=5)], analyze=False)
                raise RuntimeError("abort-tx1")

        # Tx 2 on the exact same connection must re-create StageTransfer and commit cleanly
        async with (
            pool.trace() as tr_tx2,
            pool.transaction() as tx,
            tx.pipeline(commit=True) as p,
        ):
            p.stage(StageTransfer, [StageTransfer(code="Y", delta=7)], analyze=False)
            rows_h = p.add(pg.select(StageTransfer))
        assert [r.code for r in rows_h.all()] == ["Y"]
        assert any("CREATE TEMP TABLE" in s.sql for s in tr_tx2.statements)

        # Tx 3 on the same connection now skips DDL (zero catalog churn!)
        async with (
            pool.trace() as tr_tx3,
            pool.transaction() as tx,
            tx.pipeline(commit=True) as p,
        ):
            p.stage(StageTransfer, [], analyze=False)
            rows_h3 = p.add(pg.select(StageTransfer))
        assert rows_h3.all() == []
        assert not any("CREATE TEMP TABLE" in s.sql for s in tr_tx3.statements)
    finally:
        await pool.close()


async def test_pool_discards_non_idle_connection(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    pool = await pg.Pool.connect(
        pg_info.dsn, max_size=1, search_path=pg_db.schema, pool_mode=pg_info.pool_mode
    )
    try:
        [(pid_before,)] = await pool.all(pg.select_expr(pg.func("pg_backend_pid")))

        # Leave connection inside an unclosed manual transaction (`ReadyForQuery` status = 'T')
        await pool._debug_leave_conn_in_tx()

        # PooledConn::drop saw `tx_status != b'I'` and discarded it; next query opens a clean conn!
        [(pid_after,)] = await pool.all(pg.select_expr(pg.func("pg_backend_pid")))
        assert isinstance(pid_after, int)
        if not pg_info.pgbouncer:
            assert pid_after != pid_before
    finally:
        await pool.close()


async def test_ambiguous_multiple_fks_and_disambiguation(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    request: pytest.FixtureRequest,
) -> None:
    await pg_db.create_all(Account, Transfer)

    alice = await pg_db.one(
        pg.insert(Account).values(Account(code="ALICE", balance=500)).returning(Account)
    )
    bob = await pg_db.one(
        pg.insert(Account).values(Account(code="BOB", balance=100)).returning(Account)
    )
    await pg_db.execute(
        pg.insert(Transfer).values(
            Transfer(
                from_account_id=alice.account_id,
                to_account_id=bob.account_id,
                amount=75,
            )
        )
    )

    # Two FKs from Transfer -> Account: implicit .join(Account) MUST fail loudly!
    with pytest.raises(pg.JoinLintError, match="ambiguous join") as exc_info:
        pg.select(Transfer).join(Account)
    assert "from_account_id" in str(exc_info.value)
    assert "to_account_id" in str(exc_info.value)

    # Explicit disambiguation via `via=` selects the exact FK cleanly
    q_sender = (
        pg.select(Transfer)
        .join(Account, via=Transfer.from_account_id)
        .columns(Account.code, Transfer.amount)
        .tag("wire.transfer_sender")
    )
    q_receiver = (
        pg.select(Transfer)
        .join(Account, via=Transfer.to_account_id)
        .columns(Account.code, Transfer.amount)
        .tag("wire.transfer_receiver")
    )
    assert await pg_db.all(q_sender) == [("ALICE", 75)]
    assert await pg_db.all(q_receiver) == [("BOB", 75)]

    # Parent -> child direction also disambiguates cleanly
    q_incoming = (
        pg.select(Account)
        .join(Transfer, via=Transfer.to_account_id)
        .columns(Account.code, Transfer.amount)
        .tag("wire.account_incoming")
    )
    assert await pg_db.all(q_incoming) == [("BOB", 75)]

    if pg_info.major_version == 18:
        plan_sender = await pg_db.explain(q_sender, disable_seqscan=True)
        plan_receiver = await pg_db.explain(q_receiver, disable_seqscan=True)
        readme_md, schema_svg = render_scenario_readme(
            title="Wire Protocol Resilience, Pool Hygiene & Ambiguous FK Disambiguation",
            overview=(
                "Battle-tested transport and query-planner invariants: mid-pipeline error "
                "recovery on a `max_size=1` pool, duplicate cold statements in a 1-RTT "
                "pipeline, transparent `26000`/`0A000` stale-plan recovery, rolled-back "
                "`pg_temp` re-creation, `ReadyForQuery` `tx_status` pool hygiene, and "
                "`JoinLint` detection + `via=` disambiguation for multi-FK tables."
            ),
            tables=[Account, Transfer],
            records=[
                SpecRecord(
                    test_name="transfer_sender",
                    sql=plan_sender.sql,
                    rtts=1,
                    plan_summary=plan_sender.summary(),
                ),
                SpecRecord(
                    test_name="transfer_receiver",
                    sql=plan_receiver.sql,
                    rtts=1,
                    plan_summary=plan_receiver.summary(),
                ),
            ],
            test_file="test_wire.py",
        )
        write_or_check_readme(
            Path(__file__).with_name("README.md"),
            readme_md,
            svg_content=schema_svg,
            update=bool(request.config.getoption("--update-readmes")),
            check=bool(request.config.getoption("--check-readmes")),
        )


async def test_cancelled_query_does_not_leak_its_responses_into_the_next_query(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    pool = await pg.Pool.connect(
        pg_info.dsn, max_size=1, search_path=pg_db.schema, pool_mode=pg_info.pool_mode
    )
    try:
        slow = pg.select_expr(pg.func("pg_sleep", 0.5))
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(pool.all(slow), timeout=0.05)

        rows = await pool.all(pg.select_expr(pg.lit(42).alias("answer")))
        assert rows == [(42,)]

        # Same safety guarantee when cancellation happens inside an open transaction
        with pytest.raises(TimeoutError):
            async with pool.transaction() as tx:
                await asyncio.wait_for(tx.all(slow), timeout=0.05)

        rows_after_tx = await pool.all(pg.select_expr(pg.lit(99).alias("after_tx")))
        assert rows_after_tx == [(99,)]
    finally:
        await pool.close()


async def test_pool_acquire_timeout_prevents_nested_checkout_deadlock(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    pool = await pg.Pool.connect(
        pg_info.dsn,
        max_size=1,
        search_path=pg_db.schema,
        pool_mode=pg_info.pool_mode,
        acquire_timeout=0.05,
    )
    try:
        async with pool.transaction() as _tx:
            with pytest.raises(TimeoutError):
                await pool.all(pg.select_expr(pg.lit(1)))
    finally:
        await pool.close()


async def test_error_taxonomy_retry_backoff_and_read_rollback_paths(
    pg_db: TestDB,
) -> None:
    await pg_db.create_all(Account, Transfer)
    await pg_db.execute(
        pg.insert_many(Account, [Account(code="E1", balance=10), Account(code="E2", balance=20)])
    )

    # M7: NoResultError / MultipleResultsError inherit from PgdormError & LookupError
    with pytest.raises(pg.NoResultError) as no_res:
        await pg_db.one(pg.select(Account).where(Account.code == "MISSING"))
    assert isinstance(no_res.value, pg.PgdormError)
    assert isinstance(no_res.value, LookupError)

    with pytest.raises(pg.MultipleResultsError) as multi_res:
        await pg_db.one(pg.select(Account))
    assert isinstance(multi_res.value, pg.PgdormError)

    with pytest.raises(pg.MultipleResultsError):
        await pg_db.one_or_none(pg.select(Account))

    # O10: retry_transaction validation + backoff + exhaustion
    with pytest.raises(ValueError, match="base_delay"):
        await pg_db.retry_transaction(lambda _tx: _tx.all(pg.select(Account)), base_delay=-0.1)

    attempts = 0

    async def always_retryable(_tx: pg.Transaction) -> int:
        nonlocal attempts
        attempts += 1
        raise pg.RetryablePgError("simulated 40001")

    with pytest.raises(pg.RetryablePgError):
        await pg_db.retry_transaction(
            always_retryable, max_attempts=2, base_delay=0.001, max_delay=0.005
        )
    assert attempts == 2

    # Zero-delay retry path also covered cleanly
    attempts = 0
    with pytest.raises(pg.RetryablePgError):
        await pg_db.retry_transaction(always_retryable, max_attempts=2, base_delay=0.0)
    assert attempts == 2

    # O13: rollback paths on ReadPool._run_read_compiled, read_transaction, and split_load
    ro = pg_db.read_only()
    with pytest.raises(pg.PostgresError):
        await ro.all(pg.select_expr(pg.func("pg_catalog.int4", "not-an-int")))

    with pytest.raises(RuntimeError, match="boom-ro"):
        async with ro.read_transaction() as _rtx:
            raise RuntimeError("boom-ro")

    class NonexistentSplitTbl(pg.Table):
        nonexistent_split_tbl_id: pg.Col[int] = pg.pk(default=pg.identity())

    with pytest.raises(pg.PostgresError):
        await ro.split_load(pg.select(NonexistentSplitTbl), relations=())


async def test_connection_layer_multihost_tls_lifecycle_after_connect_and_timeouts(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    # 1. Per-statement .timeout(...) validation
    with pytest.raises(ValueError, match="positive finite"):
        pg.select(Account).timeout(0)
    with pytest.raises(ValueError, match="positive finite"):
        pg.select(Account).timeout(timedelta(milliseconds=-5))

    # 2. Per-statement .timeout(...) fused at 1 RTT on Pool & Transaction
    fast_q = pg.select_expr(pg.lit(7)).timeout(timedelta(seconds=2))
    async with pg_db.trace() as tr_fast:
        assert await pg_db.all(fast_q) == [(7,)]
    assert tr_fast.rtts == 1

    slow_q = pg.select_expr(pg.func("pg_sleep", 0.5)).timeout(0.05)
    with pytest.raises(pg.PostgresError) as pool_to:
        await pg_db.all(slow_q)
    assert pool_to.value.sqlstate == "57014"
    # Pool connection recovered cleanly after statement_timeout
    assert await pg_db.all(pg.select_expr(pg.lit(8))) == [(8,)]

    async with pg_db.trace() as tr_tx_to, pg_db.transaction() as tx:
        assert await tx.all(pg.select_expr(pg.lit(11)).timeout(1.0)) == [(11,)]
    assert tr_tx_to.rtts == 2  # query + commit; timeout fused at 0 extra RTT

    with pytest.raises(pg.PostgresError) as tx_to:
        async with pg_db.transaction() as tx:
            await tx.all(slow_q)
    assert tx_to.value.sqlstate == "57014"

    # 3. application_name + after_connect + test_before_acquire + max_lifetime + idle_timeout
    hook_calls = 0

    async def on_connect(conn: pg.Connection) -> None:
        nonlocal hook_calls
        hook_calls += 1
        rows = await conn.all(pg.select_expr(pg.func("current_setting", "application_name")))
        assert rows == [("pgdorm-test-app",)]
        await conn.execute(pg.select_expr(pg.func("set_config", "work_mem", "16MB", False)))

    pool = await pg.Pool.connect(
        pg_info.dsn,
        max_size=2,
        search_path=pg_db.schema,
        pool_mode=pg_info.pool_mode,
        application_name="pgdorm-test-app",
        after_connect=on_connect,
        test_before_acquire=True,
        idle_timeout=0.05,
        max_lifetime=0.15,
    )
    try:
        assert hook_calls == 1
        [(app_name,)] = await pool.all(
            pg.select_expr(pg.func("current_setting", "application_name"))
        )
        assert app_name == "pgdorm-test-app"
        if not pg_info.pgbouncer:
            [(wm,)] = await pool.all(pg.select_expr(pg.func("current_setting", "work_mem")))
            assert wm == "16MB"

        # Wait past idle_timeout so the next acquire recycles the idle connection & re-runs hook
        await asyncio.sleep(0.08)
        [(ok_val,)] = await pool.all(pg.select_expr(pg.lit(1)))
        assert ok_val == 1
        assert pool.stats().connections_opened >= 2
        assert hook_calls >= 2
    finally:
        await pool.close()

    # 4. Multi-host DSN failover + target_session_attrs
    multi_dsn = (
        f"postgresql://{pg_info.user}:{pg_info.password}"
        f"@127.0.0.1:1,{pg_info.host}:{pg_info.port}/{pg_info.database}"
        "?target_session_attrs=read-write"
    )
    multi_pool = await pg.Pool.connect(
        multi_dsn, max_size=1, search_path=pg_db.schema, pool_mode=pg_info.pool_mode
    )
    try:
        assert await multi_pool.all(pg.select_expr(pg.lit(123))) == [(123,)]
    finally:
        await multi_pool.close()

    ro_dsn = f"{pg_info.dsn}?target_session_attrs=read-only"
    with pytest.raises(RuntimeError, match="read-only"):
        await pg.Pool.connect(ro_dsn, max_size=1, pool_mode=pg_info.pool_mode)

    prefer_standby_dsn = f"{pg_info.dsn}?target_session_attrs=prefer-standby"
    ps_pool = await pg.Pool.connect(
        prefer_standby_dsn, max_size=1, search_path=pg_db.schema, pool_mode=pg_info.pool_mode
    )
    try:
        assert await ps_pool.all(pg.select_expr(pg.lit(456))) == [(456,)]
    finally:
        await ps_pool.close()

    # 5. TLS sslmode=prefer (falls back cleanly when test container has ssl=off) & sslmode=require
    prefer_pool = await pg.Pool.connect(
        f"{pg_info.dsn}?sslmode=prefer",
        max_size=1,
        search_path=pg_db.schema,
        pool_mode=pg_info.pool_mode,
    )
    try:
        assert await prefer_pool.all(pg.select_expr(pg.lit(1))) == [(1,)]
    finally:
        await prefer_pool.close()

    with pytest.raises(RuntimeError, match="SSL"):
        await pg.Pool.connect(
            f"{pg_info.dsn}?sslmode=require", max_size=1, pool_mode=pg_info.pool_mode
        )


async def test_incremental_streaming_and_prepared_queries(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    await pg_db.create_all(Account)
    await pg_db.execute(
        pg.insert_many(
            Account,
            [Account(code=f"ACC-{i:02d}", balance=i * 10) for i in range(1, 11)],
        )
    )

    # 1. E6: pool.stream(stmt, batch_size=3) yields incremental hydrated batches in 1 RTT
    async with pg_db.trace() as tr_stream:
        batches = [
            batch
            async for batch in pg_db.stream(
                pg.select(Account).order_by(Account.balance.asc()), batch_size=3
            )
        ]
    assert [len(b) for b in batches] == [3, 3, 3, 1]
    assert [a.code for b in batches for a in b] == [f"ACC-{i:02d}" for i in range(1, 11)]
    assert tr_stream.rtts == 1

    # Closing an unopened stream (Pool and ReadPool) is a clean no-op
    unopened = pg_db.stream(pg.select(Account), batch_size=2)
    await unopened.aclose()
    unopened_ro = pg_db.read_only().stream(pg.select(Account), batch_size=2)
    await unopened_ro.aclose()

    # Early break on Pool.stream cleanly closes/discards without poisoning a max_size=1 pool
    small_pool = await pg.Pool.connect(
        pg_info.dsn, max_size=1, search_path=pg_db.schema, pool_mode=pg_info.pool_mode
    )
    try:
        seen_early: list[Account] = []
        async for batch in small_pool.stream(
            pg.select(Account).order_by(Account.balance.asc()), batch_size=2
        ):
            seen_early.extend(batch)
            break
        assert len(seen_early) == 2
        assert await small_pool.all(pg.select_expr(pg.lit(77))) == [(77,)]
    finally:
        await small_pool.close()

    # ReadPool.stream runs under BEGIN READ ONLY
    ro_batches = [
        batch
        async for batch in pg_db.read_only().stream(
            pg.select(Account).order_by(Account.balance.asc()), batch_size=4
        )
    ]
    assert [len(b) for b in ro_batches] == [4, 4, 2]

    # Transaction.stream supports full exhaustion AND early break while keeping tx healthy
    async with pg_db.transaction() as tx:
        tx_batches = [
            batch
            async for batch in tx.stream(
                pg.select(Account).order_by(Account.balance.asc()), batch_size=5
            )
        ]
        assert [len(b) for b in tx_batches] == [5, 5]

        async for batch in tx.stream(
            pg.select(Account).order_by(Account.balance.asc()), batch_size=2
        ):
            assert len(batch) == 2
            break
        # Transaction remains synced & usable after early break
        assert await tx.all(pg.select_expr(pg.lit(88))) == [(88,)]

    # 2. E7: compile-once / bind-many with lambda factory AND explicit pg.param(...)
    by_code = pg.prepare(lambda code: pg.select(Account).where(Account.code == code))
    assert by_code.param_names == ("code",)
    assert "$1" in by_code.sql

    acc1 = await pg_db.one(by_code.bind("ACC-01"))
    acc5 = await pg_db.one(by_code.bind(code="ACC-05"))
    assert acc1.balance == 10 and acc5.balance == 50

    # Explicit pg.param with type + in_any + func + pipeline + compile()
    min_bal = pg.param("min_bal", int)
    codes = pg.param("codes")
    filtered = pg.prepare(
        pg.select(Account)
        .where((Account.balance >= min_bal) & Account.code.in_any(codes))
        .order_by(Account.balance.asc())
    )
    assert filtered.param_names == ("min_bal", "codes")
    rows = await pg_db.all(filtered.bind(min_bal=30, codes=["ACC-02", "ACC-04", "ACC-06"]))
    assert [r.code for r in rows] == ["ACC-04", "ACC-06"]

    # pg.param inside pg.func(...) + pg.compile(bound) + pipeline
    fn_q = pg.prepare(pg.select_expr(pg.func("upper", pg.param("s", str))))
    assert pg.compile(fn_q.bind("ok")).param_types == ("TEXT",)
    async with pg_db.pipeline() as p:
        h = p.add(fn_q.bind("hello"))
    assert h.one() == ("HELLO",)

    del_by_code = pg.prepare(lambda code: pg.delete(Account).where(Account.code == code))
    assert await pg_db.execute(del_by_code.bind("ACC-MISSING")) == 0

    # Guardrails for E7
    with pytest.raises(ValueError, match="non-empty"):
        pg.param("  ")
    with pytest.raises(TypeError, match="explicit Python or PG type"):
        pg.select_expr(pg.func("upper", pg.param("untyped")))
    with pytest.raises(TypeError, match="\\*args or \\*\\*kwargs"):
        pg.prepare(lambda *xs: pg.select(Account))
    with pytest.raises(TypeError, match="at most 1 positional"):
        by_code.bind("ACC-01", "extra")
    with pytest.raises(TypeError, match="multiple values"):
        by_code.bind("ACC-01", code="ACC-02")
    with pytest.raises(ValueError, match="missing bind parameter"):
        pg.compile(by_code.bind())
    with pytest.raises(ValueError, match="unexpected bind parameter"):
        pg.compile(by_code.bind(code="ACC-01", bogus=1))
