"""Live integration tests for transaction lifecycle, timeouts, and cancellation safety."""

import asyncio
import contextlib
import random
import time
from collections.abc import Awaitable, Callable
from datetime import timedelta

import pytest

import pgdorm as pgd
from pgdorm.runtime import ExplainOptions, TxOptions
from pgdorm.testing import PgContainerInfo, TestDB
from schema.core import StageRegionDepth
from tests.test_support.dorm import Region

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


async def _fail_via_all(tx: pgd.Transaction) -> None:
    await tx.all(pgd.select(Region).where(Region.region_id == 2**70))


async def _fail_via_execute(tx: pgd.Transaction) -> None:
    await tx.execute(pgd.delete(Region).where(Region.region_id == 2**70))


async def _fail_via_pipeline(tx: pgd.Transaction) -> None:
    async with tx.pipeline() as pipe:
        pipe.add(pgd.select(Region).where(Region.region_id == 2**70))


async def _fail_via_stream(tx: pgd.Transaction) -> None:
    async for _ in tx.stream(pgd.select(Region).where(Region.region_id == 2**70)):
        pass


async def _fail_via_explain(tx: pgd.Transaction) -> None:
    await tx.explain(pgd.select(Region).where(Region.region_id == 2**70))


async def _fail_via_copy_in(tx: pgd.Transaction) -> None:
    await tx.copy_in(Region, [Region(region_id=2**70, code="OVF", name="overflow")])


async def _fail_via_set_local(tx: pgd.Transaction) -> None:
    await tx.set_local("role", "postgres")


async def _fail_via_iterate_keyed(tx: pgd.Transaction) -> None:
    seed = (
        pgd.select(Region)
        .columns(Region.region_id, pgd.lit(0).alias("depth"))
        .where(Region.region_id == 2**70)
    )
    await tx.iterate_keyed(
        StageRegionDepth,
        seed=seed,
        step=lambda t: pgd.delete(t).where(t.region_id == 0),
        max_rounds=1,
    )


async def _fail_via_savepoint_inner(tx: pgd.Transaction) -> None:
    async with tx.savepoint():
        await tx.all(pgd.select(Region).where(Region.region_id == 2**70))


async def _fail_via_savepoint_limit(tx: pgd.Transaction) -> None:
    async with tx.savepoint():
        pass


@pytest.mark.parametrize(
    ("code", "starter", "options"),
    [
        ("RB-ALL", _fail_via_all, None),
        ("RB-EXEC", _fail_via_execute, None),
        ("RB-PIPE", _fail_via_pipeline, None),
        ("RB-STRM", _fail_via_stream, None),
        ("RB-EXPL", _fail_via_explain, None),
        ("RB-COPY", _fail_via_copy_in, None),
        ("RB-SETL", _fail_via_set_local, None),
        ("RB-KEYD", _fail_via_iterate_keyed, None),
        ("RB-SPIN", _fail_via_savepoint_inner, None),
        ("RB-SPLM", _fail_via_savepoint_limit, TxOptions(max_savepoints=0)),
    ],
)
async def test_tx_rollback_holds_after_client_side_rejected_first_statement(
    dorm_db: TestDB,
    code: str,
    starter: Callable[[pgd.Transaction], Awaitable[None]],
    options: TxOptions | None,
) -> None:
    """A client-side rejected first statement never leaves subsequent tx writes in autocommit."""

    async def _run_and_rollback() -> None:
        async with dorm_db.transaction(options) as tx:
            with pytest.raises((OverflowError, ValueError, TypeError, pgd.errors.PgdormError)):
                await starter(tx)
            await tx.execute(pgd.insert(Region).values(Region(code=code, name=code)))
            raise RuntimeError("force rollback")

    with pytest.raises(RuntimeError, match="force rollback"):
        await _run_and_rollback()

    surviving = await dorm_db.all(pgd.select(Region).where(Region.code == code))
    assert surviving == []


async def _op_all(tx: pgd.Transaction) -> None:
    await tx.all(pgd.select(Region))


async def _op_insert_many(tx: pgd.Transaction) -> None:
    await tx.insert_many([Region(code="TO-IM", name="locked")])


async def _op_iterate_keyed(tx: pgd.Transaction) -> None:
    seed = pgd.select(Region).columns(Region.region_id, pgd.lit(0).alias("depth"))
    await tx.iterate_keyed(
        StageRegionDepth,
        seed=seed,
        step=lambda t: pgd.delete(t).where(t.region_id == 0),
        max_rounds=2,
    )


async def _op_pipeline(tx: pgd.Transaction) -> None:
    async with tx.pipeline() as pipe:
        pipe.add(pgd.select(Region))


async def _op_pipeline_commit(tx: pgd.Transaction) -> None:
    async with tx.pipeline(commit=True) as pipe:
        pipe.add(pgd.select(Region))


async def _op_copy_in(tx: pgd.Transaction) -> None:
    await tx.copy_in(Region, [Region(code="TO-CP", name="locked")])


async def _op_explain(tx: pgd.Transaction) -> None:
    await tx.explain(pgd.select(Region), ExplainOptions(analyze=True))


async def _op_stream(tx: pgd.Transaction) -> None:
    async for _ in tx.stream(pgd.select(Region), batch_size=1):
        pass


@pytest.mark.parametrize(
    ("op", "expected_exc"),
    [
        (_op_all, pgd.errors.TransactionTimeoutError),
        (_op_insert_many, pgd.errors.TransactionTimeoutError),
        (_op_iterate_keyed, pgd.errors.TransactionTimeoutError),
        (_op_pipeline, pgd.errors.TransactionTimeoutError),
        (_op_pipeline_commit, pgd.errors.OutcomeUnknownError),
        (_op_copy_in, pgd.errors.TransactionTimeoutError),
        (_op_explain, pgd.errors.TransactionTimeoutError),
        (_op_stream, pgd.errors.TransactionTimeoutError),
    ],
)
async def test_tx_timeout_stops_all_tx_methods_on_locked_table_and_recovers_pool(
    dorm_db: TestDB,
    op: Callable[[pgd.Transaction], Awaitable[None]],
    expected_exc: type[BaseException],
) -> None:
    """TxOptions(timeout=...) aborts every tx operation promptly on a locked table."""
    lock_acquired = asyncio.Event()
    release_lock = asyncio.Event()

    async def _hold_table_lock() -> None:
        async with dorm_db.transaction() as lock_tx:
            await lock_tx.lock(
                Region,
                mode=pgd.enums.TableLockMode.ACCESS_EXCLUSIVE,
                nowait=True,
                reason="hold table lock for timeout test",
            )
            lock_acquired.set()
            await release_lock.wait()

    locker = asyncio.create_task(_hold_table_lock())
    await asyncio.wait_for(lock_acquired.wait(), timeout=5.0)
    pool = await pgd.Pool.connect(dorm_db.dsn, max_size=1, search_path="core")
    try:
        t0 = time.monotonic()

        async def _run_timed_tx() -> None:
            async with pool.transaction(TxOptions(timeout=timedelta(milliseconds=250))) as tx:
                await op(tx)

        with pytest.raises(expected_exc):
            await _run_timed_tx()
        elapsed = time.monotonic() - t0
        assert elapsed < 1.5, f"{op!r} took {elapsed:.2f}s despite 0.25s tx timeout"

        # Release the lock and confirm the max_size=1 pool serves queries cleanly.
        release_lock.set()
        await locker
        assert await pool.scalar(pgd.select_expr(pgd.lit(1))) == 1
    finally:
        release_lock.set()
        if not locker.done():
            await locker
        await pool.close()


async def test_iterate_keyed_cancellation_marks_tx_aborted_and_recovers_pool(
    dorm_db: TestDB,
) -> None:
    """Cancelling an in-flight `tx.iterate_keyed()` marks `tx._aborted` and recovers the pool."""
    lock_acquired = asyncio.Event()
    release_lock = asyncio.Event()

    async def _hold_table_lock() -> None:
        async with dorm_db.transaction() as lock_tx:
            await lock_tx.lock(
                Region,
                mode=pgd.enums.TableLockMode.ACCESS_EXCLUSIVE,
                nowait=True,
                reason="hold lock for iterate_keyed cancel test",
            )
            lock_acquired.set()
            await release_lock.wait()

    locker = asyncio.create_task(_hold_table_lock())
    await asyncio.wait_for(lock_acquired.wait(), timeout=5.0)
    pool = await pgd.Pool.connect(dorm_db.dsn, max_size=1, search_path="core")
    observed_aborted = False
    try:

        async def _worker() -> None:
            nonlocal observed_aborted
            async with pool.transaction() as tx:
                try:
                    await _op_iterate_keyed(tx)
                except asyncio.CancelledError:
                    observed_aborted = tx._aborted
                    raise

        task = asyncio.create_task(_worker())
        await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=2.0)
        assert observed_aborted is True

        release_lock.set()
        await locker
        assert await pool.scalar(pgd.select_expr(pgd.lit(7))) == 7
    finally:
        release_lock.set()
        if not locker.done():
            await locker
        await pool.close()


async def _cancel_stress_cycle(pool: pgd.Pool, seq: int, schema_name: str) -> None:
    mode = seq % 4
    if mode == 0:
        with contextlib.suppress(LookupError):
            async with pool.transaction() as tx:
                await tx.execute(
                    pgd.insert(Region).values(Region(code=f"CN{seq % 99999:05d}", name="rb"))
                )
                raise LookupError("trigger rollback")
    elif mode == 1:
        async with pool.transaction() as tx:
            await tx.scalar(pgd.select_expr(pgd.lit(seq)))
            with contextlib.suppress(LookupError):
                async with tx.savepoint():
                    await tx.execute(
                        pgd.insert(Region).values(Region(code=f"SP{seq % 99999:05d}", name="sp"))
                    )
                    raise LookupError("trigger savepoint rollback")
    elif mode == 2:
        async with pool.transaction() as tx:
            async for _ in tx.stream(pgd.select(Region), batch_size=2):
                break
    else:
        await pool.create_schema(schema_name, if_not_exists=True)


async def test_random_cancellation_during_rollback_savepoint_stream_and_ddl_never_swallows(
    dorm_db: TestDB,
) -> None:
    """Cancelling a worker across tx rollbacks, savepoints, streams, and DDL always cancels it."""
    rng = random.Random(2026)  # noqa: S311 — deterministic test seed
    suffix = (dorm_db.schema or "public")[-8:]
    schema_name = f"cancel_ddl_{suffix}"
    pool = await pgd.Pool.connect(dorm_db.dsn, max_size=4, search_path="core")
    try:

        async def _worker() -> None:
            seq = 0
            while True:
                await _cancel_stress_cycle(pool, seq, schema_name)
                seq += 1

        for _ in range(60):
            task = asyncio.create_task(_worker())
            await asyncio.sleep(rng.uniform(0.0002, 0.008))
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=3.0)

        assert pool.stats().connections_in_use == 0
        vals = await asyncio.gather(*(pool.scalar(pgd.select_expr(pgd.lit(i))) for i in range(8)))
        assert vals == list(range(8))
    finally:
        with contextlib.suppress(Exception):
            await pool.drop_schema(schema_name, if_exists=True, cascade=True)
        await pool.close()


async def test_asyncio_timeout_around_transaction_always_raises_timeout_error(
    dorm_db: TestDB,
) -> None:
    """`asyncio.timeout` around a rolling-back transaction always exits with `TimeoutError`."""
    pool = await pgd.Pool.connect(dorm_db.dsn, max_size=2, search_path="core")
    try:

        async def _timed_loop() -> None:
            async with asyncio.timeout(0.02):
                while True:
                    with contextlib.suppress(LookupError):
                        async with pool.transaction() as tx:
                            await tx.scalar(pgd.select_expr(pgd.func("pg_sleep", 0.003)))
                            with contextlib.suppress(LookupError):
                                async with tx.savepoint():
                                    await tx.scalar(pgd.select_expr(pgd.lit(1)))
                                    raise LookupError("sp")
                            raise LookupError("tx")

        for _ in range(15):
            with pytest.raises(TimeoutError):
                await _timed_loop()
        assert pool.stats().connections_in_use == 0
        assert await pool.scalar(pgd.select_expr(pgd.lit(99))) == 99
    finally:
        await pool.close()


class _CommitDelayProxy:
    """TCP proxy delaying PostgreSQL COMMIT frames or closing right after COMMIT reply."""

    def __init__(self, host: str, port: int) -> None:
        self._host = host
        self._port = port
        self.delay_commit_s: float = 0.0
        self.close_after_commit_reply: bool = False
        self._server: asyncio.Server | None = None
        self.port: int = 0

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    def rewrite_dsn(self, dsn: str, pg_info: PgContainerInfo) -> str:
        from urllib.parse import urlsplit, urlunsplit

        parts = urlsplit(dsn)
        return urlunsplit(
            (
                parts.scheme,
                f"{pg_info.user}:{pg_info.password}@127.0.0.1:{self.port}",
                parts.path,
                parts.query,
                parts.fragment,
            )
        )

    async def _c2s(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while chunk := await reader.read(65536):
                writer.write(chunk)
                await writer.drain()
        except OSError:
            pass
        finally:
            writer.close()

    async def _s2c(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while chunk := await reader.read(65536):
                if self.delay_commit_s > 0.0 and b"COMMIT\x00" in chunk:
                    await asyncio.sleep(self.delay_commit_s)
                writer.write(chunk)
                await writer.drain()
                if self.close_after_commit_reply and b"COMMIT\x00" in chunk:
                    writer.close()
                    return
        except OSError:
            pass
        finally:
            writer.close()

    async def _handle(self, c_reader: asyncio.StreamReader, c_writer: asyncio.StreamWriter) -> None:
        u_reader, u_writer = await asyncio.open_connection(self._host, self._port)
        await asyncio.gather(self._c2s(c_reader, u_writer), self._s2c(u_reader, c_writer))


async def test_cancellation_during_commit_runs_on_commit_callbacks_live(
    dorm_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    """Cancellation/timeout during COMMIT or callback 1 runs all on_commit callbacks if stored."""
    if pg_info.pgbouncer:
        return
    proxy = _CommitDelayProxy(pg_info.host, pg_info.port)
    await proxy.start()
    pool = await pgd.Pool.connect(
        proxy.rewrite_dsn(dorm_db.dsn, pg_info),
        max_size=2,
        search_path="core",
        pool_mode=pgd.enums.PoolMode.DIRECT,
    )
    try:
        # 1. asyncio.timeout firing during delayed COMMIT still runs callbacks and adds note.
        proxy.delay_commit_s = 0.25
        cb_timeout: list[str] = []

        async def _timeout_commit() -> None:
            async with asyncio.timeout(0.1), pool.transaction() as tx:
                await tx.insert(Region(code="CM-TO1", name="timeout-commit"))
                tx.on_commit(lambda: cb_timeout.append("c1"))
                tx.on_commit(lambda: cb_timeout.append("c2"))

        with pytest.raises(TimeoutError) as to_exc:
            await _timeout_commit()
        assert cb_timeout == ["c1", "c2"]
        assert await dorm_db.one_or_none(pgd.select(Region).where(Region.code == "CM-TO1"))
        cause = to_exc.value.__cause__
        assert cause is not None
        assert "the transaction was committed" in getattr(cause, "__notes__", [])

        # 2. Sibling failure in asyncio.TaskGroup cancelling COMMIT still runs all callbacks.
        cb_tg: list[str] = []

        async def _tg_commit() -> None:
            async with pool.transaction() as tx:
                await tx.insert(Region(code="CM-TG1", name="taskgroup-commit"))
                tx.on_commit(lambda: cb_tg.append("tg1"))
                tx.on_commit(lambda: cb_tg.append("tg2"))

        async def _tg_boom() -> None:
            await asyncio.sleep(0.08)
            raise ValueError("sibling failed")

        async def _run_tg() -> None:
            async with asyncio.TaskGroup() as tg:
                tg.create_task(_tg_commit())
                tg.create_task(_tg_boom())

        with pytest.raises(ExceptionGroup):
            await _run_tg()
        assert cb_tg == ["tg1", "tg2"]
        assert await dorm_db.one_or_none(pgd.select(Region).where(Region.code == "CM-TG1"))

        # 3. retry_transaction with asyncio.timeout firing during COMMIT still runs callbacks.
        cb_retry: list[str] = []

        async def _retry_fn(tx: pgd.Transaction) -> None:
            await tx.insert(Region(code="CM-RT1", name="retry-commit"))
            tx.on_commit(lambda: cb_retry.append("rt1"))

        async def _run_timed_retry() -> None:
            async with asyncio.timeout(0.1):
                await pool.retry_transaction(_retry_fn)

        with pytest.raises(TimeoutError):
            await _run_timed_retry()
        assert cb_retry == ["rt1"]
        assert await dorm_db.one_or_none(pgd.select(Region).where(Region.code == "CM-RT1"))

        # 4. Timeout during callback 1 of 2 still runs callback 2 cleanly.
        proxy.delay_commit_s = 0.0
        cb_two: list[str] = []

        async def _slow_cb1() -> None:
            await asyncio.sleep(0.18)
            cb_two.append("cb1")

        async def _run_cb_timeout() -> None:
            async with asyncio.timeout(0.08), pool.transaction() as tx:
                await tx.insert(Region(code="CM-CB1", name="cb-timeout"))
                tx.on_commit(_slow_cb1)
                tx.on_commit(lambda: cb_two.append("cb2"))

        with pytest.raises(TimeoutError):
            await _run_cb_timeout()
        assert cb_two == ["cb1", "cb2"]
        assert await dorm_db.one_or_none(pgd.select(Region).where(Region.code == "CM-CB1"))

        # 5. Server closes connection immediately after COMMIT reply -> succeeds and runs callbacks.
        proxy.close_after_commit_reply = True
        cb_eof: list[str] = []
        async with pool.transaction() as tx:
            await tx.insert(Region(code="CM-EOF", name="eof-after-commit"))
            tx.on_commit(lambda: cb_eof.append("eof_ok"))
        assert cb_eof == ["eof_ok"]
        assert await dorm_db.one_or_none(pgd.select(Region).where(Region.code == "CM-EOF"))
        assert pool.stats().connections_in_use == 0
    finally:
        await pool.close()
        await proxy.stop()
