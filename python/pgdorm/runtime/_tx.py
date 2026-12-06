import inspect
from collections.abc import AsyncGenerator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from types import TracebackType
from typing import Literal, cast, overload

from pgdorm._pgdorm import RustExpr, RustSession, RustTx
from pgdorm.enums import PoolMode
from pgdorm.model import ColBase, Expr, Table
from pgdorm.query import (
    Executable,
    compile_stage_batch,
    compile_statement,
    func,
    hydration_target,
    select_expr,
)
from pgdorm.runtime._executors import _ReadExecutor, _WriteExecutor
from pgdorm.runtime._pipeline import Pipeline


class _PipelineContext(AbstractAsyncContextManager[Pipeline]):
    """Slotted async context manager avoiding `@asynccontextmanager` generator overhead."""

    __slots__ = ("_commit", "_owner_tx", "_pipe")

    def __init__(self, pipe: Pipeline, *, owner_tx: Transaction | None = None) -> None:
        self._pipe = pipe
        self._owner_tx = owner_tx
        self._commit = pipe._commit

    async def __aenter__(self) -> Pipeline:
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


class ReadTransaction(_ReadExecutor):
    """Read-only transaction (`BEGIN READ ONLY`); writes fail statically and on the server."""

    __slots__ = ("_pool_mode", "_rust", "_search_path")

    def __init__(
        self,
        rust_tx: RustTx,
        *,
        search_path: str | None = None,
        pool_mode: PoolMode = PoolMode.DIRECT,
    ) -> None:
        self._rust: RustTx = rust_tx
        self._search_path = search_path
        self._pool_mode: PoolMode = pool_mode


class Transaction(_WriteExecutor, ReadTransaction):
    """Read-write transaction with DML, staging, savepoints, on_commit hooks, and pipelines."""

    __slots__ = ("_committed", "_on_commit_callbacks")

    def __init__(
        self,
        rust_tx: RustTx,
        *,
        search_path: str | None = None,
        pool_mode: PoolMode = PoolMode.DIRECT,
    ) -> None:
        super().__init__(rust_tx, search_path=search_path, pool_mode=pool_mode)
        self._committed = False
        self._on_commit_callbacks: list[Callable[[], object]] = []

    def on_commit(self, callback: Callable[[], object]) -> None:
        """Register a sync or async callback invoked after the outermost transaction commits."""
        self._on_commit_callbacks.append(callback)

    async def _run_on_commit(self) -> None:
        callbacks, self._on_commit_callbacks = list(self._on_commit_callbacks), []
        for cb in callbacks:
            if inspect.isawaitable(res := cb()):
                await res

    def _clear_on_commit(self) -> None:
        self._on_commit_callbacks.clear()

    async def advisory_xact_lock(self, key: str) -> None:
        """Acquire a transaction-scoped PostgreSQL advisory lock (PgBouncer-safe)."""
        compiled = self._compile(select_expr(func("pg_advisory_xact_lock", func("hashtext", key))))
        await self._rust.execute_compiled(compiled)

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

    def pipeline(self, *, commit: bool = False) -> AbstractAsyncContextManager[Pipeline]:
        pipe = Pipeline(
            self._rust, search_path=self._search_path, pool_mode=self._pool_mode, commit=commit
        )
        return _PipelineContext(pipe, owner_tx=self)

    @asynccontextmanager
    async def savepoint(self) -> AsyncGenerator[str]:
        mark = len(self._on_commit_callbacks)
        name = await self._rust.savepoint()
        try:
            yield name
        except BaseException:
            del self._on_commit_callbacks[mark:]
            await self._rust.rollback_to_savepoint(name)
            raise
        else:
            await self._rust.release_savepoint(name)


class Connection:
    """Single physical connection handle passed to `after_connect` callbacks."""

    __slots__ = ("_rust", "_search_path")

    def __init__(self, rust_session: RustSession, *, search_path: str | None = None) -> None:
        self._rust = rust_session
        self._search_path = search_path

    async def all[RetT](self, stmt: Executable[RetT]) -> list[RetT]:
        compiled = compile_statement(stmt, search_path=self._search_path)
        rows, _ = await self._rust.execute_compiled(compiled, hydrate_cls=hydration_target(stmt))
        # typing-boundary: Rust FFI hydrates runtime hydrate_cls into RetT
        return cast(list[RetT], rows)

    async def execute(self, stmt: Executable[object]) -> int:
        compiled = compile_statement(stmt, search_path=self._search_path)
        _, affected = await self._rust.execute_compiled(compiled)
        return affected

    async def set_config(self, setting: str, value: str) -> None:
        """Apply a session-scoped GUC setting once when a physical connection opens."""
        args = [
            RustExpr.param(setting, "text"),
            RustExpr.param(value, "text"),
            RustExpr.param(False, "bool"),
        ]
        await self.execute(select_expr(Expr(RustExpr.func("set_config", args))))
