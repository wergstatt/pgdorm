import inspect
from collections.abc import AsyncGenerator, Callable, Iterable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import timedelta
from types import TracebackType
from typing import Literal, Protocol, overload

from pgdorm._pgdorm import RustCompiledQuery, RustExpr, RustPool, RustSession, RustTx
from pgdorm.enums import IsolationLevel, PoolMode, TableLockMode, _require_opt_enum
from pgdorm.model import ColBase, Expr, PartitionBounds, Role, SettingBase, SettingValue, Table, lit
from pgdorm.query import (
    Executable,
    KeyedSeed,
    KeyedStepInput,
    ReadQuery,
    build_keyed_fixpoint_plan,
    compile_lock_table_batch,
    compile_stage_batch,
    compile_statement,
    select_expr,
)
from pgdorm.runtime._advisory import (
    AdvisoryLockKey,
    build_advisory_xact_lock_query,
    build_try_advisory_xact_lock_query,
)
from pgdorm.runtime._executors import (
    _ReadExecutor,
    _WriteExecutor,
    exec_compiled_affected,
    exec_compiled_all,
)
from pgdorm.runtime._keyed import KeyedFixpointResult, execute_keyed_fixpoint
from pgdorm.runtime._pipeline import Pipeline, ReadPipeline
from pgdorm.runtime._shortcuts import compile_create_partitions_batch
from pgdorm.runtime._trace import ExplainPlan


class LocalSettings(Protocol):
    """Covariant mapping view accepting `str` and typed `Setting[T]` GUC keys."""

    def items(self) -> Iterable[tuple[str | SettingBase, SettingValue]]: ...


def _normalize_local_settings(
    local_settings: LocalSettings | None,
) -> list[tuple[str, str]] | None:
    if local_settings is None:
        return None
    out: list[tuple[str, str]] = []
    for key, val in local_settings.items():
        if isinstance(key, SettingBase):
            out.append((key.name, key._encode_raw(val)))
        elif isinstance(key, str):
            if not isinstance(val, str):
                raise TypeError(
                    f"local_settings[{key!r}] expects str, got {type(val).__name__}; "
                    "use pg.setting(name, type) for typed GUC values"
                )
            out.append((key, val))
        else:
            raise TypeError(f"local_settings key must be str or Setting, got {type(key).__name__}")
    return out or None


class _NormalizedSettings:
    """Pre-normalized GUC pairs satisfying `LocalSettings` without re-validating."""

    __slots__ = ("pairs",)

    def __init__(self, pairs: tuple[tuple[str, str], ...]) -> None:
        self.pairs = pairs

    def items(self) -> tuple[tuple[str, str], ...]:
        return self.pairs


def extract_active_role(pairs: Sequence[tuple[str, str]] | None) -> str | None:
    if not pairs:
        return None
    return next((val for key, val in pairs if key.strip().lower() == "role"), None)


async def run_explain_compiled(
    rust: RustPool | RustTx,
    compiled: RustCompiledQuery,
    *,
    disable_seqscan: bool = True,
    analyze: bool = False,
    buffers: bool = False,
    generic_plan: bool = False,
) -> ExplainPlan:
    raw_json = await rust.explain_compiled(
        compiled,
        disable_seqscan=disable_seqscan,
        analyze=analyze,
        buffers=buffers,
        generic_plan=generic_plan,
    )
    return ExplainPlan(compiled.sql, raw_json)


def validate_role(role: object) -> Role:
    if not isinstance(role, Role):
        raise TypeError(
            f"role must be a pg.Role instance, got {type(role).__name__} ({role!r}); "
            "declare roles via pg.Role(...)"
        )
    return role


def prepare_tx_settings(
    local_settings: LocalSettings | None,
    *,
    role: Role | None = None,
) -> _NormalizedSettings | None:
    pairs = _normalize_local_settings(local_settings) or []
    for key, _ in pairs:
        if key.strip().lower() == "role":
            if role is None:
                raise ValueError(
                    "Cannot pass 'role' in local_settings; pass role=pg.Role(...) instead."
                )
            raise ValueError(
                "Cannot combine role=... with a 'role' entry in local_settings; pass role= alone."
            )
    if role is None:
        return _NormalizedSettings(tuple(pairs)) if pairs else None
    validated = validate_role(role)
    return _NormalizedSettings((("role", validated.name), *pairs))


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
        *,
        disable_seqscan: bool = True,
        analyze: bool = False,
        buffers: bool = False,
        generic_plan: bool = False,
    ) -> ExplainPlan:
        if generic_plan and analyze:
            raise ValueError("explain() cannot combine generic_plan=True with analyze=True")
        compiled = self._compile(stmt)
        return await run_explain_compiled(
            self._rust,
            compiled,
            disable_seqscan=disable_seqscan,
            analyze=analyze,
            buffers=buffers,
            generic_plan=generic_plan,
        )

    async def explain(
        self,
        stmt: ReadQuery[object],
        *,
        disable_seqscan: bool = True,
        analyze: bool = False,
        buffers: bool = False,
        generic_plan: bool = False,
    ) -> ExplainPlan:
        """Run `EXPLAIN (FORMAT JSON)` inside this transaction's active role and local settings."""
        return await self._exec_explain(
            stmt,
            disable_seqscan=disable_seqscan,
            analyze=analyze,
            buffers=buffers,
            generic_plan=generic_plan,
        )


class Transaction(_WriteExecutor, ReadTransaction):
    """Read-write transaction with DML, staging, savepoints, on_commit hooks, and pipelines."""

    __slots__ = ("_keyed_tables", "_on_commit_callbacks", "_savepoint_depth")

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
        for cb in callbacks:
            if inspect.isawaitable(res := cb()):
                await res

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
        if_not_exists: bool = False,
    ) -> list[str]:
        """Create multiple partitions of `parent` in a single 1-RTT wire pipeline."""
        self._ensure_open()
        if not specs:
            return []
        queries, sqls = compile_create_partitions_batch(
            parent, specs, if_not_exists=if_not_exists, search_path=self._search_path
        )
        await self._rust.execute_pipeline(queries, commit=False)
        return sqls

    async def lock(
        self,
        *tables: type[Table],
        mode: TableLockMode,
        timeout: str | timedelta | None = None,  # noqa: ASYNC109 — PG SET LOCAL lock_timeout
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

    @overload
    async def stage[T: Table](
        self,
        table: type[T],
        rows: Sequence[T],
        *,
        index_on: Sequence[ColBase] = (),
        analyze: bool = True,
        by_name: Literal[False] = False,
    ) -> None: ...

    @overload
    async def stage[T: Table](
        self,
        table: type[T],
        rows: Sequence[object],
        *,
        index_on: Sequence[ColBase] = (),
        analyze: bool = True,
        by_name: Literal[True],
        exclude: Sequence[ColBase | str] = (),
    ) -> None: ...

    async def stage[T: Table](
        self,
        table: type[T],
        rows: Sequence[object],
        *,
        index_on: Sequence[ColBase] = (),
        analyze: bool = True,
        by_name: bool = False,
        exclude: Sequence[ColBase | str] = (),
    ) -> None:
        self._ensure_open()
        queries = compile_stage_batch(
            table,
            rows,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
            index_on=index_on,
            analyze=analyze,
            by_name=by_name,
            exclude=exclude,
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
        *,
        disable_seqscan: bool = True,
        analyze: bool = False,
        buffers: bool = False,
        generic_plan: bool = False,
    ) -> ExplainPlan:
        """Run `EXPLAIN (FORMAT JSON)` inside this transaction's active role and local settings."""
        return await self._exec_explain(
            stmt,
            disable_seqscan=disable_seqscan,
            analyze=analyze,
            buffers=buffers,
            generic_plan=generic_plan,
        )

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


class Connection:
    """Single physical connection handle passed to `after_connect` callbacks."""

    __slots__ = ("_rust", "_search_path")

    def __init__(self, rust_session: RustSession, *, search_path: str | None = None) -> None:
        self._rust = rust_session
        self._search_path = search_path

    async def all[RetT](self, stmt: Executable[RetT]) -> list[RetT]:
        return await exec_compiled_all(self._rust, stmt, search_path=self._search_path)

    async def execute(self, stmt: Executable[object]) -> int:
        return await exec_compiled_affected(self._rust, stmt, search_path=self._search_path)

    async def set_config(self, setting: str, value: str) -> None:
        expr: Expr[str] = Expr(
            RustExpr.func("set_config", [lit(setting)._rust, lit(value)._rust, lit(False)._rust])
        )
        compiled = compile_statement(select_expr(expr), search_path=self._search_path)
        await self._rust.execute_compiled(compiled)


class _TxContext(AbstractAsyncContextManager[ReadTransaction]):
    """Slotted tx CM shared by `ReadPool` and `Pool`; skips commit after `pipeline(commit=True)`."""

    __slots__ = (
        "_deferrable",
        "_isolation",
        "_local_settings",
        "_max_savepoints",
        "_pool_mode",
        "_read_only",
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
        isolation: IsolationLevel | None,
        read_only: bool,
        deferrable: bool,
        local_settings: LocalSettings | None,
        max_savepoints: int = 64,
    ) -> None:
        _require_opt_enum(isolation, IsolationLevel, param="isolation")
        if deferrable and (isolation is not IsolationLevel.SERIALIZABLE or not read_only):
            raise ValueError(
                "deferrable=True requires isolation=IsolationLevel.SERIALIZABLE and read_only=True"
            )
        self._rust_pool = rust_pool
        self._search_path = search_path
        self._pool_mode = pool_mode
        self._isolation = isolation
        self._read_only = read_only
        self._deferrable = deferrable
        self._local_settings: list[tuple[str, str]] | None = _normalize_local_settings(
            local_settings
        )
        self._max_savepoints = max_savepoints
        self._rust_tx: RustTx | None = None
        self._tx: ReadTransaction | None = None

    async def __aenter__(self) -> ReadTransaction:
        rust_tx = await self._rust_pool.begin(
            isolation=self._isolation,
            read_only=self._read_only,
            deferrable=self._deferrable,
            local_settings=self._local_settings,
            max_savepoints=self._max_savepoints,
        )
        self._rust_tx = rust_tx
        tx_cls: type[ReadTransaction] = ReadTransaction if self._read_only else Transaction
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
        if exc_type is not None:
            if isinstance(tx, Transaction):
                tx._clear_on_commit()
            await rust_tx.rollback()
        else:
            if not (tx is not None and tx._committed):
                await rust_tx.commit()
            if isinstance(tx, Transaction) and tx._on_commit_callbacks:
                await tx._run_on_commit()
