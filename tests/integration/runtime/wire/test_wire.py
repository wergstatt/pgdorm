import asyncio
from datetime import timedelta
from urllib.parse import urlparse

import pytest
from examples.schema_guardrails import AccessZoneType, Keycard, KeycardBatch

import pgdorm as pgd
import pgdorm.migrate as pgdm
from bench.proxy import PgWireProxy, rewrite_dsn_for_proxy
from pgdorm import typing as pgt
from pgdorm.query import StageOptions
from pgdorm.runtime import RetryPolicy
from pgdorm.testing import (
    PgContainerInfo,
    TestDB,
    assert_matches,
    contains,
    create,
    instance_of,
    make_factory,
    not_none,
)
from tests.test_support.dorm import Guest, RatePlan, Region


class StageTransfer(pgd.Table, temp=pgd.enums.OnCommit.DELETE_ROWS):
    """Minimal local temp table for ON COMMIT DELETE ROWS rollback/recreation tests."""

    code: pgd.Col[str] = pgd.col()
    delta: pgd.Col[int] = pgd.col()


async def _connect_pool(
    pg_info: PgContainerInfo,
    pg_db: TestDB,
    *,
    dsn: str | None = None,
    max_size: int = 1,
    acquire_timeout: float | None = None,
) -> pgd.Pool:
    return await pgd.Pool.connect(
        dsn or pg_db.dsn,
        max_size=max_size,
        search_path=pg_db.schema,
        pool_mode=pg_info.pool_mode,
        config=pgd.PoolConfig(acquire_timeout=acquire_timeout),
    )


async def test_mid_pipeline_failure_recovers_on_single_connection(
    dorm_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    async with await _connect_pool(pg_info, dorm_db) as pool:
        # 5-statement pipeline inside tx where stmt #3 violates UNIQUE(code) (SQLSTATE 23505)
        async def _run_failing_pipeline() -> None:
            async with pool.transaction() as tx, tx.pipeline() as p:
                p.add(pgd.insert(Region).values(Region(code="A1", name="10")))
                p.add(pgd.insert(Region).values(Region(code="A2", name="20")))
                p.add(pgd.insert(Region).values(Region(code="A1", name="99")))
                p.add(pgd.insert(Region).values(Region(code="A3", name="30")))
                p.add(pgd.insert(Region).values(Region(code="A4", name="40")))

        with pytest.raises(pgd.errors.UniqueViolationError) as exc_info:
            await _run_failing_pipeline()
        from pgdorm.migrate import snapshot_from_tables

        reg_uq = (
            snapshot_from_tables(Region, schema="core").tables["region"].unique_constraints[0].name
        )
        assert_matches(
            exc_info.value,
            sqlstate="23505",
            table_name="region",
            constraint_name=reg_uq,
            detail=not_none() & contains("A1"),
        )

        # Transaction rolled back cleanly; exact same max_size=1 connection is healthy!
        assert await pool.all(pgd.select(Region)) == []
        assert_matches(
            await pool.one(
                pgd.insert(Region).values(Region(code="OK", name="50")).returning(Region)
            ),
            code="OK",
            name="50",
        )


async def test_duplicate_cold_statements_in_single_pipeline(
    dorm_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    async with await _connect_pool(pg_info, dorm_db) as pool:
        async with pool.trace() as tr, pool.transaction() as tx, tx.pipeline(commit=True) as p:
            h1 = p.add(pgd.insert(Region).values(Region(code="C1", name="100")).returning(Region))
            h2 = p.add(pgd.insert(Region).values(Region(code="C2", name="200")).returning(Region))

        assert h1.one().code == "C1"
        assert h2.one().code == "C2"
        # BEGIN + 2 identical cold INSERTs + COMMIT all in 1 RTT; 2nd INSERT reuses 1st Parse!
        assert tr.rtts == 1
        inserts = [s for s in tr.statements if s.sql.startswith("INSERT")]
        assert len(inserts) == 2
        assert [s.prepared_hit for s in inserts] == [False, True]


async def test_stale_plan_auto_recovery_deallocate_and_alter(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    await pg_db.create_all(Region)
    await create(pg_db, Region, code="S1", name="42")

    async with await _connect_pool(pg_info, pg_db) as pool:
        q = pgd.select(Region).where(Region.code == "S1").tag("wire.stale_plan_select")

        # 1. Warm up prepared statement cache
        assert_matches(await pool.one(q), name="42")
        async with pool.trace() as tr_warm:
            assert_matches(await pool.one(q), name="42")
        assert any(
            s.op_tag == "wire.stale_plan_select" and s.prepared_hit for s in tr_warm.statements
        )

        # 2. DEALLOCATE ALL triggers SQLSTATE 26000 on direct connections -> transparent recovery!
        #    (PgBouncer manages server prepared statements itself and drops client on DEALLOCATE.)
        if not pg_info.pgbouncer:
            await pool._deallocate_all()
            assert_matches(await pool.one(q), code="S1", name="42")

        # 3. ALTER COLUMN TYPE int8 -> int4 triggers SQLSTATE 0A000 (cached plan must not
        #    change result type) -> transparent eviction & auto-retry (and stays healthy
        #    on subsequent calls even under PgBouncer's SQL-deduplicated PGBOUNCER_N cache)!
        await pgdm.apply_ddl(
            pool,
            pgdm.AlterColumnType(
                table="region",
                column="parent_region_id",
                old_type="bigint",
                new_type="integer",
            ),
            schema="core",
            online=False,
        )
        assert_matches(await pool.one(q), code="S1", name="42")
        assert_matches(await pool.one(q), code="S1", name="42")


async def test_typed_postgres_error_subclasses(dorm_db: TestDB) -> None:
    # ForeignKeyViolationError (23503) exposes table + constraint + detail
    with pytest.raises(pgd.errors.ForeignKeyViolationError) as fk_exc:
        await dorm_db.execute(
            pgd.insert(RatePlan).values(RatePlan(dormitory_id=999, name="orphan"))
        )
    assert_matches(
        fk_exc.value,
        instance_of(
            pgd.errors.IntegrityError,
            sqlstate="23503",
            table_name="rate_plan",
            constraint_name=not_none(),
        )
        & instance_of(pgd.errors.PostgresError),
    )

    # NotNullViolationError (23502) exposes table + column
    with pytest.raises(pgd.errors.NotNullViolationError) as nn_exc:
        await dorm_db.execute(pgd.insert(Region).values(Region(code=None, name="x")))
    assert_matches(nn_exc.value, sqlstate="23502", table_name="region", column_name="code")


@pytest.mark.pool_mode("direct")
async def test_temp_table_rollback_recreation_on_single_connection(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    async with await _connect_pool(pg_info, pg_db) as pool:
        # Tx 1 creates pg_temp.stage_transfers and rolls back: must NOT mark conn initialized!
        async def _abort_stage_tx() -> None:
            async with pool.transaction() as tx:
                async with tx.pipeline() as p:
                    p.stage(
                        StageTransfer,
                        [StageTransfer(code="X", delta=5)],
                        StageOptions(analyze=False),
                    )
                raise RuntimeError("abort-tx1")

        with pytest.raises(RuntimeError, match="abort-tx1"):
            await _abort_stage_tx()

        # Tx 2 on the exact same connection must re-create StageTransfer and commit cleanly
        async with (
            pool.trace() as tr_tx2,
            pool.transaction() as tx,
            tx.pipeline(commit=True) as p,
        ):
            p.stage(
                StageTransfer,
                [StageTransfer(code="Y", delta=7)],
                StageOptions(analyze=False),
            )
            rows_h = p.add(pgd.select(StageTransfer))
        assert [r.code for r in rows_h.all()] == ["Y"]
        assert any("CREATE TEMP TABLE" in s.sql for s in tr_tx2.statements)

        # Tx 3 on the same connection now skips DDL (zero catalog churn!)
        async with (
            pool.trace() as tr_tx3,
            pool.transaction() as tx,
            tx.pipeline(commit=True) as p,
        ):
            p.stage(StageTransfer, [], StageOptions(analyze=False))
            rows_h3 = p.add(pgd.select(StageTransfer))
        assert rows_h3.all() == []
        assert not any("CREATE TEMP TABLE" in s.sql for s in tr_tx3.statements)


async def test_pool_discards_non_idle_connection(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    async with await _connect_pool(pg_info, pg_db) as pool:
        [(pid_before,)] = await pool.all(pgd.select_expr(pgd.func("pg_backend_pid")))

        # Leave connection inside an unclosed manual transaction (`ReadyForQuery` status = 'T')
        await pool._debug_leave_conn_in_tx()

        # PooledConn::drop saw `tx_status != b'I'` and discarded it; next query opens a clean conn!
        [(pid_after,)] = await pool.all(pgd.select_expr(pgd.func("pg_backend_pid")))
        assert isinstance(pid_after, int)
        if not pg_info.pgbouncer:
            assert pid_after != pid_before


async def test_ambiguous_multiple_fks_and_disambiguation(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    request: pytest.FixtureRequest,
) -> None:
    await pg_db.create_all(AccessZoneType, KeycardBatch, Keycard)

    await create(
        pg_db,
        Keycard,
        primary_access_zone_type_id=AccessZoneType.SPA,
        backup_access_zone_type_id=AccessZoneType.LOBBY,
        printed_label="K-75",
    )

    # Two FKs from Keycard -> AccessZoneType: implicit .join(AccessZoneType) MUST fail loudly!
    with pytest.raises(pgd.errors.JoinLintError, match="ambiguous join") as exc_info:
        pgd.select(Keycard).join(AccessZoneType)
    assert "primary_access_zone_type_id" in str(exc_info.value)
    assert "backup_access_zone_type_id" in str(exc_info.value)

    # Explicit disambiguation via `via=` selects the exact FK cleanly
    q_primary = (
        pgd.select(Keycard)
        .join(AccessZoneType, via=Keycard.primary_access_zone_type_id)
        .columns(AccessZoneType.code, Keycard.printed_label)
        .tag("wire.keycard_primary_zone")
    )
    q_backup = (
        pgd.select(Keycard)
        .join(AccessZoneType, via=Keycard.backup_access_zone_type_id)
        .columns(AccessZoneType.code, Keycard.printed_label)
        .tag("wire.keycard_backup_zone")
    )
    assert await pg_db.all(q_primary) == [("spa", "K-75")]
    assert await pg_db.all(q_backup) == [("lobby", "K-75")]

    # Parent -> child direction also disambiguates cleanly
    q_incoming = (
        pgd.select(AccessZoneType)
        .join(Keycard, via=Keycard.backup_access_zone_type_id)
        .columns(AccessZoneType.code, Keycard.printed_label)
        .tag("wire.zone_backup_keycards")
    )
    assert await pg_db.all(q_incoming) == [("lobby", "K-75")]


async def test_cancelled_query_does_not_leak_its_responses_into_the_next_query(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    async with await _connect_pool(pg_info, pg_db) as pool:
        slow = pgd.select_expr(pgd.func("pg_sleep", 0.5))
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(pool.all(slow), timeout=0.05)

        rows = await pool.all(pgd.select_expr(pgd.lit(42).alias("answer")))
        assert rows == [(42,)]

        # Same safety guarantee when cancellation happens inside an open transaction
        with pytest.raises(TimeoutError):
            async with pool.transaction() as tx:
                await asyncio.wait_for(tx.all(slow), timeout=0.05)

        rows_after_tx = await pool.all(pgd.select_expr(pgd.lit(99).alias("after_tx")))
        assert rows_after_tx == [(99,)]


async def test_pool_acquire_timeout_prevents_nested_checkout_deadlock(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    async with (
        await _connect_pool(pg_info, pg_db, acquire_timeout=0.05) as pool,
        pool.transaction(),
    ):
        with pytest.raises(TimeoutError):
            await pool.all(pgd.select_expr(pgd.lit(1)))


async def test_error_taxonomy_retry_backoff_and_read_rollback_paths(
    pg_db: TestDB,
) -> None:
    await pg_db.create_all(Region)
    await make_factory(Region).create_many(
        pg_db, [{"code": "E1", "name": "10"}, {"code": "E2", "name": "20"}]
    )

    # M7: NoResultError / MultipleResultsError inherit from PgdormError & LookupError
    with pytest.raises(pgd.errors.NoResultError) as no_res:
        await pg_db.one(pgd.select(Region).where(Region.code == "MISSING"))
    assert_matches(no_res.value, instance_of(pgd.errors.PgdormError) & instance_of(LookupError))

    with pytest.raises(pgd.errors.MultipleResultsError) as multi_res:
        await pg_db.one(pgd.select(Region))
    assert isinstance(multi_res.value, pgd.errors.PgdormError)

    with pytest.raises(pgd.errors.MultipleResultsError):
        await pg_db.one_or_none(pgd.select(Region))

    # O10: RetryPolicy validation + backoff + exhaustion
    with pytest.raises(ValueError, match="base_delay"):
        RetryPolicy(base_delay=-0.1)

    attempts = 0

    async def always_retryable(_tx: pgd.Transaction) -> int:
        nonlocal attempts
        attempts += 1
        raise pgd.errors.RetryablePgError("simulated 40001")

    with pytest.raises(pgd.errors.RetryablePgError):
        await pg_db.retry_transaction(
            always_retryable,
            retry=RetryPolicy(max_attempts=2, base_delay=0.001, max_delay=0.005),
        )
    assert attempts == 2

    # Zero-delay retry path also covered cleanly
    attempts = 0
    with pytest.raises(pgd.errors.RetryablePgError):
        await pg_db.retry_transaction(
            always_retryable,
            retry=RetryPolicy(max_attempts=2, base_delay=0.0),
        )
    assert attempts == 2

    # O13: rollback paths on ReadPool._run_read_compiled, read_transaction, and split_load
    ro = pg_db.read_only()
    with pytest.raises(pgd.errors.PostgresError):
        await ro.all(pgd.select_expr(pgd.func("pg_catalog.int4", "not-an-int")))

    with pytest.raises(RuntimeError, match="boom-ro"):
        async with ro.read_transaction() as _rtx:
            raise RuntimeError("boom-ro")

    # `RatePlan` is not created in `pg_db`, so json() hits a real PG 42P01 error.
    with pytest.raises(pgd.errors.PostgresError):
        await ro.json(pgd.select(RatePlan))


async def test_connection_layer_multihost_tls_lifecycle_after_connect_and_timeouts(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    # 1. Per-statement .timeout(...) validation
    with pytest.raises(ValueError, match="positive finite"):
        pgd.select(Region).timeout(0)
    with pytest.raises(ValueError, match="positive finite"):
        pgd.select(Region).timeout(timedelta(milliseconds=-5))

    # 2. Per-statement .timeout(...) fused at 1 RTT on Pool & Transaction
    fast_q = pgd.select_expr(pgd.lit(7)).timeout(timedelta(seconds=2))
    async with pg_db.trace() as tr_fast:
        assert await pg_db.all(fast_q) == [(7,)]
    assert tr_fast.rtts == 1

    slow_q = pgd.select_expr(pgd.func("pg_sleep", 0.5)).timeout(0.05)
    with pytest.raises(pgd.errors.PostgresError) as pool_to:
        await pg_db.all(slow_q)
    assert pool_to.value.sqlstate == "57014"
    # Pool connection recovered cleanly after statement_timeout
    assert await pg_db.all(pgd.select_expr(pgd.lit(8))) == [(8,)]

    async with pg_db.trace() as tr_tx_to, pg_db.transaction() as tx:
        assert await tx.all(pgd.select_expr(pgd.lit(11)).timeout(1.0)) == [(11,)]
    assert tr_tx_to.rtts == 2  # query + commit; timeout fused at 0 extra RTT

    with pytest.raises(pgd.errors.PostgresError) as tx_to:
        async with pg_db.transaction() as tx:
            await tx.all(slow_q)
    assert tx_to.value.sqlstate == "57014"

    # 3. application_name + after_connect + test_before_acquire + max_lifetime + idle_timeout
    hook_calls = 0

    async def on_connect(conn: pgt.Connection) -> None:
        nonlocal hook_calls
        hook_calls += 1
        rows = await conn.all(pgd.select_expr(pgd.func("current_setting", "application_name")))
        assert rows == [("pgdorm-test-app",)]
        await conn.set_config("work_mem", "16MB")
        await conn.execute(pgd.select_expr(pgd.lit(1)))

    if pg_info.pgbouncer:
        with pytest.raises(ValueError, match="after_connect"):
            await pgd.Pool.connect(
                pg_db.dsn,
                max_size=2,
                search_path=pg_db.schema,
                pool_mode=pg_info.pool_mode,
                config=pgd.PoolConfig(after_connect=on_connect),
            )
    else:
        async with await pgd.Pool.connect(
            pg_db.dsn,
            max_size=2,
            search_path=pg_db.schema,
            pool_mode=pg_info.pool_mode,
            config=pgd.PoolConfig(
                application_name="pgdorm-test-app",
                after_connect=on_connect,
                test_before_acquire=True,
                idle_timeout=0.05,
                max_lifetime=0.15,
            ),
        ) as pool:
            assert hook_calls == 1
            [(app_name,)] = await pool.all(
                pgd.select_expr(pgd.func("current_setting", "application_name"))
            )
            assert app_name == "pgdorm-test-app"
            [(wm,)] = await pool.all(pgd.select_expr(pgd.func("current_setting", "work_mem")))
            assert wm == "16MB"

            # Wait past idle_timeout so the next acquire recycles the idle connection & re-runs hook
            await asyncio.sleep(0.08)
            [(ok_val,)] = await pool.all(pgd.select_expr(pgd.lit(1)))
            assert ok_val == 1
            assert pool.stats().connections_opened >= 2
            assert hook_calls >= 2

    # 4. Multi-host DSN failover + target_session_attrs
    multi_dsn = (
        f"postgresql://{pg_info.user}:{pg_info.password}"
        f"@127.0.0.1:1,{pg_info.host}:{pg_info.port}/{pg_info.database}"
        "?target_session_attrs=read-write"
    )
    async with await _connect_pool(pg_info, pg_db, dsn=multi_dsn) as multi_pool:
        assert await multi_pool.all(pgd.select_expr(pgd.lit(123))) == [(123,)]

    ro_dsn = f"{pg_db.dsn}?target_session_attrs=read-only"
    with pytest.raises(RuntimeError, match="read-only"):
        await pgd.Pool.connect(ro_dsn, max_size=1, pool_mode=pg_info.pool_mode)

    prefer_standby_dsn = f"{pg_db.dsn}?target_session_attrs=prefer-standby"
    async with await _connect_pool(pg_info, pg_db, dsn=prefer_standby_dsn) as ps_pool:
        assert await ps_pool.all(pgd.select_expr(pgd.lit(456))) == [(456,)]

    # 5. TLS sslmode=prefer (falls back cleanly when test container has ssl=off) & sslmode=require
    async with await _connect_pool(pg_info, pg_db, dsn=f"{pg_db.dsn}?sslmode=prefer") as (
        prefer_pool
    ):
        assert await prefer_pool.all(pgd.select_expr(pgd.lit(1))) == [(1,)]

    with pytest.raises(RuntimeError, match="SSL"):
        await pgd.Pool.connect(
            f"{pg_db.dsn}?sslmode=require", max_size=1, pool_mode=pg_info.pool_mode
        )


async def test_incremental_streaming_and_prepared_queries(
    dorm_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    await make_factory(Guest).create_many(
        dorm_db,
        [{"email": f"acc-{i:02d}@dorm.test", "peanut_points": i * 10} for i in range(1, 11)],
    )

    # 1. E6: pool.stream(stmt, batch_size=3) yields incremental hydrated batches in 1 RTT
    async with dorm_db.trace() as tr_stream:
        batches = [
            batch
            async for batch in dorm_db.stream(
                pgd.select(Guest).order_by(Guest.peanut_points.asc()), batch_size=3
            )
        ]
    assert [len(b) for b in batches] == [3, 3, 3, 1]
    assert [g.email for b in batches for g in b] == [f"acc-{i:02d}@dorm.test" for i in range(1, 11)]
    assert tr_stream.rtts == 1

    # Closing an unopened stream (Pool and ReadPool) is a clean no-op
    unopened = dorm_db.stream(pgd.select(Guest), batch_size=2)
    await unopened.aclose()
    unopened_ro = dorm_db.read_only().stream(pgd.select(Guest), batch_size=2)
    await unopened_ro.aclose()

    # Early break on Pool.stream cleanly closes/discards without poisoning a max_size=1 pool
    async with await _connect_pool(pg_info, dorm_db) as small_pool:
        seen_early: list[Guest] = []
        async for batch in small_pool.stream(
            pgd.select(Guest).order_by(Guest.peanut_points.asc()), batch_size=2
        ):
            seen_early.extend(batch)
            break
        assert len(seen_early) == 2
        assert await small_pool.all(pgd.select_expr(pgd.lit(77))) == [(77,)]

    # ReadPool.stream runs under BEGIN READ ONLY
    ro_batches = [
        batch
        async for batch in dorm_db.read_only().stream(
            pgd.select(Guest).order_by(Guest.peanut_points.asc()), batch_size=4
        )
    ]
    assert [len(b) for b in ro_batches] == [4, 4, 2]

    # Transaction.stream supports full exhaustion AND early break while keeping tx healthy
    async with dorm_db.transaction() as tx:
        tx_batches = [
            batch
            async for batch in tx.stream(
                pgd.select(Guest).order_by(Guest.peanut_points.asc()), batch_size=5
            )
        ]
        assert [len(b) for b in tx_batches] == [5, 5]

        async for batch in tx.stream(
            pgd.select(Guest).order_by(Guest.peanut_points.asc()), batch_size=2
        ):
            assert len(batch) == 2
            break
        # Transaction remains synced & usable after early break
        assert await tx.all(pgd.select_expr(pgd.lit(88))) == [(88,)]

    # 2. E7: compile-once / bind-many with lambda factory AND explicit pg.param(...)
    by_email = pgd.prepare(lambda email: pgd.select(Guest).where(Guest.email == email))
    assert by_email.param_names == ("email",)
    assert "$1" in by_email.sql

    assert_matches(await dorm_db.one(by_email.bind("acc-01@dorm.test")), peanut_points=10)
    assert_matches(await dorm_db.one(by_email.bind(email="acc-05@dorm.test")), peanut_points=50)

    # Explicit pg.param with type + in_any + func + pipeline + compile()
    min_pts = pgd.param("min_pts", int)
    emails = pgd.param("emails", list[str])
    filtered = pgd.prepare(
        pgd.select(Guest)
        .where((Guest.peanut_points >= min_pts) & Guest.email.in_any(emails))
        .order_by(Guest.peanut_points.asc())
    )
    assert filtered.param_names == ("min_pts", "emails")
    rows = await dorm_db.all(
        filtered.bind(
            min_pts=30, emails=["acc-02@dorm.test", "acc-04@dorm.test", "acc-06@dorm.test"]
        )
    )
    assert [r.email for r in rows] == ["acc-04@dorm.test", "acc-06@dorm.test"]

    # pg.param inside pg.func(...) + pg.compile(bound) + pipeline
    fn_q = pgd.prepare(pgd.select_expr(pgd.func("upper", pgd.param("s", str))))
    assert pgd.compile(fn_q.bind("ok")).param_types == ("TEXT",)
    async with dorm_db.pipeline() as p:
        h = p.add(fn_q.bind("hello"))
    assert h.one() == ("HELLO",)

    del_by_email = pgd.prepare(lambda email: pgd.delete(Guest).where(Guest.email == email))
    assert await dorm_db.execute(del_by_email.bind("acc-missing@dorm.test")) == 0

    # Guardrails for E7
    with pytest.raises(ValueError, match="non-empty"):
        pgd.param("  ", str)
    with pytest.raises(TypeError, match="explicit Python or PG type"):
        pgd.prepare(lambda untyped: pgd.select_expr(pgd.func("upper", untyped)))
    with pytest.raises(TypeError, match="\\*args or \\*\\*kwargs"):
        pgd.prepare(lambda *_xs: pgd.select(Guest))
    with pytest.raises(TypeError, match="at most 1 positional"):
        by_email.bind("acc-01@dorm.test", "extra")
    with pytest.raises(TypeError, match="multiple values"):
        by_email.bind("acc-01@dorm.test", email="acc-02@dorm.test")
    with pytest.raises(ValueError, match="missing bind parameter"):
        pgd.compile(by_email.bind())
    with pytest.raises(ValueError, match="unexpected bind parameter"):
        pgd.compile(by_email.bind(email="acc-01@dorm.test", bogus=1))


async def _abandoned_transaction(pg_db: TestDB) -> None:
    async with pg_db.transaction() as tx:
        await tx.all(pgd.select_expr(pgd.lit(1)))
        raise LookupError("abandon the transaction")


async def test_transaction_rollback_is_traced_like_commit(pg_db: TestDB) -> None:
    async with pg_db.trace() as tr:
        with pytest.raises(LookupError):
            await _abandoned_transaction(pg_db)
    assert [s.sql for s in tr.statements][-1] == "ROLLBACK"
    assert tr.rtts == 2


@pytest.mark.pool_mode("direct")
async def test_prepared_single_statement_direct_path_and_proxy_rtt(
    dorm_db: TestDB,
) -> None:
    """First and repeat single statements use 1 wire RTT; prepared hits bypass pipeline()."""
    parsed = urlparse(dorm_db.dsn)
    proxy = PgWireProxy(parsed.hostname or "127.0.0.1", parsed.port or 5432)
    port = await proxy.start()
    proxied_dsn = rewrite_dsn_for_proxy(dorm_db.dsn, port)
    try:
        async with await pgd.Pool.connect(
            proxied_dsn,
            max_size=1,
            search_path="core",
            config=pgd.PoolConfig(stmt_cache_capacity=3),
        ) as pool:
            ins = (
                pgd.insert(Region)
                .values(Region(code="DP1", name="Direct Path 1"))
                .returning(Region)
            )
            q_sel = pgd.select(Region).where(Region.code == "DP1")
            q_upd = pgd.update(Region).set(name="Direct Path Updated").where(Region.code == "DP1")

            # Warm connection acquisition then measure exact wire RTTs via proxy.
            await pool.one(ins)
            proxy.reset()

            # 1st SELECT: unprepared -> 1-RTT pipeline Parse+Bind+Execute+Sync.
            r1 = await pool.one(q_sel)
            assert r1.name == "Direct Path 1"
            assert proxy.snapshot().rtts == 1

            # 2nd SELECT: already prepared -> 1-RTT direct execution (no pipeline block).
            proxy.reset()
            r2 = await pool.one(q_sel)
            assert r2.name == "Direct Path 1"
            assert proxy.snapshot().rtts == 1

            # 1st & 2nd UPDATE: both 1 RTT.
            proxy.reset()
            assert await pool.execute(q_upd) == 1
            assert proxy.snapshot().rtts == 1
            proxy.reset()
            assert await pool.execute(q_upd) == 1
            assert proxy.snapshot().rtts == 1

            # Failing prepared statement still uses 1 RTT and counts as a prepared hit.
            before_hits = pool.stats().prepared_hits
            proxy.reset()
            with pytest.raises(pgd.errors.UniqueViolationError):
                await pool.execute(ins)
            assert proxy.snapshot().rtts == 1
            assert pool.stats().prepared_hits == before_hits + 1

            # Statement right after stream() flushes stream mode in 1 RTT.
            streamed = [row async for row in pool.stream(q_sel, batch_size=1)]
            assert len(streamed) == 1
            proxy.reset()
            assert (await pool.one(q_sel)).code == "DP1"
            assert proxy.snapshot().rtts == 1

            # Cache eviction (stmt_cache_capacity=2) queues DEALLOCATE; next query stays 1 RTT.
            q_extra = pgd.select(Region).where(Region.region_id > 0).order_by(Region.region_id)
            proxy.reset()
            assert len(await pool.all(q_extra)) >= 1
            assert proxy.snapshot().rtts == 1
            proxy.reset()
            assert (await pool.one(q_sel)).code == "DP1"
            assert proxy.snapshot().rtts == 1
    finally:
        await proxy.close()
