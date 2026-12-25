from collections.abc import Callable, Sequence
from typing import overload

from pgdorm._pgdorm import (
    RustCompiledQuery,
    RustPool,
    RustRowStream,
    RustTx,
)
from pgdorm.enums import JsonMode, PoolMode
from pgdorm.model import (
    BoundCol,
    ColBase,
    Expr,
    ExprBase,
    NoResultError,
    Table,
)
from pgdorm.query import CompiledQuery, Executable, HydrationTarget, ReadQuery, Select, select_expr
from pgdorm.query import compile as compile_query
from pgdorm.query._internal import compile_statement, hydration_target
from pgdorm.runtime._exec._exec_helpers import (
    MissingRowError,
    QueryErrorContext,
    RowStream,
    _cast_hydrated_rows,
    _probe_compiled,
    _run_with_probe,
    build_multiple_results_error,
    extract_query_error_context,
    pick_one,
    prepare_json_query,
    translate_json_lookup_error,
)
from pgdorm.runtime._primitives import (
    PgKeyValue,
    prepare_exists_query,
    prepare_get_query,
    scalar_shape_error,
)
from pgdorm.runtime._sql_cov import (
    _STATE,
    _capture_caller_callsite,
    ensure_safe_functions,
    finish_probe,
    finish_probe_if_completed,
    finish_schema_probes,
    prepare_query_probe,
)

_MISSING: object = object()


class _ReadExecutor:
    """Read-only typed query surface shared by pools and transactions."""

    __slots__ = ()
    _rust: RustPool | RustTx
    _search_path: str | None
    _pool_mode: PoolMode
    _active_role: str | None = None

    def _ensure_open(self) -> None:
        return None

    def _compile(self, stmt: Executable[object]) -> RustCompiledQuery:
        self._ensure_open()
        return compile_statement(stmt, search_path=self._search_path)

    def compile(self, stmt: Executable[object]) -> CompiledQuery:
        return compile_query(stmt, search_path=self._search_path)

    async def _run_read_compiled(
        self, compiled: RustCompiledQuery, *, hydrate_cls: HydrationTarget
    ) -> Sequence[object]:
        rows, _ = await self._rust.execute_compiled(compiled, hydrate_cls=hydrate_cls)
        return rows

    async def _run_read_json(
        self,
        compiled: RustCompiledQuery,
        *,
        single_object: bool,
        server_mode: bool = False,
        hydrate_cls: HydrationTarget = None,
    ) -> bytes:
        return await self._rust.execute_json(
            compiled,
            single_object=single_object,
            server_mode=server_mode,
            hydrate_cls=hydrate_cls,
        )

    async def _fetch_compiled[RetT](
        self, compiled: RustCompiledQuery, *, hydrate_cls: HydrationTarget
    ) -> list[RetT]:
        return _cast_hydrated_rows(await self._run_read_compiled(compiled, hydrate_cls=hydrate_cls))

    async def _exec_all_with_ctx[RetT](
        self, stmt: Executable[RetT]
    ) -> tuple[list[RetT], QueryErrorContext]:
        compiled, pending = await _probe_compiled(
            self._rust,
            stmt,
            self._compile(stmt),
            search_path=self._search_path,
            active_role=self._active_role,
        )
        rows = await _run_with_probe(
            self._rust,
            pending,
            self._fetch_compiled(compiled, hydrate_cls=hydration_target(stmt)),
            rows_affected=len,
        )
        return rows, extract_query_error_context(stmt, shape_hash=compiled.shape_hash)

    async def _exec_all[RetT](self, stmt: Executable[RetT]) -> list[RetT]:
        rows, _ = await self._exec_all_with_ctx(stmt)
        return rows

    async def _exec_one_or_none[RetT](self, stmt: Executable[RetT]) -> RetT | None:
        rows, ctx = await self._exec_all_with_ctx(stmt)
        if len(rows) > 1:
            raise build_multiple_results_error("at most 1 row", len(rows), ctx)
        return rows[0] if rows else None

    async def _exec_scalar_rows[T](
        self, target: Expr[T] | Executable[tuple[T]]
    ) -> tuple[list[tuple[T]], QueryErrorContext]:
        stmt: Executable[object] = select_expr(target) if isinstance(target, ExprBase) else target
        compiled, pending = await _probe_compiled(
            self._rust,
            stmt,
            self._compile(stmt),
            search_path=self._search_path,
            active_role=self._active_role,
        )
        rows: list[tuple[T]] = await _run_with_probe(
            self._rust,
            pending,
            self._fetch_compiled(compiled, hydrate_cls=hydration_target(stmt)),
            rows_affected=len,
        )
        return rows, extract_query_error_context(stmt, shape_hash=compiled.shape_hash)

    async def _exec_scalar[T](self, target: Expr[T] | Executable[tuple[T]]) -> T:
        rows, ctx = await self._exec_scalar_rows(target)
        row = pick_one(rows, ctx=ctx)
        if not isinstance(row, tuple) or len(row) != 1:
            raise scalar_shape_error(row)
        return row[0]

    async def _exec_scalar_or_none[T](self, target: Expr[T] | Executable[tuple[T]]) -> T | None:
        rows, ctx = await self._exec_scalar_rows(target)
        if len(rows) > 1:
            raise build_multiple_results_error("at most 1 row", len(rows), ctx)
        if not rows:
            return None
        row = rows[0]
        if not isinstance(row, tuple) or len(row) != 1:
            raise scalar_shape_error(row)
        return row[0]

    async def _exec_scalars[T](self, stmt: Executable[tuple[T]]) -> list[T]:
        rows = await self._exec_all(stmt)
        out: list[T] = []
        for row in rows:
            if not isinstance(row, tuple) or len(row) != 1:
                raise scalar_shape_error(row)
            out.append(row[0])
        return out

    async def _exec_json(
        self, stmt: Executable[object], *, single_object: bool, mode: JsonMode = JsonMode.CLIENT
    ) -> bytes:
        compiled, pending = await _probe_compiled(
            self._rust,
            stmt,
            self._compile(stmt),
            search_path=self._search_path,
            active_role=self._active_role,
        )
        raw_target = hydration_target(stmt)
        nested_target = (
            raw_target
            if raw_target is not None and hasattr(raw_target, "__pg_nested_plan__")
            else None
        )
        compiled, server_mode = prepare_json_query(
            compiled,
            single_object=single_object,
            mode=mode,
            is_nested=nested_target is not None,
        )
        try:
            out = await self._run_read_json(
                compiled,
                single_object=single_object,
                server_mode=server_mode,
                hydrate_cls=nested_target,
            )
        except LookupError as exc:
            if pending is not None:
                finish_probe(pending)
            ctx = extract_query_error_context(stmt, shape_hash=compiled.shape_hash)
            raise translate_json_lookup_error(exc, ctx=ctx) from exc
        except Exception as exc:
            if pending is not None:
                finish_probe_if_completed(pending, exc=exc)
            raise
        if pending is not None:
            finish_probe(pending, rows_affected=1 if out and out != b"[]" else 0)
            await finish_schema_probes(self._rust, pending)
        return out

    async def all[RetT](self, stmt: ReadQuery[RetT]) -> list[RetT]:
        return await self._exec_all(stmt)

    async def one[RetT](
        self, stmt: ReadQuery[RetT], *, error: MissingRowError | None = None
    ) -> RetT:
        rows, ctx = await self._exec_all_with_ctx(stmt)
        return pick_one(rows, ctx=ctx, error=error)

    async def one_or_none[RetT](self, stmt: ReadQuery[RetT]) -> RetT | None:
        return await self._exec_one_or_none(stmt)

    async def scalar[T](self, target: Expr[T] | ReadQuery[tuple[T]]) -> T:
        return await self._exec_scalar(target)

    async def scalar_or_none[T](self, target: Expr[T] | ReadQuery[tuple[T]]) -> T | None:
        return await self._exec_scalar_or_none(target)

    async def scalars[T](self, stmt: ReadQuery[tuple[T]]) -> list[T]:
        return await self._exec_scalars(stmt)

    async def _exec_get[T: Table](self, table: type[T] | ColBase, pk_value: object) -> T | None:
        self._ensure_open()
        hydrate_tbl, stmt, bound = prepare_get_query(table, pk_value, search_path=self._search_path)
        compiled, pending = await _probe_compiled(
            self._rust,
            stmt,
            bound,
            search_path=self._search_path,
            active_role=self._active_role,
        )
        rows: list[T] = await _run_with_probe(
            self._rust, pending, self._fetch_compiled(compiled, hydrate_cls=hydrate_tbl)
        )
        return rows[0] if rows else None

    @overload
    async def get[T: Table](self, table: type[T], pk_value: PgKeyValue) -> T | None: ...

    @overload
    async def get[T: Table, V](self, col: BoundCol[T, V], value: V, /) -> T | None: ...

    async def get[T: Table](self, table: type[T] | ColBase, pk_value: object) -> T | None:
        return await self._exec_get(table, pk_value)

    async def _exec_exists(
        self,
        target: Select[object] | type[Table] | ColBase,
        value: object = None,
        *,
        has_value: bool = False,
    ) -> bool:
        self._ensure_open()
        stmt, bound = prepare_exists_query(
            target, value, has_value=has_value, search_path=self._search_path
        )
        compiled, pending = await _probe_compiled(
            self._rust,
            stmt,
            bound,
            search_path=self._search_path,
            active_role=self._active_role,
        )
        rows: list[tuple[bool]] = await _run_with_probe(
            self._rust, pending, self._fetch_compiled(compiled, hydrate_cls=None)
        )
        return bool(pick_one(rows)[0])

    @overload
    async def exists(self, stmt: Select[object], /) -> bool: ...

    @overload
    async def exists[T: Table](self, table: type[T], pk_value: PgKeyValue, /) -> bool: ...

    @overload
    async def exists[T: Table, V](self, col: BoundCol[T, V], value: V, /) -> bool: ...

    async def exists(
        self,
        target: Select[object] | type[Table] | ColBase,
        value: object = _MISSING,
        /,
    ) -> bool:
        return await self._exec_exists(target, value, has_value=(value is not _MISSING))

    def _stream_compiled[RetT](
        self,
        compiled: RustCompiledQuery,
        *,
        batch_size: int,
        hydrate_cls: HydrationTarget,
        on_open: Callable[[], None] | None = None,
    ) -> RowStream[RetT]:
        async def _open() -> RustRowStream:
            stream = await self._rust.open_stream(
                compiled, batch_size=batch_size, hydrate_cls=hydrate_cls
            )
            if on_open is not None:
                on_open()
            return stream

        return RowStream(_open)

    def stream[RetT](self, stmt: ReadQuery[RetT], *, batch_size: int = 1000) -> RowStream[RetT]:
        compiled = self._compile(stmt)
        hydrate_cls = hydration_target(stmt)
        if _STATE.active and compiled.unknown_func_names():
            caller = _capture_caller_callsite()
            inner_holder: list[RowStream[RetT]] = []

            async def _open_deferred() -> RustRowStream:
                safe_funcs = await ensure_safe_functions(
                    self._rust, compiled, search_path=self._search_path
                )
                probed, pending = prepare_query_probe(
                    stmt, compiled, safe_functions=safe_funcs, caller_override=caller
                )
                on_open = (lambda: finish_probe(pending)) if pending is not None else None
                inner = self._stream_compiled(
                    probed, batch_size=batch_size, hydrate_cls=hydrate_cls, on_open=on_open
                )
                inner_holder.append(inner)
                return await inner._open_fn()

            async def _close_deferred() -> None:
                if inner_holder:
                    await inner_holder.pop().aclose()

            return RowStream(_open_deferred, on_close=_close_deferred)
        probed, pending = prepare_query_probe(stmt, compiled) if _STATE.active else (compiled, None)
        on_open = (lambda: finish_probe(pending)) if pending is not None else None
        return self._stream_compiled(
            probed,
            batch_size=batch_size,
            hydrate_cls=hydrate_cls,
            on_open=on_open,
        )

    async def _exec_json_one_or_none(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.CLIENT
    ) -> bytes | None:
        try:
            return await self._exec_json(stmt, single_object=True, mode=mode)
        except NoResultError:
            return None

    async def json(self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.CLIENT) -> bytes:
        return await self._exec_json(stmt, single_object=False, mode=mode)

    async def json_one(self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.CLIENT) -> bytes:
        return await self._exec_json(stmt, single_object=True, mode=mode)

    async def json_one_or_none(
        self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.CLIENT
    ) -> bytes | None:
        return await self._exec_json_one_or_none(stmt, mode=mode)
