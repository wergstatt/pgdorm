"""Zero-cost slotted read-write scoped pool view (`ScopedPool`)."""

from collections.abc import Awaitable, Callable, Sequence
from typing import Literal, overload

from pgdorm._compat import frozendict
from pgdorm.enums import JsonMode, PoolMode
from pgdorm.model import BoundCol, Col, Expr, ExprBase, Role, Table
from pgdorm.query import CompiledQuery, Executable, PreparedQuery, ReadQuery, Select, select_expr
from pgdorm.runtime._exec import (
    MissingErrorArg,
    Pipeline,
    ReadPipeline,
    ReadTransaction,
    RowStream,
    Transaction,
    _is_multi_row_capable_dml,
    _TxContext,
    check_one,
    check_one_or_none,
    compile_for_pool,
    compile_for_write,
    hydrate_result,
    merge_scoped_settings,
    prepare_scoped_tx_options,
    run_atomic_single_dml,
    run_copy_in_standalone,
    run_explain_on_conn,
    run_pool_json,
    run_pool_query,
    run_retry_transaction,
    stream_from_pool,
    unpack_scalar_list,
)
from pgdorm.runtime._pool._write_shortcuts import _WriteShortcutsMixin
from pgdorm.runtime._primitives import (
    MISSING_ARG,
    Channel,
    ExplainOptions,
    ExplainPlan,
    ExplainPolicy,
    PgKeyValue,
    PgWireError,
    PoolEngine,
    RetryPolicy,
    Trace,
    TxOptions,
    build_notify_stmt,
    extract_scalar_row,
    hydrate_rows,
    prepare_exists_query,
    prepare_get_query,
    resolve_notify,
    translate_wire_error,
)

_MISSING = MISSING_ARG


class ScopedReadPool:
    """Zero-cost slotted read-only pool view executing every operation under a fixed pg.Role."""

    __slots__ = ("_base_settings", "_engine", "_pool_mode", "_role", "_search_path")
    _read_only_pool: bool = True

    def __init__(
        self,
        engine: PoolEngine,
        *,
        role: Role,
        base_settings: tuple[tuple[str, str], ...],
        search_path: str | None,
        pool_mode: PoolMode,
    ) -> None:
        self._engine = engine
        self._role = role
        self._base_settings = base_settings
        self._search_path = search_path
        self._pool_mode = pool_mode

    @property
    def role(self) -> Role:
        return self._role

    @property
    def local_settings(self) -> frozendict[str, str]:
        return frozendict(self._base_settings)

    @property
    def pool_mode(self) -> PoolMode:
        return self._pool_mode

    @property
    def search_path(self) -> str | None:
        return self._search_path

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(role={self._role.name!r}, mode={self._pool_mode.value!r}, "
            f"dsn={self._engine.redacted_dsn!r})"
        )

    def compile(self, stmt: Executable[object] | PreparedQuery[object]) -> CompiledQuery:
        return compile_for_pool(stmt, self._search_path)

    def _compile(self, stmt: Executable[object] | PreparedQuery[object]) -> CompiledQuery:
        return compile_for_pool(stmt, self._search_path)

    def trace(self) -> Trace:
        return Trace(self._engine.pool_id)

    async def all[T](self, stmt: ReadQuery[T]) -> list[T]:
        compiled = compile_for_pool(stmt, self._search_path)
        res = await run_pool_query(
            self._engine, stmt, compiled, read_only=True, local_settings=self._base_settings
        )
        return hydrate_result(res, stmt)

    async def one[T](self, stmt: ReadQuery[T], *, error: MissingErrorArg = None) -> T:
        compiled = compile_for_pool(stmt, self._search_path)
        res = await run_pool_query(
            self._engine, stmt, compiled, read_only=True, local_settings=self._base_settings
        )
        return check_one(
            hydrate_result(res, stmt),
            op_tag=compiled.op_tag,
            shape_hash=compiled.shape_hash,
            stmt=stmt,
            error=error,
        )

    async def one_or_none[T](self, stmt: ReadQuery[T]) -> T | None:
        compiled = compile_for_pool(stmt, self._search_path)
        res = await run_pool_query(
            self._engine, stmt, compiled, read_only=True, local_settings=self._base_settings
        )
        return check_one_or_none(
            hydrate_result(res, stmt),
            op_tag=compiled.op_tag,
            shape_hash=compiled.shape_hash,
            stmt=stmt,
        )

    async def scalar[V](self, stmt: ReadQuery[tuple[V]] | Expr[V]) -> V:
        q = select_expr(stmt) if isinstance(stmt, ExprBase) else stmt
        return extract_scalar_row(await self.one(q))

    async def scalar_or_none[V](self, stmt: ReadQuery[tuple[V]] | Expr[V]) -> V | None:
        q = select_expr(stmt) if isinstance(stmt, ExprBase) else stmt
        row = await self.one_or_none(q)
        return None if row is None else extract_scalar_row(row)

    async def scalars[V](self, stmt: ReadQuery[tuple[V]] | Expr[V]) -> list[V]:
        q = select_expr(stmt) if isinstance(stmt, ExprBase) else stmt
        return unpack_scalar_list(await self.all(q))

    async def json(self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.SERVER) -> bytes:
        compiled = compile_for_pool(stmt, self._search_path)
        out = await run_pool_json(
            self._engine,
            stmt,
            compiled,
            mode=mode,
            single=False,
            read_only=True,
            local_settings=self._base_settings,
        )
        assert out is not None
        return out

    async def json_one(self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.SERVER) -> bytes:
        compiled = compile_for_pool(stmt, self._search_path)
        out = await run_pool_json(
            self._engine,
            stmt,
            compiled,
            mode=mode,
            single=True,
            allow_none=False,
            read_only=True,
            local_settings=self._base_settings,
        )
        assert out is not None
        return out

    async def json_one_or_none(
        self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.SERVER
    ) -> bytes | None:
        compiled = compile_for_pool(stmt, self._search_path)
        return await run_pool_json(
            self._engine,
            stmt,
            compiled,
            mode=mode,
            single=True,
            allow_none=True,
            read_only=True,
            local_settings=self._base_settings,
        )

    @overload
    async def get[T: Table](self, target: type[T], pk_value: PgKeyValue) -> T | None: ...

    @overload
    async def get[T: Table, V](self, target: BoundCol[T, V], pk_value: V) -> T | None: ...

    async def get(self, target: object, pk_value: object) -> object:
        tbl, stmt, compiled = prepare_get_query(target, pk_value, search_path=self._search_path)
        res = await run_pool_query(
            self._engine, stmt, compiled, read_only=True, local_settings=self._base_settings
        )
        rows = hydrate_rows(res.rows, res.columns, target=tbl)
        return check_one_or_none(rows, op_tag=compiled.op_tag, shape_hash=compiled.shape_hash)

    @overload
    async def exists(self, target: Select[object]) -> bool: ...

    @overload
    async def exists(self, target: type[Table], pk_value: PgKeyValue) -> bool: ...

    @overload
    async def exists[T: Table, V](self, target: BoundCol[T, V], pk_value: V) -> bool: ...

    @overload
    async def exists[V](self, target: Col[V], pk_value: V) -> bool: ...

    async def exists(self, target: object, value: object = _MISSING) -> bool:
        stmt, compiled = prepare_exists_query(
            target,
            None if value is _MISSING else value,
            has_value=(value is not _MISSING),
            search_path=self._search_path,
        )
        res = await run_pool_query(
            self._engine, stmt, compiled, read_only=True, local_settings=self._base_settings
        )
        return bool(extract_scalar_row(hydrate_rows(res.rows, res.columns)[0]))

    def stream[T](self, stmt: ReadQuery[T], *, batch_size: int = 1000) -> RowStream[T]:
        compiled = compile_for_pool(stmt, self._search_path)
        return stream_from_pool(
            self._engine,
            stmt,
            compiled,
            batch_size=batch_size,
            read_only=True,
            local_settings=self._base_settings,
        )

    async def _exec_explain(
        self,
        stmt: Executable[object],
        options: ExplainOptions | None = None,
        *,
        policy: ExplainPolicy | None = None,
    ) -> ExplainPlan:
        if options is not None and not isinstance(options, ExplainOptions):
            raise TypeError(
                f"options must be an ExplainOptions instance, got {type(options).__name__}"
            )
        compiled = compile_for_pool(stmt, self._search_path)
        settings = self._base_settings
        if options is not None:
            if options.role is not None:
                raise ValueError(
                    "Cannot override 'role' inside a ScopedPool/ScopedReadPool explain()"
                )
            if options.local_settings is not None:
                settings = tuple(
                    merge_scoped_settings(self._base_settings, options.local_settings).items()
                )
        conn = await self._engine.acquire()
        try:
            return await run_explain_on_conn(
                conn,
                self._engine,
                compiled,
                options=options,
                policy=policy,
                force_read_only=self._read_only_pool,
                local_settings=settings,
            )
        except PgWireError as exc:
            raise translate_wire_error(exc) from exc
        finally:
            self._engine.release(conn)

    async def explain(
        self,
        stmt: ReadQuery[object],
        options: ExplainOptions | None = None,
        *,
        policy: ExplainPolicy | None = None,
    ) -> ExplainPlan:
        return await self._exec_explain(stmt, options, policy=policy)

    def pipeline(self) -> ReadPipeline:
        return ReadPipeline(
            self._engine,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
            read_only=True,
            local_settings=self._base_settings,
        )

    def read_transaction(
        self,
        options: TxOptions | None = None,
    ) -> _TxContext[ReadTransaction]:
        merged = prepare_scoped_tx_options(self._base_settings, options, force_read_only=True)
        return _TxContext(
            self._engine,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
            options=merged,
            read_only=True,
        )


class ScopedPool(_WriteShortcutsMixin, ScopedReadPool):
    """Zero-cost slotted read-write pool view executing every operation under a fixed pg.Role."""

    __slots__ = ()
    _read_only_pool: bool = False

    def read_only(self) -> ScopedReadPool:
        return ScopedReadPool(
            self._engine,
            role=self._role,
            base_settings=self._base_settings,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
        )

    async def all[T](self, stmt: Executable[T]) -> list[T]:
        compiled = compile_for_write(stmt, self._search_path)
        res = await run_pool_query(
            self._engine, stmt, compiled, read_only=False, local_settings=self._base_settings
        )
        return hydrate_result(res, stmt)

    async def one[T](self, stmt: Executable[T], *, error: MissingErrorArg = None) -> T:
        compiled = compile_for_write(stmt, self._search_path)
        if _is_multi_row_capable_dml(stmt):
            return await run_atomic_single_dml(
                self._engine,
                stmt,
                compiled,
                allow_none=False,
                local_settings=self._base_settings,
                error=error,
            )
        res = await run_pool_query(
            self._engine, stmt, compiled, read_only=False, local_settings=self._base_settings
        )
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
            return await run_atomic_single_dml(
                self._engine, stmt, compiled, allow_none=True, local_settings=self._base_settings
            )
        res = await run_pool_query(
            self._engine, stmt, compiled, read_only=False, local_settings=self._base_settings
        )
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
                self._engine,
                q,
                compiled,
                allow_none=False,
                local_settings=self._base_settings,
                result_kind="scalar",
            )
        return extract_scalar_row(await self.one(q))

    async def scalar_or_none[V](self, stmt: Executable[tuple[V]] | Expr[V]) -> V | None:
        q = select_expr(stmt) if isinstance(stmt, ExprBase) else stmt
        if _is_multi_row_capable_dml(q):
            compiled = compile_for_write(q, self._search_path)
            return await run_atomic_single_dml(
                self._engine,
                q,
                compiled,
                allow_none=True,
                local_settings=self._base_settings,
                result_kind="scalar",
            )
        row = await self.one_or_none(q)
        return None if row is None else extract_scalar_row(row)

    async def scalars[V](self, stmt: Executable[tuple[V]] | Expr[V]) -> list[V]:
        q = select_expr(stmt) if isinstance(stmt, ExprBase) else stmt
        return unpack_scalar_list(await self.all(q))

    async def json(self, stmt: Executable[object], *, mode: JsonMode = JsonMode.SERVER) -> bytes:
        compiled = compile_for_write(stmt, self._search_path)
        out = await run_pool_json(
            self._engine,
            stmt,
            compiled,
            mode=mode,
            single=False,
            read_only=False,
            local_settings=self._base_settings,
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
                self._engine,
                stmt,
                compiled,
                allow_none=False,
                local_settings=self._base_settings,
                result_kind=mode,
            )
        out = await run_pool_json(
            self._engine,
            stmt,
            compiled,
            mode=mode,
            single=True,
            allow_none=False,
            read_only=False,
            local_settings=self._base_settings,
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
                self._engine,
                stmt,
                compiled,
                allow_none=True,
                local_settings=self._base_settings,
                result_kind=mode,
            )
        return await run_pool_json(
            self._engine,
            stmt,
            compiled,
            mode=mode,
            single=True,
            allow_none=True,
            read_only=False,
            local_settings=self._base_settings,
        )

    def stream[T](self, stmt: Executable[T], *, batch_size: int = 1000) -> RowStream[T]:
        compiled = compile_for_write(stmt, self._search_path)
        return stream_from_pool(
            self._engine,
            stmt,
            compiled,
            batch_size=batch_size,
            read_only=False,
            local_settings=self._base_settings,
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
        res = await run_pool_query(
            self._engine, stmt, compiled, read_only=False, local_settings=self._base_settings
        )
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
            local_settings=self._base_settings,
        )

    @overload
    async def notify(self, channel: Channel[str], payload: str = "") -> None: ...

    @overload
    async def notify[P](self, channel: Channel[P], payload: P) -> None: ...

    async def notify(self, channel: Channel[object], payload: object = "") -> None:
        ch_name, wire_payload = resolve_notify(channel, payload)
        await self.execute(build_notify_stmt(ch_name, wire_payload))

    def pipeline(self) -> Pipeline:
        return Pipeline(
            self._engine,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
            read_only=False,
            local_settings=self._base_settings,
        )

    @overload
    def transaction(
        self, options: TxOptions | None = None, *, read_only: Literal[True]
    ) -> _TxContext[ReadTransaction]: ...

    @overload
    def transaction(
        self, options: TxOptions | None = None, *, read_only: Literal[False] | None = None
    ) -> _TxContext[Transaction]: ...

    def _open_tx(
        self, options: TxOptions | None = None, *, read_only: bool | None = None
    ) -> _TxContext[ReadTransaction] | _TxContext[Transaction]:
        merged = prepare_scoped_tx_options(
            self._base_settings, options, force_read_only=(read_only is True)
        )
        return _TxContext(
            self._engine,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
            options=merged,
            read_only=(merged.read_only is True),
        )

    def transaction(
        self, options: TxOptions | None = None, *, read_only: bool | None = None
    ) -> _TxContext[ReadTransaction] | _TxContext[Transaction]:
        return self._open_tx(options, read_only=read_only)

    @overload
    async def retry_transaction[R](
        self,
        fn: Callable[[ReadTransaction], Awaitable[R]],
        *,
        retry: RetryPolicy | None = None,
        options: TxOptions | None = None,
        read_only: Literal[True],
    ) -> R: ...

    @overload
    async def retry_transaction[R](
        self,
        fn: Callable[[Transaction], Awaitable[R]],
        *,
        retry: RetryPolicy | None = None,
        options: TxOptions | None = None,
        read_only: Literal[False] | None = None,
    ) -> R: ...

    async def retry_transaction[R](
        self,
        fn: Callable[..., Awaitable[R]],
        *,
        retry: RetryPolicy | None = None,
        options: TxOptions | None = None,
        read_only: bool | None = None,
    ) -> R:
        return await run_retry_transaction(
            lambda: self._open_tx(options, read_only=read_only),
            fn,
            retry=retry,
        )


__all__ = [
    "_MISSING",
    "ScopedPool",
    "ScopedReadPool",
]
