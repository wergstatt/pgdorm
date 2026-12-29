"""Query error context extraction and cardinality lookup helpers."""

import inspect
from collections.abc import Awaitable, Callable, Sequence
from typing import Protocol, runtime_checkable

from pgdorm.model import MultipleResultsError, Table, TableAlias
from pgdorm.query import (
    BoundQuery,
    CompiledQuery,
    Delete,
    Executable,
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
from pgdorm.runtime._exec._compile_wire import make_set_config_stmt, rollback_if_in_tx
from pgdorm.runtime._primitives import (
    ExplainOptions,
    MissingErrorArg,
    OnCommitError,
    QueryErrorContext,
    WireStmt,
    build_missing_error,
    format_cardinality_msg,
    require_cardinality,
)

type OnCommitCb = Callable[[], object | Awaitable[object]]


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


def _unwrap_step(
    cur: Executable[object] | PreparedQuery[object] | None,
) -> Executable[object] | PreparedQuery[object] | None:
    if isinstance(cur, BoundQuery):
        return cur.prepared
    if isinstance(cur, PreparedQuery):
        return cur._stmt
    if isinstance(cur, (WithQuery, WriteWithQuery)):
        return cur.query
    if isinstance(cur, Returning):
        return cur.stmt
    return cur


def _unwrap_stmt_for_context(
    stmt: Executable[object] | PreparedQuery[object] | None,
) -> tuple[Executable[object] | PreparedQuery[object] | None, str | None]:
    cur = stmt
    tag: str | None = cur.op_tag if isinstance(cur, Executable) else None
    while True:
        if tag is None and isinstance(cur, Executable):
            tag = cur.op_tag
        nxt = _unwrap_step(cur)
        if nxt is cur:
            break
        cur = nxt
    return cur, tag


def extract_query_error_context(
    stmt: Executable[object] | PreparedQuery[object] | None,
    *,
    shape_hash: int | None = None,
) -> QueryErrorContext:
    """Extract table name, op_tag, and shape_hash without ever inspecting parameter values."""
    inner, tag = _unwrap_stmt_for_context(stmt)
    tbl_name = _table_name_of(inner) or _table_name_of(stmt)
    return QueryErrorContext(table=tbl_name, tag=tag, shape_hash=shape_hash)


def resolve_query_error_context(
    stmt: Executable[object] | PreparedQuery[object] | None = None,
    *,
    compiled: CompiledQuery | None = None,
    op_tag: str | None = None,
    shape_hash: int | None = None,
) -> QueryErrorContext:
    """Resolve full QueryErrorContext from statement AST plus compiled metadata."""
    eff_hash = (
        shape_hash
        if shape_hash is not None
        else (compiled.shape_hash if compiled is not None else None)
    )
    eff_tag = op_tag if op_tag is not None else (compiled.op_tag if compiled is not None else None)
    if stmt is None:
        return QueryErrorContext(tag=eff_tag, shape_hash=eff_hash)
    ctx = extract_query_error_context(stmt, shape_hash=eff_hash)
    if eff_tag is not None and ctx.tag is None:
        return QueryErrorContext(table=ctx.table, tag=eff_tag, shape_hash=ctx.shape_hash)
    return ctx


def pick_one[T](
    rows: Sequence[T],
    *,
    ctx: QueryErrorContext | None = None,
    error: MissingErrorArg = None,
) -> T:
    require_cardinality(len(rows), allow_none=False, ctx=ctx, error=error)
    return rows[0]


def pick_one_or_none[T](
    rows: Sequence[T],
    *,
    ctx: QueryErrorContext | None = None,
) -> T | None:
    if not require_cardinality(len(rows), allow_none=True, ctx=ctx):
        return None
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
        return build_missing_error(format_cardinality_msg("1 row", 0, eff), eff, error)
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


class PipelineOpProto(Protocol):
    @property
    def stmt(self) -> Executable[object] | None: ...

    @property
    def compiled(self) -> CompiledQuery | None: ...

    @property
    def wire(self) -> WireStmt: ...


def expand_pipeline_ops(ops: Sequence[PipelineOpProto]) -> tuple[list[WireStmt], list[int], bool]:
    """Expand pipeline ops with optional per-op timeout save/set/restore brackets."""
    has_timeout = any(op.compiled is not None and op.compiled.timeout_ms is not None for op in ops)
    if not has_timeout:
        return [op.wire for op in ops], list(range(len(ops))), False
    wires: list[WireStmt] = []
    indices: list[int] = []
    for op in ops:
        wire = op.wire
        timeout_ms = op.compiled.timeout_ms if op.compiled is not None else None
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


_ = rollback_if_in_tx  # re-exported from _compile_wire.py
