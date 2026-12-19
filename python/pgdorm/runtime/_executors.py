from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import replace
from typing import Self, assert_never, cast, overload

from pgdorm._pgdorm import (
    RustCompiledDdl,
    RustCompiledQuery,
    RustPool,
    RustRowStream,
    RustSession,
    RustTx,
)
from pgdorm.enums import JsonMode, _require_enum
from pgdorm.model import (
    BoundCol,
    ColBase,
    Create,
    Expr,
    ExprBase,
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
    ReadQuery,
    Select,
    compile_statement,
    func,
    hydration_target,
    select_expr,
    update,
)
from pgdorm.query import compile as compile_query
from pgdorm.query import insert_many as build_insert_many
from pgdorm.runtime._shortcuts import (
    build_insert_stmt,
    build_update_stmt,
    prepare_exists_query,
    prepare_get_query,
    scalar_shape_error,
)
from pgdorm.runtime._sql_cov import (
    _STATE,
    _capture_caller_callsite,
    _PendingProbe,
    finish_probe,
    finish_probe_if_completed,
    finish_schema_probes,
    prepare_query_probe,
)
from pgdorm.runtime._sql_cov_catalog import ensure_safe_functions
lazy from pgdorm.runtime._listen import NotifyPayload, encode_notify_payload

_MISSING: object = object()


async def _probe_compiled(
    rust: RustPool | RustTx | RustSession,
    stmt: Executable[object],
    compiled: RustCompiledQuery,
    *,
    search_path: str | None,
    active_role: str | None = None,
) -> tuple[RustCompiledQuery, _PendingProbe | None]:
    if _STATE.active:
        safe_funcs = await ensure_safe_functions(rust, compiled, search_path=search_path)
        return prepare_query_probe(
            stmt,
            compiled,
            safe_functions=safe_funcs,
            active_role=active_role,
            search_path=search_path,
        )
    return compiled, None


def _cast_hydrated_rows[RetT](rows: Sequence[object]) -> list[RetT]:
    # typing-boundary: Rust FFI hydrates runtime hydrate_cls into RetT
    return cast(list[RetT], rows)


async def _run_with_probe[R](
    rust: RustPool | RustTx | RustSession,
    pending: _PendingProbe | None,
    op: Awaitable[R],
    *,
    rows_affected: Callable[[R], int | None] | None = None,
) -> R:
    try:
        out = await op
    except Exception as exc:
        if pending is not None:
            finish_probe_if_completed(pending, exc=exc)
        raise
    if pending is not None:
        affected = rows_affected(out) if rows_affected is not None else None
        finish_probe(pending, rows_affected=affected)
        await finish_schema_probes(rust, pending)
    return out


async def exec_compiled_all[RetT](
    rust: RustPool | RustTx | RustSession, stmt: Executable[RetT], *, search_path: str | None
) -> list[RetT]:
    compiled, pending = await _probe_compiled(
        rust, stmt, compile_statement(stmt, search_path=search_path), search_path=search_path
    )
    rows, _ = await _run_with_probe(
        rust,
        pending,
        rust.execute_compiled(compiled, hydrate_cls=hydration_target(stmt)),
        rows_affected=lambda res: res[1],
    )
    return _cast_hydrated_rows(rows)


async def exec_compiled_affected(
    rust: RustPool | RustTx | RustSession, stmt: Executable[object], *, search_path: str | None
) -> int:
    compiled, pending = await _probe_compiled(
        rust, stmt, compile_statement(stmt, search_path=search_path), search_path=search_path
    )
    _, rows_affected = await _run_with_probe(
        rust,
        pending,
        rust.execute_compiled(compiled),
        rows_affected=lambda res: res[1],
    )
    return rows_affected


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


async def run_ro_pipeline_one(
    rust_pool: RustPool,
    compiled: RustCompiledQuery,
    *,
    hydrate_cls: HydrationTarget,
    read_only: bool = True,
    local_settings: list[tuple[str, str]] | None = None,
) -> tuple[Sequence[object], int]:
    """Execute one compiled query in a fused BEGIN (+ local_settings) + COMMIT pipeline RTT."""
    rust_tx = await rust_pool.begin(read_only=read_only, local_settings=local_settings)
    try:
        results = await rust_tx.execute_pipeline(
            [compiled], commit=True, hydrate_classes=[hydrate_cls]
        )
    except BaseException:
        await rust_tx.rollback()
        raise
    return results[0]


def open_ro_tx_stream[RetT](
    rust_pool: RustPool,
    compiled: RustCompiledQuery,
    *,
    batch_size: int,
    hydrate_cls: HydrationTarget,
    local_settings: list[tuple[str, str]] | None = None,
    on_open: Callable[[], None] | None = None,
) -> RowStream[RetT]:
    """Open a read-only transactional row stream that rolls back its tx on close."""
    tx_box: list[RustTx] = []

    async def _open() -> RustRowStream:
        rust_tx = await rust_pool.begin(read_only=True, local_settings=local_settings)
        tx_box.append(rust_tx)
        stream = await rust_tx.open_stream(compiled, batch_size=batch_size, hydrate_cls=hydrate_cls)
        if on_open is not None:
            on_open()
        return stream

    async def _close() -> None:
        if tx_box:
            await tx_box.pop().rollback()

    return RowStream(_open, on_close=_close)


class _ReadExecutor:
    """Read-only typed query surface shared by pools and transactions."""

    __slots__ = ()
    _rust: RustPool | RustTx
    _search_path: str | None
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
        self, compiled: RustCompiledQuery, *, single_object: bool, server_mode: bool = False
    ) -> bytes:
        return await self._rust.execute_json(
            compiled, single_object=single_object, server_mode=server_mode
        )

    async def _fetch_compiled[RetT](
        self, compiled: RustCompiledQuery, *, hydrate_cls: HydrationTarget
    ) -> list[RetT]:
        return _cast_hydrated_rows(await self._run_read_compiled(compiled, hydrate_cls=hydrate_cls))

    async def _exec_all[RetT](self, stmt: Executable[RetT]) -> list[RetT]:
        compiled, pending = await _probe_compiled(
            self._rust,
            stmt,
            self._compile(stmt),
            search_path=self._search_path,
            active_role=self._active_role,
        )
        return await _run_with_probe(
            self._rust,
            pending,
            self._fetch_compiled(compiled, hydrate_cls=hydration_target(stmt)),
            rows_affected=len,
        )

    async def _exec_one_or_none[RetT](self, stmt: Executable[RetT]) -> RetT | None:
        rows = await self._exec_all(stmt)
        if len(rows) > 1:
            raise MultipleResultsError(f"Expected at most 1 row, got {len(rows)}")
        return rows[0] if rows else None

    async def _exec_scalar_rows[T](self, target: Expr[T] | Executable[tuple[T]]) -> list[tuple[T]]:
        stmt: Executable[object] = select_expr(target) if isinstance(target, ExprBase) else target
        compiled, pending = await _probe_compiled(
            self._rust,
            stmt,
            self._compile(stmt),
            search_path=self._search_path,
            active_role=self._active_role,
        )
        return await _run_with_probe(
            self._rust,
            pending,
            self._fetch_compiled(compiled, hydrate_cls=hydration_target(stmt)),
            rows_affected=len,
        )

    async def _exec_scalar[T](self, target: Expr[T] | Executable[tuple[T]]) -> T:
        row = pick_one(await self._exec_scalar_rows(target))
        if not isinstance(row, tuple) or len(row) != 1:
            raise scalar_shape_error(row)
        return row[0]

    async def _exec_scalar_or_none[T](self, target: Expr[T] | Executable[tuple[T]]) -> T | None:
        rows = await self._exec_scalar_rows(target)
        if len(rows) > 1:
            raise MultipleResultsError(f"Expected at most 1 row, got {len(rows)}")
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
        compiled, server_mode = prepare_json_query(compiled, single_object=single_object, mode=mode)
        try:
            out = await self._run_read_json(
                compiled, single_object=single_object, server_mode=server_mode
            )
        except LookupError as exc:
            if pending is not None:
                finish_probe(pending)
            raise translate_json_lookup_error(exc) from exc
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

    async def one[RetT](self, stmt: ReadQuery[RetT]) -> RetT:
        return pick_one(await self._exec_all(stmt))

    async def one_or_none[RetT](self, stmt: ReadQuery[RetT]) -> RetT | None:
        return await self._exec_one_or_none(stmt)

    async def scalar[T](self, target: Expr[T] | ReadQuery[tuple[T]]) -> T:
        return await self._exec_scalar(target)

    async def scalar_or_none[T](self, target: Expr[T] | ReadQuery[tuple[T]]) -> T | None:
        return await self._exec_scalar_or_none(target)

    async def scalars[T](self, stmt: ReadQuery[tuple[T]]) -> list[T]:
        return await self._exec_scalars(stmt)

    @overload
    async def get[T: Table](self, table: type[T], pk_value: PgValue) -> T | None: ...

    @overload
    async def get[T: Table, V](self, col: BoundCol[T, V], value: V, /) -> T | None: ...

    async def get[T: Table](self, table: type[T] | ColBase, pk_value: object) -> T | None:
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
    async def exists(self, stmt: Select[object], /) -> bool: ...

    @overload
    async def exists[T: Table](self, table: type[T], pk_value: PgValue, /) -> bool: ...

    @overload
    async def exists[T: Table, V](self, col: BoundCol[T, V], value: V, /) -> bool: ...

    async def exists(
        self,
        target: Select[object] | type[Table] | ColBase,
        value: object = _MISSING,
        /,
    ) -> bool:
        self._ensure_open()
        stmt, bound = prepare_exists_query(
            target, value, has_value=(value is not _MISSING), search_path=self._search_path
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


class _WriteExecutor(_ReadExecutor):
    """Read-write typed query execution mixin for `Pool` and `Transaction`."""

    __slots__ = ()

    async def all[RetT](self, stmt: Executable[RetT]) -> list[RetT]:
        return await self._exec_all(stmt)

    async def one[RetT](self, stmt: Executable[RetT]) -> RetT:
        return pick_one(await self._exec_all(stmt))

    async def one_or_none[RetT](self, stmt: Executable[RetT]) -> RetT | None:
        return await self._exec_one_or_none(stmt)

    async def scalar[T](self, target: Expr[T] | Executable[tuple[T]]) -> T:
        return await self._exec_scalar(target)

    async def scalar_or_none[T](self, target: Expr[T] | Executable[tuple[T]]) -> T | None:
        return await self._exec_scalar_or_none(target)

    async def scalars[T](self, stmt: Executable[tuple[T]]) -> list[T]:
        return await self._exec_scalars(stmt)

    async def json(self, stmt: Executable[object], *, mode: JsonMode = JsonMode.CLIENT) -> bytes:
        return await self._exec_json(stmt, single_object=False, mode=mode)

    async def json_one(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.CLIENT
    ) -> bytes:
        return await self._exec_json(stmt, single_object=True, mode=mode)

    async def json_one_or_none(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.CLIENT
    ) -> bytes | None:
        return await self._exec_json_one_or_none(stmt, mode=mode)

    async def notify(self, channel: str, payload: NotifyPayload = "") -> None:
        encoded = encode_notify_payload(payload)
        await self._rust.execute_compiled(
            self._compile(select_expr(func("pg_notify", channel, encoded)))
        )

    async def execute(self, stmt: Executable[object]) -> int:
        self._ensure_open()
        return await exec_compiled_affected(self._rust, stmt, search_path=self._search_path)

    @overload
    async def insert[T: Table](
        self, row: T | Create[T], *, into: None = None, tag: str | None = None
    ) -> T: ...

    @overload
    async def insert[T: Table, OutT](
        self, row: T | Create[T], *, into: type[OutT], tag: str | None = None
    ) -> OutT: ...

    async def insert[T: Table, OutT](
        self, row: T | Create[T], *, into: type[OutT] | None = None, tag: str | None = None
    ) -> T | OutT:
        stmt = build_insert_stmt(row, into=into, tag=tag)
        return await self.one(stmt)

    @overload
    async def update[T: Table](
        self,
        patch: Patch[T],
        key: PgValue,
        *,
        by: None = None,
        into: None = None,
        tag: str | None = None,
    ) -> T: ...

    @overload
    async def update[T: Table, OutT](
        self,
        patch: Patch[T],
        key: PgValue,
        *,
        by: None = None,
        into: type[OutT],
        tag: str | None = None,
    ) -> OutT: ...

    @overload
    async def update[T: Table, V](
        self,
        patch: Patch[T],
        key: V,
        *,
        by: BoundCol[T, V],
        into: None = None,
        tag: str | None = None,
    ) -> T: ...

    @overload
    async def update[T: Table, V, OutT](
        self,
        patch: Patch[T],
        key: V,
        *,
        by: BoundCol[T, V],
        into: type[OutT],
        tag: str | None = None,
    ) -> OutT: ...

    @overload
    async def update[T: Table](
        self,
        instance: T,
        patch: Patch[T],
        *,
        into: None = None,
        tag: str | None = None,
    ) -> T: ...

    @overload
    async def update[T: Table, OutT](
        self,
        instance: T,
        patch: Patch[T],
        *,
        into: type[OutT],
        tag: str | None = None,
    ) -> OutT: ...

    async def update(
        self,
        first: Patch[Table] | Table,
        second: object,
        *,
        by: ColBase | None = None,
        into: type[object] | None = None,
        tag: str | None = None,
    ) -> object:
        return await self.one(build_update_stmt(first, second, by=by, into=into, tag=tag))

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
        pred: Expr[bool] = Expr((xmin(cls) == expected_xmin)._rust.with_origin("optimistic_lock"))
        for pk_col in pk_cols:
            pk_eq: Expr[bool] = Expr(
                pk_col._eq_raw(getattr(instance, pk_col.slot_name))._rust.with_origin(
                    "shortcut_pk_match"
                )
            )
            pred = pred & pk_eq
        stmt = replace(update(cls), _origin="optimistic_lock_update").patch(patch).where(pred)
        rows = await self.all(stmt.returning(cls))
        if not rows:
            raise OptimisticLockError(
                f"Concurrent modification detected on {cls.__name__} (stale xmin={expected_xmin})"
            )
        return rows[0]

    async def _execute_ddl(self, ddl: RustCompiledDdl) -> None:
        self._ensure_open()
        await self._rust.execute_ddl(ddl)

    async def _execute_compiled(self, query: RustCompiledQuery) -> None:
        self._ensure_open()
        await self._rust.execute_compiled(query)
