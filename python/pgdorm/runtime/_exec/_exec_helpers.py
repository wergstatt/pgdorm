"""Query error context extraction and cardinality lookup helpers."""

import inspect
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from pgdorm.model import MultipleResultsError, NoResultError, Table, TableAlias
from pgdorm.query import (
    BoundQuery,
    CompiledQuery,
    Delete,
    Insert,
    InsertMany,
    Merge,
    PreparedQuery,
    Returning,
    Select,
    Update,
    UpdateMany,
    WithQuery,
    WriteWithQuery,
)
from pgdorm.runtime._exec._compile_wire import make_set_config_stmt
from pgdorm.runtime._primitives import ExplainOptions, OnCommitError, PgConnection, WireStmt

type MissingErrorArg = type[BaseException] | Callable[[], BaseException] | None
type OnCommitCb = Callable[[], object | Awaitable[object]]


@runtime_checkable
class _HasOpTag(Protocol):
    op_tag: str | None


@runtime_checkable
class _HasAclose(Protocol):
    def aclose(self) -> Awaitable[object]: ...


async def run_on_commit_callbacks(cbs: list[OnCommitCb]) -> None:
    pending = list(cbs)
    cbs.clear()
    errors: list[Exception] = []
    for cb in pending:
        try:
            res = cb()
            if inspect.isawaitable(res):
                await res
        except Exception as exc:  # noqa: BLE001 — aggregate all hook failures into OnCommitError
            errors.append(exc)
    if errors:
        raise OnCommitError("One or more tx.on_commit() callbacks failed", errors)


@dataclass(frozen=True, kw_only=True, slots=True)
class QueryErrorContext:
    table: str | None = None
    tag: str | None = None
    shape_hash: int | None = None


def _pg_table_name(candidate: object) -> str | None:
    if isinstance(candidate, TableAlias):
        candidate = candidate.__pg_meta__.table_cls
    if isinstance(candidate, type) and issubclass(candidate, Table):
        return candidate.__pg_meta__.table or None
    return None


def _table_name_of(obj: object) -> str | None:
    if isinstance(obj, Select):
        return _pg_table_name(obj.source)
    if isinstance(obj, (Insert, InsertMany, Update, UpdateMany, Delete, Merge)):
        return _pg_table_name(obj.table)
    return _pg_table_name(obj)


def _unwrap_step(cur: object) -> object:
    if isinstance(cur, BoundQuery):
        return cur.prepared
    if isinstance(cur, PreparedQuery):
        return cur._stmt
    if isinstance(cur, (WithQuery, WriteWithQuery)):
        return cur.query
    if isinstance(cur, Returning):
        return cur.stmt
    return cur


def _unwrap_stmt_for_context(stmt: object) -> tuple[object, str | None]:
    cur = stmt
    tag: str | None = cur.op_tag if isinstance(cur, _HasOpTag) else None
    for _ in range(6):
        if tag is None and isinstance(cur, _HasOpTag):
            tag = cur.op_tag
        nxt = _unwrap_step(cur)
        if nxt is cur:
            break
        cur = nxt
    if tag is None and isinstance(cur, _HasOpTag):
        tag = cur.op_tag
    return cur, tag


def extract_query_error_context(
    stmt: object,
    *,
    shape_hash: int | None = None,
) -> QueryErrorContext:
    """Extract table name, op_tag, and shape_hash without ever inspecting parameter values."""
    inner, tag = _unwrap_stmt_for_context(stmt)
    tbl_name = _table_name_of(inner) or _table_name_of(stmt)
    return QueryErrorContext(table=tbl_name, tag=tag, shape_hash=shape_hash)


def _format_lookup_msg(expected: str, count: int, ctx: QueryErrorContext) -> str:
    parts = [f"Expected {expected}"]
    if ctx.table:
        parts.append(f"from '{ctx.table}'")
    if ctx.tag:
        parts.append(f"[tag={ctx.tag}]")
    return " ".join(parts) + f", got {count}"


def _build_missing_error(msg: str, ctx: QueryErrorContext, error: MissingErrorArg) -> BaseException:
    if error is None:
        return NoResultError(msg, tag=ctx.tag, table=ctx.table, shape_hash=ctx.shape_hash)
    if isinstance(error, type) and issubclass(error, BaseException):
        return error(msg)
    if callable(error):
        exc = error()
        if not isinstance(exc, BaseException):
            raise TypeError(f"error= factory must return a BaseException, got {type(exc).__name__}")
        return exc
    raise TypeError(f"error= expects an exception class or callable, got {type(error).__name__}")


def pick_one[T](
    rows: Sequence[T],
    *,
    ctx: QueryErrorContext | None = None,
    error: MissingErrorArg = None,
) -> T:
    eff = ctx or QueryErrorContext()
    count = len(rows)
    if count == 1:
        return rows[0]
    if count > 1:
        raise MultipleResultsError(
            _format_lookup_msg("exactly 1 row", count, eff),
            tag=eff.tag,
            table=eff.table,
            shape_hash=eff.shape_hash,
        )
    raise _build_missing_error(_format_lookup_msg("exactly 1 row", 0, eff), eff, error)


def pick_one_or_none[T](
    rows: Sequence[T],
    *,
    ctx: QueryErrorContext | None = None,
) -> T | None:
    eff = ctx or QueryErrorContext()
    count = len(rows)
    if count == 0:
        return None
    if count > 1:
        raise MultipleResultsError(
            _format_lookup_msg("at most 1 row", count, eff),
            tag=eff.tag,
            table=eff.table,
            shape_hash=eff.shape_hash,
        )
    return rows[0]


def translate_json_lookup_error(
    exc: LookupError,
    *,
    ctx: QueryErrorContext | None = None,
    error: MissingErrorArg = None,
) -> BaseException:
    eff = ctx or QueryErrorContext()
    raw = str(exc)
    if "got 0" in raw or "0 row" in raw:
        return _build_missing_error(_format_lookup_msg("1 row", 0, eff), eff, error)
    return MultipleResultsError(
        raw,
        tag=eff.tag,
        table=eff.table,
        shape_hash=eff.shape_hash,
    )


_SAVE_ST_STMT = WireStmt(
    sql="SELECT set_config('_pgdorm.saved_st', current_setting('statement_timeout'), true)",
    cacheable=True,
    silent=True,
)
_RESTORE_ST_STMT = WireStmt(
    sql="SELECT set_config('statement_timeout', current_setting('_pgdorm.saved_st'), true)",
    cacheable=True,
    silent=True,
)


def wrap_tx_timeout_batch(wire: WireStmt, timeout_ms: int | None) -> tuple[list[WireStmt], int]:
    """Bracket a wire statement with 1-RTT save/set/restore of statement_timeout inside a tx."""
    if timeout_ms is None:
        return [wire], 0
    return [
        _SAVE_ST_STMT,
        make_set_config_stmt("statement_timeout", f"{timeout_ms}ms", silent=True),
        wire,
        _RESTORE_ST_STMT,
    ], 2


class _PipelineOpProto(Protocol):
    @property
    def wire(self) -> WireStmt: ...

    @property
    def compiled(self) -> CompiledQuery: ...


def expand_pipeline_ops(ops: Sequence[_PipelineOpProto]) -> tuple[list[WireStmt], list[int], bool]:
    """Expand pipeline ops with optional per-op timeout save/set/restore brackets."""
    has_timeout = any(op.compiled.timeout_ms is not None for op in ops)
    if not has_timeout:
        return [op.wire for op in ops], list(range(len(ops))), False
    wires: list[WireStmt] = []
    indices: list[int] = []
    for op in ops:
        wire = op.wire
        timeout_ms = op.compiled.timeout_ms
        if timeout_ms is None:
            indices.append(len(wires))
            wires.append(wire)
        else:
            wires.append(_SAVE_ST_STMT)
            wires.append(make_set_config_stmt("statement_timeout", f"{timeout_ms}ms", silent=True))
            indices.append(len(wires))
            wires.append(wire)
            wires.append(_RESTORE_ST_STMT)
    return wires, indices, True


def validate_tx_explain_options(options: object) -> None:
    if options is None:
        return
    if not isinstance(options, ExplainOptions):
        raise TypeError(f"options must be an ExplainOptions instance, got {type(options).__name__}")
    if options.role is not None or options.local_settings is not None:
        raise ValueError("tx.explain() inherits the active transaction's role and local_settings")


async def close_active_stream(stream: object) -> None:
    if isinstance(stream, _HasAclose):
        await stream.aclose()


async def rollback_if_in_tx(conn: PgConnection) -> None:
    if conn.tx_status in (b"T", b"E") and not conn.is_closed and not conn.poisoned:
        try:
            await conn.execute_batch([WireStmt(sql="ROLLBACK", cacheable=False, silent=True)])
        except BaseException:  # noqa: BLE001 — discard broken connection on release
            conn.poisoned = True
