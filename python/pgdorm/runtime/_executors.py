from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from types import TracebackType
from typing import Protocol, Self, assert_never, cast
from weakref import WeakKeyDictionary

from pgdorm._pgdorm import (
    ArrowStream,
    RustArrowCopyStream,
    RustCompiledDdl,
    RustCompiledQuery,
    RustExpr,
    RustPgType,
    RustPool,
    RustRowStream,
    RustSession,
    RustTx,
)
from pgdorm.enums import CopyOnError, JsonMode, _require_enum
from pgdorm.model import (
    ColBase,
    Create,
    Expr,
    MultipleResultsError,
    NoResultError,
    OptimisticLockError,
    Patch,
    PgValue,
    QueryBuildError,
    SchemaLintError,
    Table,
    xmin,
)
from pgdorm.query import (
    CompiledQuery,
    Executable,
    HydrationTarget,
    QueryRow,
    ReadQuery,
    Select,
    compile_copy_from,
    compile_copy_to,
    compile_statement,
    func,
    hydration_target,
    select_expr,
    update,
)
from pgdorm.query import compile as compile_query
from pgdorm.query import insert as build_insert
from pgdorm.query import insert_many as build_insert_many
from pgdorm.query import select as build_select
from pgdorm.runtime._sql_cov import _STATE, _PendingProbe, finish_probe, prepare_query_probe
lazy from pgdorm.runtime._listen import NotifyPayload, encode_notify_payload


def _probe_compiled(
    stmt: Executable[object], compiled: RustCompiledQuery
) -> tuple[RustCompiledQuery, _PendingProbe | None]:
    if _STATE.active:
        return prepare_query_probe(stmt, compiled)
    return compiled, None


def _cast_hydrated_rows[RetT](rows: Sequence[object]) -> list[RetT]:
    # typing-boundary: Rust FFI hydrates runtime hydrate_cls into RetT
    return cast(list[RetT], rows)


async def exec_compiled_all[RetT](
    rust: RustPool | RustTx | RustSession, stmt: Executable[RetT], *, search_path: str | None
) -> list[RetT]:
    compiled, pending = _probe_compiled(stmt, compile_statement(stmt, search_path=search_path))
    rows, _ = await rust.execute_compiled(compiled, hydrate_cls=hydration_target(stmt))
    if pending is not None:
        finish_probe(pending)
    return _cast_hydrated_rows(rows)


async def exec_compiled_affected(
    rust: RustPool | RustTx | RustSession, stmt: Executable[object], *, search_path: str | None
) -> int:
    compiled, pending = _probe_compiled(stmt, compile_statement(stmt, search_path=search_path))
    _, rows_affected = await rust.execute_compiled(compiled)
    if pending is not None:
        finish_probe(pending)
    return rows_affected


_GET_TEMPLATE_CACHE: WeakKeyDictionary[
    type[Table], tuple[ColBase, Select[object], dict[str | None, RustCompiledQuery]]
] = WeakKeyDictionary()


def get_pk_template[T: Table](
    table: type[T], search_path: str | None
) -> tuple[ColBase, Select[object], RustCompiledQuery]:
    entry = _GET_TEMPLATE_CACHE.get(table)
    if entry is None:
        pk_cols = [c for c in table.__pg_columns__.values() if c.primary_key]
        if len(pk_cols) != 1:
            raise QueryBuildError(
                f"{table.__name__} has {len(pk_cols)} primary key columns; "
                "get() requires a single-column primary key"
            )
        pk_col = pk_cols[0]
        pred: Expr[bool] = Expr(
            RustExpr.binary(pk_col._rust_col(), "=", RustExpr.param_slot("pk", pk_col.rust_pg_type))
        )
        stmt: Select[object] = build_select(table).where(pred)
        entry = (pk_col, stmt, {})
        _GET_TEMPLATE_CACHE[table] = entry
    pk_col, stmt, by_schema = entry
    tmpl = by_schema.get(search_path)
    if tmpl is None:
        tmpl = compile_statement(stmt, search_path=search_path)
        by_schema[search_path] = tmpl
    return pk_col, stmt, tmpl


def pick_one[R](rows: Sequence[R]) -> R:
    if not rows:
        raise NoResultError("Expected exactly 1 row, got 0")
    if len(rows) > 1:
        raise MultipleResultsError(f"Expected exactly 1 row, got {len(rows)}")
    return rows[0]


def prepare_json_query(
    compiled: RustCompiledQuery, *, single_object: bool, mode: JsonMode
) -> tuple[RustCompiledQuery, bool]:
    _require_enum(mode, JsonMode, param="mode")
    match mode:
        case JsonMode.CLIENT:
            return compiled, False
        case JsonMode.SERVER:
            try:
                return compiled.wrap_server_json(single_object), True
            except ValueError as exc:
                raise QueryBuildError(str(exc)) from exc
        case _:
            assert_never(mode)


def translate_json_lookup_error(exc: LookupError) -> NoResultError | MultipleResultsError:
    msg = str(exc)
    return NoResultError(msg) if "got 0" in msg else MultipleResultsError(msg)


def validate_retry_args(max_attempts: int, base_delay: float, max_delay: float) -> None:
    if max_attempts < 1:
        raise ValueError("max_attempts must be >= 1")
    if base_delay < 0 or max_delay < 0:
        raise ValueError("base_delay and max_delay must be >= 0")


class ArrowStreamExportable(Protocol):
    # typing-boundary: Arrow C Stream PyCapsule protocol uses untyped PyCapsule objects
    def __arrow_c_stream__(self, requested_schema: object | None = None) -> object: ...


class RowStream[RetT](AsyncIterator[list[RetT]]):
    """Incremental async batch stream avoiding PEP 525 lazy generator retention on `break`."""

    __slots__ = ("_close_cb", "_open_fn", "_rust")

    def __init__(
        self,
        open_fn: Callable[[], Awaitable[RustRowStream]],
        *,
        on_close: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self._open_fn = open_fn
        self._close_cb = on_close
        self._rust: RustRowStream | None = None

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> list[RetT]:
        try:
            if self._rust is None:
                self._rust = await self._open_fn()
            batch = await self._rust.next_batch()
        except BaseException:
            await self.aclose()
            raise
        if batch is None:
            await self.aclose()
            raise StopAsyncIteration
        # typing-boundary: Rust FFI hydrates runtime hydrate_cls into RetT
        return cast(list[RetT], batch)

    async def aclose(self) -> None:
        rust, self._rust = self._rust, None
        cb, self._close_cb = self._close_cb, None
        try:
            if rust is not None:
                await rust.close()
        finally:
            if cb is not None:
                await cb()


class _ArrowCopyStream(AsyncIterator[ArrowStream]):
    """Pull-based `O(batch_size)` async iterator over Arrow `COPY TO STDOUT` batches."""

    __slots__ = ("_close_cb", "_open_fn", "_rust")

    def __init__(
        self,
        open_fn: Callable[[], Awaitable[RustArrowCopyStream]],
        *,
        on_close: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self._open_fn = open_fn
        self._close_cb = on_close
        self._rust: RustArrowCopyStream | None = None

    def __aiter__(self) -> Self:
        return self

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def __anext__(self) -> ArrowStream:
        try:
            if self._rust is None:
                self._rust = await self._open_fn()
            batch = await self._rust.next_batch()
        except BaseException:
            await self.aclose()
            raise
        if batch is None:
            await self.aclose()
            raise StopAsyncIteration
        return batch

    async def aclose(self) -> None:
        rust, self._rust = self._rust, None
        cb, self._close_cb = self._close_cb, None
        try:
            if rust is not None:
                await rust.close()
        finally:
            if cb is not None:
                await cb()


class _ReadExecutor:
    """Read-only typed query surface shared by pools and transactions."""

    __slots__ = ()
    _rust: RustPool | RustTx
    _search_path: str | None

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
        self, compiled: RustCompiledQuery, *, single_object: bool, server_mode: bool = False
    ) -> bytes:
        return await self._rust.execute_json(
            compiled, single_object=single_object, server_mode=server_mode
        )

    async def _run_read_arrow(self, compiled: RustCompiledQuery) -> ArrowStream:
        return await self._rust.execute_arrow(compiled)

    async def _run_copy_to_arrow(
        self, copy_sql: str, col_specs: list[tuple[str, RustPgType]], *, batch_size: int
    ) -> ArrowStream:
        return await self._rust.copy_to_arrow(copy_sql, col_specs, batch_size=batch_size)

    def _open_copy_to_arrow(
        self, copy_sql: str, col_specs: list[tuple[str, RustPgType]], *, batch_size: int
    ) -> _ArrowCopyStream:
        return _ArrowCopyStream(
            lambda: self._rust.open_copy_to_arrow(copy_sql, col_specs, batch_size=batch_size)
        )

    async def _fetch_compiled[RetT](
        self, compiled: RustCompiledQuery, *, hydrate_cls: HydrationTarget
    ) -> list[RetT]:
        return _cast_hydrated_rows(await self._run_read_compiled(compiled, hydrate_cls=hydrate_cls))

    async def _exec_all[RetT](self, stmt: Executable[RetT]) -> list[RetT]:
        compiled, pending = _probe_compiled(stmt, self._compile(stmt))
        rows: list[RetT] = await self._fetch_compiled(compiled, hydrate_cls=hydration_target(stmt))
        if pending is not None:
            finish_probe(pending)
        return rows

    async def _exec_one_or_none[RetT](self, stmt: Executable[RetT]) -> RetT | None:
        rows = await self._exec_all(stmt)
        if len(rows) > 1:
            raise MultipleResultsError(f"Expected at most 1 row, got {len(rows)}")
        return rows[0] if rows else None

    async def _exec_json(
        self, stmt: Executable[object], *, single_object: bool, mode: JsonMode = JsonMode.CLIENT
    ) -> bytes:
        compiled, pending = _probe_compiled(stmt, self._compile(stmt))
        compiled, server_mode = prepare_json_query(compiled, single_object=single_object, mode=mode)
        try:
            out = await self._run_read_json(
                compiled, single_object=single_object, server_mode=server_mode
            )
        except LookupError as exc:
            if pending is not None:
                finish_probe(pending)
            raise translate_json_lookup_error(exc) from exc
        if pending is not None:
            finish_probe(pending)
        return out

    async def _exec_arrow(self, stmt: Executable[object]) -> ArrowStream:
        compiled, pending = _probe_compiled(stmt, self._compile(stmt))
        out = await self._run_read_arrow(compiled)
        if pending is not None:
            finish_probe(pending)
        return out

    async def all[RetT](self, stmt: ReadQuery[RetT]) -> list[RetT]:
        return await self._exec_all(stmt)

    async def one[RetT](self, stmt: ReadQuery[RetT]) -> RetT:
        return pick_one(await self._exec_all(stmt))

    async def one_or_none[RetT](self, stmt: ReadQuery[RetT]) -> RetT | None:
        return await self._exec_one_or_none(stmt)

    async def get[T: Table](self, table: type[T], pk_value: PgValue) -> T | None:
        self._ensure_open()
        pk_col, stmt, tmpl = get_pk_template(table, self._search_path)
        compiled, pending = _probe_compiled(
            stmt, tmpl.bind_slots({"pk": pk_col._bind_value(pk_value)})
        )
        rows: list[T] = await self._fetch_compiled(compiled, hydrate_cls=table)
        if pending is not None:
            finish_probe(pending)
        return rows[0] if rows else None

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
        compiled, pending = _probe_compiled(stmt, self._compile(stmt))
        on_open = (lambda: finish_probe(pending)) if pending is not None else None
        return self._stream_compiled(
            compiled,
            batch_size=batch_size,
            hydrate_cls=hydration_target(stmt),
            on_open=on_open,
        )

    async def json(self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.CLIENT) -> bytes:
        return await self._exec_json(stmt, single_object=False, mode=mode)

    async def json_one(self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.CLIENT) -> bytes:
        return await self._exec_json(stmt, single_object=True, mode=mode)

    async def _run_nested_json(
        self,
        parent: RustCompiledQuery,
        child: RustCompiledQuery,
        on: tuple[str, str],
        alias: str,
        omit_child_fk: bool,
    ) -> bytes:
        return await self._rust.execute_nested_json(parent, child, on, alias, omit_child_fk)

    async def nested_json(
        self,
        parent: ReadQuery[object],
        child: ReadQuery[object],
        *,
        on: tuple[ColBase, ColBase],
        alias: str,
        omit_child_fk: bool = True,
    ) -> bytes:
        parent_key, child_fk = on
        p_comp, p_pend = _probe_compiled(parent, self._compile(parent))
        c_comp, c_pend = _probe_compiled(child, self._compile(child))
        out = await self._run_nested_json(
            p_comp,
            c_comp,
            (parent_key.name, child_fk.name),
            alias,
            omit_child_fk,
        )
        if p_pend is not None:
            finish_probe(p_pend)
        if c_pend is not None:
            finish_probe(c_pend)
        return out

    async def arrow(self, stmt: ReadQuery[object]) -> ArrowStream:
        return await self._exec_arrow(stmt)

    async def copy_to_arrow(
        self,
        source: type[Table] | Select[QueryRow],
        *,
        batch_size: int = 65_536,
    ) -> ArrowStream:
        self._ensure_open()
        copy_sql, col_specs = compile_copy_to(source, search_path=self._search_path)
        return await self._run_copy_to_arrow(copy_sql, col_specs, batch_size=batch_size)

    def stream_copy_to_arrow(
        self,
        source: type[Table] | Select[QueryRow],
        *,
        batch_size: int = 65_536,
    ) -> _ArrowCopyStream:
        """Pull-based `O(batch_size)` Arrow stream over `COPY (...) TO STDOUT (FORMAT BINARY)`."""
        copy_sql, col_specs = compile_copy_to(source, search_path=self._search_path)
        return self._open_copy_to_arrow(copy_sql, col_specs, batch_size=batch_size)


class _WriteExecutor(_ReadExecutor):
    """Read-write typed query execution mixin for `Pool` and `Transaction`."""

    __slots__ = ()

    async def all[RetT](self, stmt: Executable[RetT]) -> list[RetT]:
        return await self._exec_all(stmt)

    async def one[RetT](self, stmt: Executable[RetT]) -> RetT:
        return pick_one(await self._exec_all(stmt))

    async def one_or_none[RetT](self, stmt: Executable[RetT]) -> RetT | None:
        return await self._exec_one_or_none(stmt)

    async def json(self, stmt: Executable[object], *, mode: JsonMode = JsonMode.CLIENT) -> bytes:
        return await self._exec_json(stmt, single_object=False, mode=mode)

    async def json_one(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.CLIENT
    ) -> bytes:
        return await self._exec_json(stmt, single_object=True, mode=mode)

    async def arrow(self, stmt: Executable[object]) -> ArrowStream:
        return await self._exec_arrow(stmt)

    async def notify(self, channel: str, payload: NotifyPayload = "") -> None:
        encoded = encode_notify_payload(payload)
        await self._rust.execute_compiled(
            self._compile(select_expr(func("pg_notify", channel, encoded)))
        )

    async def execute(self, stmt: Executable[object]) -> int:
        self._ensure_open()
        return await exec_compiled_affected(self._rust, stmt, search_path=self._search_path)

    async def insert[T: Table](self, row: T | Create[T]) -> T:
        tbl: type[T] = row.target if isinstance(row, Create) else type(row)
        return await self.one(build_insert(tbl).values(row).returning(tbl))

    async def insert_many[T: Table](self, rows: Sequence[T]) -> list[T]:
        self._ensure_open()
        if not rows:
            return []
        tbl = type(rows[0])
        return await self.all(build_insert_many(tbl, rows).returning(tbl))

    async def update_versioned[T: Table](self, instance: T, patch: Patch[T]) -> T:
        """Apply a `Patch[T]` guarded by PostgreSQL `xmin` optimistic concurrency in 1 RTT (E9)."""
        cls = type(instance)
        if not cls.__pg_optimistic_lock__:
            raise SchemaLintError(
                f"{cls.__name__} does not enable optimistic_lock=True; "
                "declare `class MyTable(pg.Table, optimistic_lock=True):` to use xmin locking."
            )
        expected_xmin = instance.xmin
        if expected_xmin is None:
            raise OptimisticLockError(
                f"Cannot run update_versioned on {cls.__name__} without a hydrated xmin token"
            )
        pk_cols = [c for c in cls.__pg_columns__.values() if c.primary_key]
        pred = xmin(cls) == expected_xmin
        for pk_col in pk_cols:
            pred = pred & pk_col._eq_raw(getattr(instance, pk_col.slot_name))
        rows = await self.all(update(cls).patch(patch).where(pred).returning(cls))
        if not rows:
            raise OptimisticLockError(
                f"Concurrent modification detected on {cls.__name__} (stale xmin={expected_xmin})"
            )
        return rows[0]

    async def copy_from_arrow(
        self,
        table: type[Table],
        source: ArrowStreamExportable,
        *,
        columns: Sequence[ColBase] | None = None,
        on_error: CopyOnError = CopyOnError.STOP,
    ) -> int:
        self._ensure_open()
        copy_sql, col_types, text_format, requires_pg19 = compile_copy_from(
            table, columns=columns, on_error=on_error, search_path=self._search_path
        )
        return await self._rust.copy_from_arrow(
            copy_sql, col_types, source, text_format=text_format, requires_pg19=requires_pg19
        )

    async def _execute_ddl(self, ddl: RustCompiledDdl) -> None:
        self._ensure_open()
        await self._rust.execute_ddl(ddl)

    async def _execute_compiled(self, query: RustCompiledQuery) -> None:
        self._ensure_open()
        await self._rust.execute_compiled(query)
