from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import NoReturn, Self, assert_never, cast

from pgdorm._pgdorm import (
    RustCompiledQuery,
    RustPool,
    RustRowStream,
    RustSession,
    RustTx,
)
from pgdorm.enums import JsonMode, _require_enum
from pgdorm.model import (
    MultipleResultsError,
    NoResultError,
    QueryBuildError,
)
from pgdorm.query import Executable, HydrationTarget
from pgdorm.query._internal import compile_statement, hydration_target
from pgdorm.runtime._primitives import normalize_timeout_seconds
from pgdorm.runtime._sql_cov import (
    _STATE,
    _PendingProbe,
    ensure_safe_functions,
    finish_probe,
    finish_probe_if_completed,
    finish_schema_probes,
    prepare_query_probe,
)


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


type MissingRowError = type[BaseException] | Callable[[], BaseException]


@dataclass(frozen=True, kw_only=True, slots=True)
class QueryErrorContext:
    """Redacted metadata attached to `NoResultError` / `MultipleResultsError` (zero param leaks)."""

    tag: str | None = None
    table: str | None = None
    shape_hash: int | None = None


def _stmt_tag(node: object) -> str | None:
    raw = getattr(node, "_tag", None)
    return raw if isinstance(raw, str) else None


def _extract_stmt_table(node: object) -> str | None:
    tbl_obj = getattr(node, "_table", None)
    if tbl_obj is not None and hasattr(tbl_obj, "__pg_table__"):
        return str(tbl_obj.__pg_table__)
    src_tbl = getattr(getattr(node, "_source", None), "table", None)
    if src_tbl is not None and hasattr(src_tbl, "__pg_table__"):
        return str(src_tbl.__pg_table__)
    return None


def extract_query_error_context(
    stmt: object, *, shape_hash: int | None = None
) -> QueryErrorContext:
    cur = stmt
    tag = _stmt_tag(cur)
    while (nxt := getattr(cur, "_stmt", None) or getattr(cur, "_main", None)) is not None:
        cur = nxt
        if tag is None:
            tag = _stmt_tag(cur)
    return QueryErrorContext(tag=tag, table=_extract_stmt_table(cur), shape_hash=shape_hash)


def _format_row_count_msg(expected: str, count: int, ctx: QueryErrorContext | None) -> str:
    parts = [f"Expected {expected}"]
    if ctx is not None and ctx.table is not None:
        parts.append(f"from {ctx.table!r}")
    if ctx is not None and ctx.tag is not None:
        parts.append(f"[tag={ctx.tag}]")
    return f"{' '.join(parts)}, got {count}"


def build_multiple_results_error(
    expected: str, count: int, ctx: QueryErrorContext | None = None
) -> MultipleResultsError:
    return MultipleResultsError(
        _format_row_count_msg(expected, count, ctx),
        tag=ctx.tag if ctx else None,
        table=ctx.table if ctx else None,
        shape_hash=ctx.shape_hash if ctx else None,
    )


def _raise_no_result(ctx: QueryErrorContext | None, *, error: MissingRowError | None) -> NoReturn:
    msg = _format_row_count_msg("exactly 1 row", 0, ctx)
    if error is None:
        raise NoResultError(
            msg,
            tag=ctx.tag if ctx else None,
            table=ctx.table if ctx else None,
            shape_hash=ctx.shape_hash if ctx else None,
        )
    if isinstance(error, type) and issubclass(error, BaseException):
        raise error(msg)
    if callable(error):
        exc = error()
        if not isinstance(exc, BaseException):
            raise TypeError(
                f"one(error=...) factory must return a BaseException, got {type(exc).__name__}"
            )
        raise exc
    raise TypeError(
        f"one(error=...) expects an exception class or callable, got {type(error).__name__}"
    )


def pick_one[R](
    rows: Sequence[R],
    *,
    ctx: QueryErrorContext | None = None,
    error: MissingRowError | None = None,
) -> R:
    if not rows:
        _raise_no_result(ctx, error=error)
    if len(rows) > 1:
        raise build_multiple_results_error("exactly 1 row", len(rows), ctx)
    return rows[0]


def prepare_json_query(
    compiled: RustCompiledQuery,
    *,
    single_object: bool,
    mode: JsonMode,
    is_nested: bool = False,
) -> tuple[RustCompiledQuery, bool]:
    _require_enum(mode, JsonMode, param="mode")
    match mode:
        case JsonMode.CLIENT:
            return compiled, False
        case JsonMode.SERVER:
            if is_nested:
                raise QueryBuildError(
                    "JsonMode.SERVER is not supported for nested .into(...) or "
                    "Select.include(...) queries; use mode=JsonMode.CLIENT (the default) "
                    "for zero-hydration Rust JSON serialization"
                )
            try:
                return compiled.wrap_server_json(single_object), True
            except ValueError as exc:
                raise QueryBuildError(str(exc)) from exc
        case _:
            assert_never(mode)


def translate_json_lookup_error(
    exc: LookupError, *, ctx: QueryErrorContext | None = None
) -> NoResultError | MultipleResultsError:
    msg = str(exc)
    tag = ctx.tag if ctx else None
    table = ctx.table if ctx else None
    shape_hash = ctx.shape_hash if ctx else None
    if "got 0" in msg:
        return NoResultError(
            _format_row_count_msg("exactly 1 row", 0, ctx),
            tag=tag,
            table=table,
            shape_hash=shape_hash,
        )
    return MultipleResultsError(msg, tag=tag, table=table, shape_hash=shape_hash)


def validate_retry_args(
    max_attempts: int,
    base_delay: float | timedelta,
    max_delay: float | timedelta,
) -> tuple[float, float]:
    if isinstance(max_attempts, bool) or max_attempts < 1:
        raise ValueError("max_attempts must be >= 1")
    base_s = normalize_timeout_seconds(base_delay, "base_delay", allow_zero=True)
    max_s = normalize_timeout_seconds(max_delay, "max_delay", allow_zero=True)
    assert base_s is not None and max_s is not None
    return base_s, max_s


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
