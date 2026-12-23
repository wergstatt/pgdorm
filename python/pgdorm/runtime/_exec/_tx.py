import inspect
from collections.abc import AsyncGenerator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import timedelta
from types import TracebackType
from typing import ClassVar, Self

from pgdorm._pgdorm import RustPool, RustTx
from pgdorm.enums import PoolMode, TableLockMode
from pgdorm.model import PartitionBounds, PgdormError, Table
from pgdorm.query import Executable, KeyedSeed, KeyedStepInput, ReadQuery, StageOptions
from pgdorm.query._internal import (
    build_keyed_fixpoint_plan,
    compile_lock_table_batch,
    compile_stage_batch,
)
from pgdorm.runtime._exec._keyed import KeyedFixpointResult, execute_keyed_fixpoint
from pgdorm.runtime._exec._pipeline import Pipeline
from pgdorm.runtime._exec._pipeline_read import ReadPipeline
from pgdorm.runtime._exec._read_executor import _ReadExecutor
from pgdorm.runtime._exec._tx_settings import (
    _DEFAULT_EXPLAIN_OPTIONS,
    _DEFAULT_TX_OPTIONS,
    ExplainOptions,
    TxOptions,
    _normalize_local_settings,
    _NormalizedSettings,
    extract_active_role,
    prepare_tx_settings,
    run_explain_compiled,
    tx_timeout_pairs,
)
from pgdorm.runtime._exec._write_executor import _WriteExecutor
from pgdorm.runtime._primitives import (
    AdvisoryLockKey,
    build_advisory_xact_lock_query,
    build_try_advisory_xact_lock_query,
    compile_create_partitions_batch,
    compile_verify_partitions_query,
    verify_partition_rows,
)
lazy from pgdorm.runtime._primitives import ExplainPlan

_DEFAULT_STAGE_OPTIONS = StageOptions()


class OnCommitError(PgdormError, ExceptionGroup[Exception]):
    """Raised when one or more `tx.on_commit(...)` callbacks fail after COMMIT succeeded."""

    def derive(self, excs: Sequence[Exception]) -> Self:
        return type(self)(self.message, list(excs))


class _PipelineContext[P: ReadPipeline](AbstractAsyncContextManager[P]):
    """Slotted async context manager avoiding `@asynccontextmanager` generator overhead."""

    __slots__ = ("_commit", "_owner_tx", "_pipe")

    def __init__(self, pipe: P, *, owner_tx: ReadTransaction | None = None) -> None:
        self._pipe = pipe
        self._owner_tx = owner_tx
        self._commit = pipe._commit

    async def __aenter__(self) -> P:
        if self._owner_tx is not None:
            self._owner_tx._ensure_open()
            if (
                self._commit
                and isinstance(self._owner_tx, Transaction)
                and self._owner_tx._savepoint_depth > 0
            ):
                raise RuntimeError(
                    "Cannot use pipeline(commit=True) inside an active savepoint(); "
                    "release or roll back the savepoint first."
                )
        return self._pipe

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if exc_type is None:
            await self._pipe._finish()
            if self._commit and self._owner_tx is not None:
                self._owner_tx._committed = True
        else:
            await self._pipe._abort()


class ReadTransaction(_ReadExecutor):
    """Read-only transaction (`BEGIN READ ONLY`); writes fail statically and on the server."""

    __slots__ = ("_active_role", "_committed", "_pool_mode", "_rust", "_search_path")

    def __init__(
        self,
        rust_tx: RustTx,
        *,
        search_path: str | None = None,
        pool_mode: PoolMode = PoolMode.DIRECT,
        active_role: str | None = None,
    ) -> None:
        self._rust: RustTx = rust_tx
        self._search_path = search_path
        self._pool_mode: PoolMode = pool_mode
        self._active_role: str | None = active_role
        self._committed = False

    @property
    def search_path(self) -> str | None:
        return self._search_path

    def _ensure_open(self) -> None:
        if self._committed:
            raise RuntimeError("Transaction has already committed via pipeline(commit=True).")

    def pipeline(self, *, commit: bool = False) -> AbstractAsyncContextManager[ReadPipeline]:
        pipe = ReadPipeline(
            self._rust,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
            commit=commit,
            active_role=self._active_role,
        )
        return _PipelineContext(pipe, owner_tx=self)

    async def _exec_explain(
        self,
        stmt: Executable[object],
        options: ExplainOptions = _DEFAULT_EXPLAIN_OPTIONS,
    ) -> ExplainPlan:
        if not isinstance(options, ExplainOptions):
            raise TypeError(
                f"explain(options=...) expects an ExplainOptions instance, "
                f"got {type(options).__name__}"
            )
        if options.local_settings is not None or options.role is not None:
            raise ValueError(
                "Transaction.explain() inherits the active transaction's role and local_settings; "
                "omit local_settings and role from ExplainOptions."
            )
        compiled = self._compile(stmt)
        return await run_explain_compiled(self._rust, compiled, options)

    async def explain(
        self,
        stmt: ReadQuery[object],
        options: ExplainOptions = _DEFAULT_EXPLAIN_OPTIONS,
    ) -> ExplainPlan:
        """Run `EXPLAIN (FORMAT JSON)` inside this transaction's active role and local settings."""
        return await self._exec_explain(stmt, options)


class Transaction(_WriteExecutor, ReadTransaction):
    """Read-write transaction with DML, staging, savepoints, on_commit hooks, and pipelines."""

    __slots__ = ("_keyed_tables", "_on_commit_callbacks", "_savepoint_depth")
    _in_transaction: ClassVar[bool] = True

    def __init__(
        self,
        rust_tx: RustTx,
        *,
        search_path: str | None = None,
        pool_mode: PoolMode = PoolMode.DIRECT,
        active_role: str | None = None,
    ) -> None:
        super().__init__(
            rust_tx, search_path=search_path, pool_mode=pool_mode, active_role=active_role
        )
        self._keyed_tables: set[str] = set()
        self._on_commit_callbacks: list[Callable[[], object]] = []
        self._savepoint_depth = 0

    def on_commit(self, callback: Callable[[], object]) -> None:
        """Register a sync or async callback invoked after the outermost transaction commits."""
        self._ensure_open()
        self._on_commit_callbacks.append(callback)

    async def _run_on_commit(self) -> None:
        callbacks, self._on_commit_callbacks = list(self._on_commit_callbacks), []
        errors: list[Exception] = []
        for cb in callbacks:
            try:
                if inspect.isawaitable(res := cb()):
                    await res
            except Exception as exc:  # noqa: BLE001 — aggregate all callback failures
                errors.append(exc)
        if errors:
            raise OnCommitError(
                f"{len(errors)} on_commit callback(s) failed after transaction committed",
                errors,
            )

    def _clear_on_commit(self) -> None:
        self._on_commit_callbacks.clear()

    async def advisory_xact_lock(self, key: AdvisoryLockKey, *, shared: bool = False) -> None:
        """Acquire a transaction-scoped PostgreSQL advisory lock (PgBouncer-safe)."""
        compiled = self._compile(build_advisory_xact_lock_query(key, shared=shared))
        await self._rust.execute_compiled(compiled)

    async def try_advisory_xact_lock(self, key: AdvisoryLockKey, *, shared: bool = False) -> bool:
        """Try to acquire a transaction-scoped PostgreSQL advisory lock without blocking."""
        compiled = self._compile(build_try_advisory_xact_lock_query(key, shared=shared))
        rows, _ = await self._rust.execute_compiled(compiled)
        row = rows[0]
        assert isinstance(row, tuple)
        return bool(row[0])

    async def create_partitions(
        self,
        parent: type[Table],
        specs: Sequence[tuple[str, PartitionBounds]],
        *,
        if_not_exists: bool = True,
    ) -> list[str]:
        """Create multiple partitions of `parent` in a single 1-RTT wire pipeline."""
        self._ensure_open()
        if not specs:
            return []
        queries, sqls = compile_create_partitions_batch(
            parent, specs, if_not_exists=if_not_exists, search_path=self._search_path
        )
        if if_not_exists:
            queries.append(
                compile_verify_partitions_query(parent, specs, search_path=self._search_path)
            )
            results = await self._rust.execute_pipeline(queries, commit=False)
            verify_partition_rows(parent, specs, results[-1][0])
            return sqls
        await self._rust.execute_pipeline(queries, commit=False)
        return sqls

    async def lock(
        self,
        *tables: type[Table],
        mode: TableLockMode,
        timeout: float | timedelta | None = None,  # noqa: ASYNC109 — PG SET LOCAL lock_timeout
        nowait: bool = False,
        reason: str | None = None,
    ) -> None:
        """Acquire deterministic transaction-scoped table lock(s) with bounded wait (1 RTT)."""
        self._ensure_open()
        queries = compile_lock_table_batch(
            tables,
            mode=mode,
            timeout=timeout,
            nowait=nowait,
            reason=reason,
            search_path=self._search_path,
        )
        await self._rust.execute_pipeline(queries, commit=False)

    async def stage[T: Table](
        self,
        table: type[T],
        rows: Sequence[object],
        options: StageOptions = _DEFAULT_STAGE_OPTIONS,
    ) -> None:
        self._ensure_open()
        queries = compile_stage_batch(
            table,
            rows,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
            options=options,
        )
        await self._rust.execute_pipeline(queries, commit=False)

    async def iterate_keyed[T: Table](
        self,
        state_table: type[T],
        *,
        seed: KeyedSeed | None = None,
        step: KeyedStepInput[T],
        max_rounds: int = 64,
    ) -> KeyedFixpointResult[T]:
        """Run pure-SQL keyed fixpoint recursion (`USING KEY` semantics) in `pg_temp`."""
        self._ensure_open()
        tbl_name = (
            state_table.__pg_table__
            if isinstance(state_table, type) and issubclass(state_table, Table)
            else ""
        )
        already_created = tbl_name in self._keyed_tables
        reset_existing = seed is not None and already_created
        plan = build_keyed_fixpoint_plan(
            state_table,
            seed=seed,
            step=step,
            pool_mode=self._pool_mode,
            create_ddl=not already_created,
            reset_existing=reset_existing,
        )
        result = await execute_keyed_fixpoint(
            self._rust,
            plan,
            max_rounds=max_rounds,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
        )
        self._keyed_tables.add(state_table.__pg_table__)
        return result

    def pipeline(self, *, commit: bool = False) -> AbstractAsyncContextManager[Pipeline]:
        pipe = Pipeline(
            self._rust,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
            commit=commit,
            active_role=self._active_role,
        )
        return _PipelineContext(pipe, owner_tx=self)

    async def explain(
        self,
        stmt: Executable[object],
        options: ExplainOptions = _DEFAULT_EXPLAIN_OPTIONS,
    ) -> ExplainPlan:
        """Run `EXPLAIN (FORMAT JSON)` inside this transaction's active role and local settings."""
        return await self._exec_explain(stmt, options)

    @asynccontextmanager
    async def savepoint(self) -> AsyncGenerator[str]:
        self._ensure_open()
        mark = len(self._on_commit_callbacks)
        name = await self._rust.savepoint()
        self._savepoint_depth += 1
        try:
            yield name
        except BaseException:
            del self._on_commit_callbacks[mark:]
            await self._rust.rollback_to_savepoint(name)
            raise
        else:
            await self._rust.release_savepoint(name)
        finally:
            self._savepoint_depth -= 1


class _TxContext(AbstractAsyncContextManager[ReadTransaction]):
    """Slotted tx CM shared by `ReadPool` and `Pool`; skips commit after `pipeline(commit=True)`."""

    __slots__ = (
        "_local_settings",
        "_options",
        "_pool_mode",
        "_rust_pool",
        "_rust_tx",
        "_search_path",
        "_tx",
    )

    def __init__(
        self,
        rust_pool: RustPool,
        *,
        search_path: str | None,
        pool_mode: PoolMode,
        options: TxOptions = _DEFAULT_TX_OPTIONS,
    ) -> None:
        self._rust_pool = rust_pool
        self._search_path = search_path
        self._pool_mode = pool_mode
        self._options = options
        if isinstance(options.local_settings, _NormalizedSettings):
            self._local_settings: list[tuple[str, str]] | None = _normalize_local_settings(
                options.local_settings
            )
        else:
            prepared = prepare_tx_settings(
                options.local_settings, role=options.role, timeouts=tx_timeout_pairs(options)
            )
            self._local_settings = _normalize_local_settings(prepared)
        self._rust_tx: RustTx | None = None
        self._tx: ReadTransaction | None = None

    async def __aenter__(self) -> ReadTransaction:
        opts = self._options
        rust_tx = await self._rust_pool.begin(
            isolation=opts.isolation,
            read_only=opts.read_only,
            deferrable=opts.deferrable,
            local_settings=self._local_settings,
            max_savepoints=opts.max_savepoints,
        )
        self._rust_tx = rust_tx
        tx_cls: type[ReadTransaction] = ReadTransaction if opts.read_only else Transaction
        active_role = extract_active_role(self._local_settings)
        tx = tx_cls(
            rust_tx,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
            active_role=active_role,
        )
        self._tx = tx
        return tx

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        rust_tx = self._rust_tx
        tx = self._tx
        assert rust_tx is not None
        assert tx is not None
        if exc_type is not None:
            if isinstance(tx, Transaction):
                tx._clear_on_commit()
            await rust_tx.rollback()
        else:
            if not tx._committed:
                await rust_tx.commit()
                tx._committed = True
            if isinstance(tx, Transaction) and tx._on_commit_callbacks:
                await tx._run_on_commit()
