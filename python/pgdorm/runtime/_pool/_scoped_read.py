"""Zero-cost slotted read-only scoped pool view (`ScopedReadPool`)."""

from typing import overload

from pgdorm._compat import frozendict
from pgdorm.enums import JsonMode, PoolMode
from pgdorm.model import BoundCol, Col, Expr, ExprBase, Role, Table
from pgdorm.query import BoundQuery, CompiledQuery, ReadQuery, Select, select_expr
from pgdorm.runtime._exec import (
    MissingErrorArg,
    ReadPipeline,
    ReadTransaction,
    RowStream,
    _TxContext,
    check_one,
    check_one_or_none,
    compile_for_pool,
    hydrate_result,
    merge_scoped_settings,
    prepare_scoped_tx_options,
    run_explain_on_conn,
    run_pool_json,
    run_pool_query,
    stream_from_pool,
    unpack_scalar_list,
)
from pgdorm.runtime._primitives import (
    MISSING_ARG,
    ExplainOptions,
    ExplainPlan,
    ExplainPolicy,
    PgKeyValue,
    PgWireError,
    PoolEngine,
    Trace,
    TxOptions,
    extract_scalar_row,
    hydrate_rows,
    prepare_exists_query,
    prepare_get_query,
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

    def compile(self, stmt: object) -> CompiledQuery:
        return compile_for_pool(stmt, self._search_path)

    def _compile(self, stmt: object) -> CompiledQuery:
        return self.compile(stmt)

    def trace(self) -> Trace:
        return Trace(self._engine.pool_id)

    async def all[T](self, stmt: ReadQuery[T] | BoundQuery[T]) -> list[T]:
        compiled = compile_for_pool(stmt, self._search_path)
        res = await run_pool_query(
            self._engine, stmt, compiled, read_only=True, local_settings=self._base_settings
        )
        return hydrate_result(res, stmt)  # ty: ignore[invalid-explicit-return]

    async def one[T](
        self, stmt: ReadQuery[T] | BoundQuery[T], *, error: MissingErrorArg = None
    ) -> T:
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
        )  # ty: ignore[invalid-explicit-return]

    async def one_or_none[T](self, stmt: ReadQuery[T] | BoundQuery[T]) -> T | None:
        compiled = compile_for_pool(stmt, self._search_path)
        res = await run_pool_query(
            self._engine, stmt, compiled, read_only=True, local_settings=self._base_settings
        )
        return check_one_or_none(
            hydrate_result(res, stmt),
            op_tag=compiled.op_tag,
            shape_hash=compiled.shape_hash,
            stmt=stmt,
        )  # ty: ignore[invalid-explicit-return]

    @overload
    async def scalar[V](self, stmt: Expr[V]) -> V: ...

    @overload
    async def scalar[T](self, stmt: ReadQuery[tuple[T]]) -> T: ...

    @overload
    async def scalar(self, stmt: ReadQuery[object]) -> object: ...

    async def scalar(self, stmt: object) -> object:
        q = select_expr(stmt) if isinstance(stmt, ExprBase) else stmt
        return extract_scalar_row(await self.one(q))  # ty: ignore[invalid-argument-type]

    @overload
    async def scalar_or_none[V](self, stmt: Expr[V]) -> V | None: ...

    @overload
    async def scalar_or_none[T](self, stmt: ReadQuery[tuple[T]]) -> T | None: ...

    @overload
    async def scalar_or_none(self, stmt: ReadQuery[object]) -> object: ...

    async def scalar_or_none(self, stmt: object) -> object:
        q = select_expr(stmt) if isinstance(stmt, ExprBase) else stmt
        row = await self.one_or_none(q)  # ty: ignore[invalid-argument-type]
        return None if row is None else extract_scalar_row(row)

    @overload
    async def scalars[V](self, stmt: Expr[V]) -> list[V]: ...

    @overload
    async def scalars[T](self, stmt: ReadQuery[tuple[T]]) -> list[T]: ...

    @overload
    async def scalars(self, stmt: ReadQuery[object]) -> list[object]: ...

    async def scalars(self, stmt: object) -> list[object]:
        q = select_expr(stmt) if isinstance(stmt, ExprBase) else stmt
        return unpack_scalar_list(await self.all(q))  # ty: ignore[invalid-argument-type]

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
        tbl, _, compiled = prepare_get_query(target, pk_value, search_path=self._search_path)
        res = await run_pool_query(
            self._engine, tbl, compiled, read_only=True, local_settings=self._base_settings
        )
        rows = hydrate_rows(res.raw_rows, res.columns, target=tbl)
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
        return bool(extract_scalar_row(hydrate_rows(res.raw_rows, res.columns)[0]))

    def stream[T](self, stmt: ReadQuery[T], *, batch_size: int = 1000) -> RowStream[T]:
        compiled = compile_for_pool(stmt, self._search_path)
        return stream_from_pool(
            self._engine,
            stmt,
            compiled,
            batch_size=batch_size,
            read_only=True,
            local_settings=self._base_settings,
        )  # ty: ignore[invalid-explicit-return]

    async def explain(
        self,
        stmt: ReadQuery[object],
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
