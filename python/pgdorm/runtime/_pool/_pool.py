"""Full read-write PostgreSQL connection pool facade (`Pool`)."""

from collections.abc import Awaitable, Callable, Sequence
from typing import Literal, overload

from pgdorm.enums import JsonMode
from pgdorm.model import Expr, ExprBase, Role, Table
from pgdorm.query import Executable, select_expr
from pgdorm.runtime._exec import (
    MissingErrorArg,
    Pipeline,
    ReadTransaction,
    RowStream,
    Transaction,
    _is_multi_row_capable_dml,
    _TxContext,
    check_one,
    check_one_or_none,
    compile_for_write,
    hydrate_result,
    prepare_tx_settings,
    resolve_tx_options,
    run_atomic_single_dml,
    run_copy_in_standalone,
    run_pool_json,
    run_pool_query,
    run_retry_transaction,
    stream_from_pool,
    unpack_scalar_list,
)
from pgdorm.runtime._pool._read_pool import ReadPool, _PoolDdlMixin
from pgdorm.runtime._pool._scoped import ScopedPool
from pgdorm.runtime._pool._write_shortcuts import _WriteShortcutsMixin
from pgdorm.runtime._primitives import (
    Channel,
    ExplainOptions,
    ExplainPlan,
    ExplainPolicy,
    LocalSettings,
    RetryPolicy,
    TxOptions,
    build_notify_stmt,
    extract_scalar_row,
    resolve_notify,
)


class Pool(_PoolDdlMixin, _WriteShortcutsMixin, ReadPool):
    """Primary async PostgreSQL connection pool supporting read/write queries, DDL, and COPY."""

    __slots__ = ()
    _read_only_pool: bool = False

    def read_only(self) -> ReadPool:
        return ReadPool._from_engine(
            self._engine,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
            owns_pool=False,
            registry=self._registry,
        )

    def as_role(
        self,
        role: Role,
        *,
        local_settings: LocalSettings | None = None,
    ) -> ScopedPool:
        prepared = prepare_tx_settings(local_settings, role=role)
        assert prepared is not None
        return ScopedPool(
            self._engine,
            role=role,
            base_settings=tuple(prepared.items()),
            search_path=self._search_path,
            pool_mode=self._pool_mode,
        )

    async def all[T](self, stmt: Executable[T]) -> list[T]:
        compiled = compile_for_write(stmt, self._search_path)
        res = await run_pool_query(self._engine, stmt, compiled, read_only=False)
        return hydrate_result(res, stmt)

    async def one[T](self, stmt: Executable[T], *, error: MissingErrorArg = None) -> T:
        compiled = compile_for_write(stmt, self._search_path)
        if _is_multi_row_capable_dml(stmt):
            return await run_atomic_single_dml(
                self._engine, stmt, compiled, allow_none=False, error=error
            )
        res = await run_pool_query(self._engine, stmt, compiled, read_only=False)
        return check_one(
            hydrate_result(res, stmt),
            op_tag=compiled.op_tag,
            shape_hash=compiled.shape_hash,
            stmt=stmt,
            error=error,
        )

    async def one_or_none[T](self, stmt: Executable[T]) -> T | None:
        compiled = compile_for_write(stmt, self._search_path)
        if _is_multi_row_capable_dml(stmt):
            return await run_atomic_single_dml(self._engine, stmt, compiled, allow_none=True)
        res = await run_pool_query(self._engine, stmt, compiled, read_only=False)
        return check_one_or_none(
            hydrate_result(res, stmt),
            op_tag=compiled.op_tag,
            shape_hash=compiled.shape_hash,
            stmt=stmt,
        )

    async def scalar[V](self, stmt: Executable[tuple[V]] | Expr[V]) -> V:
        q = select_expr(stmt) if isinstance(stmt, ExprBase) else stmt
        if _is_multi_row_capable_dml(q):
            compiled = compile_for_write(q, self._search_path)
            return await run_atomic_single_dml(
                self._engine, q, compiled, allow_none=False, result_kind="scalar"
            )
        return extract_scalar_row(await self.one(q))

    async def scalar_or_none[V](self, stmt: Executable[tuple[V]] | Expr[V]) -> V | None:
        q = select_expr(stmt) if isinstance(stmt, ExprBase) else stmt
        if _is_multi_row_capable_dml(q):
            compiled = compile_for_write(q, self._search_path)
            return await run_atomic_single_dml(
                self._engine, q, compiled, allow_none=True, result_kind="scalar"
            )
        row = await self.one_or_none(q)
        return None if row is None else extract_scalar_row(row)

    async def scalars[V](self, stmt: Executable[tuple[V]] | Expr[V]) -> list[V]:
        q = select_expr(stmt) if isinstance(stmt, ExprBase) else stmt
        return unpack_scalar_list(await self.all(q))

    async def json(self, stmt: Executable[object], *, mode: JsonMode = JsonMode.SERVER) -> bytes:
        compiled = compile_for_write(stmt, self._search_path)
        out = await run_pool_json(
            self._engine, stmt, compiled, mode=mode, single=False, read_only=False
        )
        assert out is not None
        return out

    async def json_one(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.SERVER
    ) -> bytes:
        if not isinstance(mode, JsonMode):
            raise TypeError(f"mode must be a JsonMode enum member, got {mode!r}")
        compiled = compile_for_write(stmt, self._search_path)
        if _is_multi_row_capable_dml(stmt):
            return await run_atomic_single_dml(
                self._engine, stmt, compiled, allow_none=False, result_kind=mode
            )
        out = await run_pool_json(
            self._engine, stmt, compiled, mode=mode, single=True, allow_none=False, read_only=False
        )
        assert out is not None
        return out

    async def json_one_or_none(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.SERVER
    ) -> bytes | None:
        if not isinstance(mode, JsonMode):
            raise TypeError(f"mode must be a JsonMode enum member, got {mode!r}")
        compiled = compile_for_write(stmt, self._search_path)
        if _is_multi_row_capable_dml(stmt):
            return await run_atomic_single_dml(
                self._engine, stmt, compiled, allow_none=True, result_kind=mode
            )
        return await run_pool_json(
            self._engine, stmt, compiled, mode=mode, single=True, allow_none=True, read_only=False
        )

    def stream[T](self, stmt: Executable[T], *, batch_size: int = 1000) -> RowStream[T]:
        compiled = compile_for_write(stmt, self._search_path)
        return stream_from_pool(
            self._engine, stmt, compiled, batch_size=batch_size, read_only=False
        )

    async def explain(
        self,
        stmt: Executable[object],
        options: ExplainOptions | None = None,
        *,
        policy: ExplainPolicy | None = None,
    ) -> ExplainPlan:
        return await self._exec_explain(stmt, options, policy=policy)

    async def execute(self, stmt: Executable[object]) -> int:
        compiled = compile_for_write(stmt, self._search_path)
        res = await run_pool_query(self._engine, stmt, compiled, read_only=False)
        return res.rows_affected

    async def copy_in(
        self,
        table: type[Table],
        rows: Sequence[object],
        *,
        by_name: bool = False,
        exclude: Sequence[str] | None = None,
    ) -> int:
        return await run_copy_in_standalone(
            self._engine,
            table,
            rows,
            by_name=by_name,
            exclude=exclude,
            search_path=self._search_path,
        )

    async def _notify_impl(self, channel: Channel[object], payload: object = "") -> None:
        ch_name, wire_payload = resolve_notify(channel, payload)
        await self.execute(build_notify_stmt(ch_name, wire_payload))

    @overload
    async def notify(self, channel: Channel[str], payload: str = "") -> None: ...

    @overload
    async def notify[P](self, channel: Channel[P], payload: P) -> None: ...

    async def notify(self, channel: Channel[object], payload: object = "") -> None:
        await self._notify_impl(channel, payload)

    def pipeline(self) -> Pipeline:
        return Pipeline(
            self._engine,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
            read_only=False,
        )

    @overload
    def transaction(
        self,
        options: TxOptions | None = None,
        *,
        read_only: Literal[True],
        role: Role | None = None,
    ) -> _TxContext[ReadTransaction]: ...

    @overload
    def transaction(
        self,
        options: TxOptions | None = None,
        *,
        read_only: Literal[False] | None = None,
        role: Role | None = None,
    ) -> _TxContext[Transaction]: ...

    def _open_tx(
        self,
        options: TxOptions | None = None,
        *,
        read_only: bool | None = None,
        role: Role | None = None,
    ) -> _TxContext[ReadTransaction] | _TxContext[Transaction]:
        resolved = resolve_tx_options(options, read_only=read_only, role=role)
        return _TxContext(
            self._engine,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
            options=resolved,
            read_only=(resolved.read_only is True),
        )

    def transaction(
        self,
        options: TxOptions | None = None,
        *,
        read_only: bool | None = None,
        role: Role | None = None,
    ) -> _TxContext[ReadTransaction] | _TxContext[Transaction]:
        return self._open_tx(options, read_only=read_only, role=role)

    @overload
    async def retry_transaction[R](
        self,
        fn: Callable[[ReadTransaction], Awaitable[R]],
        *,
        retry: RetryPolicy | None = None,
        options: TxOptions | None = None,
        read_only: Literal[True],
        role: Role | None = None,
    ) -> R: ...

    @overload
    async def retry_transaction[R](
        self,
        fn: Callable[[Transaction], Awaitable[R]],
        *,
        retry: RetryPolicy | None = None,
        options: TxOptions | None = None,
        read_only: Literal[False] | None = None,
        role: Role | None = None,
    ) -> R: ...

    async def retry_transaction[R](
        self,
        fn: Callable[..., Awaitable[R]],
        *,
        retry: RetryPolicy | None = None,
        options: TxOptions | None = None,
        read_only: bool | None = None,
        role: Role | None = None,
    ) -> R:
        return await run_retry_transaction(
            lambda: self._open_tx(options, read_only=read_only, role=role),
            fn,
            retry=retry,
        )
