from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol, Self, cast, overload

from pgdorm._pgdorm import RustCompiledQuery, RustPool, RustTx
from pgdorm.enums import PoolMode
from pgdorm.model import (
    BoundCol,
    ColBase,
    Expr,
    ExprBase,
    Table,
)
from pgdorm.query import Executable, HydrationTarget, ReadQuery, Select, select_expr
from pgdorm.query._internal import compile_statement, hydration_target
from pgdorm.runtime._exec._exec_helpers import (
    MissingRowError,
    QueryErrorContext,
    build_multiple_results_error,
    extract_query_error_context,
    pick_one,
)
from pgdorm.runtime._exec._read_executor import _MISSING
from pgdorm.runtime._primitives import (
    PgKeyValue,
    prepare_exists_query,
    prepare_get_query,
    unwrap_scalar_row,
)
from pgdorm.runtime._sql_cov import (
    _STATE,
    SqlCallsite,
    _capture_caller_callsite,
    _PendingProbe,
    ensure_safe_functions,
    finish_probe,
    finish_probe_if_completed,
    finish_schema_probes,
    prepare_query_probe,
)


class _PipeEntry(Protocol):
    _hydrate_cls: HydrationTarget

    def _resolve(self, rows: Sequence[object], rows_affected: int) -> None: ...


@dataclass(frozen=True, kw_only=True, slots=True)
class _DeferredProbe:
    stmt: Executable[object]
    caller: SqlCallsite | None


type _EntryProbe = _PendingProbe | _DeferredProbe | None


def _flush_completed_probes(
    entries: Sequence[tuple[RustCompiledQuery, _PipeEntry, _PendingProbe | None]],
    *,
    exc: Exception | None = None,
) -> None:
    for _, _, pending in entries:
        if pending is not None:
            finish_probe_if_completed(pending, exc=exc)


async def _finish_entry_probes(
    rust_exec: RustPool | RustTx,
    entries: Sequence[tuple[RustCompiledQuery, _PipeEntry, _PendingProbe | None]],
    results: Sequence[tuple[Sequence[object], int]],
) -> None:
    seen_dml: set[tuple[type[object], str]] = set()
    seen_tbls: set[type[object]] = set()
    for (_, handle, pending), (rows, rows_affected) in zip(entries, results, strict=True):
        handle._resolve(rows, rows_affected)
        if pending is None:
            continue
        finish_probe(pending, rows_affected=rows_affected)
        dml_key = (
            (pending.dml_table, pending.dml_verb)
            if pending.dml_table is not None and pending.dml_verb is not None
            else None
        )
        tbl_set = set(pending.tables_by_key.values())
        if (dml_key is not None and dml_key not in seen_dml) or (tbl_set - seen_tbls):
            if dml_key is not None:
                seen_dml.add(dml_key)
            seen_tbls.update(tbl_set)
            await finish_schema_probes(rust_exec, pending)


class PipeHandle[RetT]:
    __slots__ = ("_error_ctx", "_hydrate_cls", "_rows", "_rows_affected", "_unwrap_scalar")

    def __init__(
        self,
        hydrate_cls: HydrationTarget = None,
        *,
        unwrap_scalar: bool = False,
        error_ctx: QueryErrorContext | None = None,
    ) -> None:
        self._error_ctx = error_ctx
        self._hydrate_cls = hydrate_cls
        self._rows: list[RetT] | None = None
        self._rows_affected: int = 0
        self._unwrap_scalar = unwrap_scalar

    def _resolve(self, rows: Sequence[object], rows_affected: int) -> None:
        resolved: Sequence[object] = (
            [unwrap_scalar_row(r) for r in rows] if self._unwrap_scalar else rows
        )
        # typing-boundary: Rust FFI hydrates runtime hydrate_cls into RetT
        self._rows = cast(list[RetT], resolved)
        self._rows_affected = rows_affected

    def all(self) -> list[RetT]:
        if self._rows is None:
            raise RuntimeError("Pipeline has not flushed yet; access handle after `async with`")
        return self._rows

    def one(self, *, error: MissingRowError | None = None) -> RetT:
        return pick_one(self.all(), ctx=self._error_ctx, error=error)

    def one_or_none(self) -> RetT | None:
        rows = self.all()
        if not rows:
            return None
        if len(rows) > 1:
            raise build_multiple_results_error("at most 1 row", len(rows), self._error_ctx)
        return rows[0]

    @overload
    def scalar[S](self: PipeHandle[tuple[S]]) -> S: ...

    @overload
    def scalar(self) -> RetT: ...

    def scalar(self) -> object:
        row = self.one()
        if not self._unwrap_scalar and isinstance(row, tuple):
            return unwrap_scalar_row(row)
        return row

    @overload
    def scalar_or_none[S](self: PipeHandle[tuple[S]]) -> S | None: ...

    @overload
    def scalar_or_none(self) -> RetT | None: ...

    def scalar_or_none(self) -> object:
        row = self.one_or_none()
        if row is None:
            return None
        if not self._unwrap_scalar and isinstance(row, tuple):
            return unwrap_scalar_row(row)
        return row

    @overload
    def scalars[S](self: PipeHandle[tuple[S]]) -> list[S]: ...

    @overload
    def scalars(self) -> list[RetT]: ...

    def scalars(self) -> list[object]:
        rows = self.all()
        if self._unwrap_scalar:
            return list(rows)
        return [unwrap_scalar_row(row) for row in rows]

    @property
    def rows_affected(self) -> int:
        if self._rows is None:
            raise RuntimeError("Pipeline has not flushed yet")
        return self._rows_affected


class ReadPipeline:
    """Read-only 1-RTT wire pipeline for `ReadPool` and `ReadTransaction`."""

    __slots__ = (
        "_active_role",
        "_commit",
        "_entries",
        "_pool_mode",
        "_read_only_wrap",
        "_ro_tx",
        "_rust_exec",
        "_search_path",
        "_waves",
    )

    def __init__(
        self,
        rust_exec: RustPool | RustTx,
        *,
        search_path: str | None = None,
        pool_mode: PoolMode = PoolMode.DIRECT,
        commit: bool = False,
        read_only_wrap: bool = False,
        active_role: str | None = None,
    ) -> None:
        self._rust_exec = rust_exec
        self._search_path = search_path
        self._pool_mode: PoolMode = pool_mode
        self._commit = commit
        self._read_only_wrap = read_only_wrap
        self._active_role = active_role
        self._ro_tx: RustTx | None = None
        self._entries: list[tuple[RustCompiledQuery, _PipeEntry, _EntryProbe]] = []
        self._waves: list[Callable[[], None]] = []

    def _enqueue_stmt[RetT](
        self,
        stmt: Executable[object],
        compiled: RustCompiledQuery,
        *,
        hydrate_cls: HydrationTarget,
        unwrap_scalar: bool = False,
    ) -> PipeHandle[RetT]:
        pending: _EntryProbe = None
        if _STATE.active:
            if compiled.unknown_func_names():
                pending = _DeferredProbe(stmt=stmt, caller=_capture_caller_callsite())
            else:
                compiled, pending = prepare_query_probe(
                    stmt,
                    compiled,
                    active_role=self._active_role,
                    search_path=self._search_path,
                )
        err_ctx = extract_query_error_context(stmt, shape_hash=compiled.shape_hash)
        handle: PipeHandle[RetT] = PipeHandle(
            hydrate_cls, unwrap_scalar=unwrap_scalar, error_ctx=err_ctx
        )
        self._entries.append((compiled, handle, pending))
        return handle

    def _add_stmt[RetT](self, stmt: Executable[RetT]) -> PipeHandle[RetT]:
        compiled = compile_statement(stmt, search_path=self._search_path)
        return self._enqueue_stmt(stmt, compiled, hydrate_cls=hydration_target(stmt))

    def _add_scalar[T](self, target: Expr[T] | Executable[tuple[T]]) -> PipeHandle[T]:
        stmt: Executable[object] = select_expr(target) if isinstance(target, ExprBase) else target
        compiled = compile_statement(stmt, search_path=self._search_path)
        return self._enqueue_stmt(
            stmt, compiled, hydrate_cls=hydration_target(stmt), unwrap_scalar=True
        )

    def add[RetT](self, stmt: ReadQuery[RetT]) -> PipeHandle[RetT]:
        return self._add_stmt(stmt)

    @overload
    def get[T: Table](self, table: type[T], pk_value: PgKeyValue) -> PipeHandle[T]: ...

    @overload
    def get[T: Table, V](self, col: BoundCol[T, V], value: V, /) -> PipeHandle[T]: ...

    def get[T: Table](self, table: type[T] | ColBase, pk_value: object) -> PipeHandle[T]:
        hydrate_tbl, stmt, bound = prepare_get_query(table, pk_value, search_path=self._search_path)
        return self._enqueue_stmt(stmt, bound, hydrate_cls=hydrate_tbl)

    @overload
    def exists(self, stmt: Select[object], /) -> PipeHandle[bool]: ...

    @overload
    def exists[T: Table](self, table: type[T], pk_value: PgKeyValue, /) -> PipeHandle[bool]: ...

    @overload
    def exists[T: Table, V](self, col: BoundCol[T, V], value: V, /) -> PipeHandle[bool]: ...

    def exists(
        self,
        target: Select[object] | type[Table] | ColBase,
        value: object = _MISSING,
        /,
    ) -> PipeHandle[bool]:
        stmt, bound = prepare_exists_query(
            target, value, has_value=(value is not _MISSING), search_path=self._search_path
        )
        return self._enqueue_stmt(stmt, bound, hydrate_cls=None, unwrap_scalar=True)

    def scalar[T](self, target: Expr[T] | ReadQuery[tuple[T]]) -> PipeHandle[T]:
        return self._add_scalar(target)

    def wave(self, builder: Callable[[Self], None]) -> Callable[[Self], None]:
        self._waves.append(lambda: builder(self))
        return builder

    async def flush(self) -> None:
        await self._flush_entries(commit=False)

    async def _execute_entries(
        self,
        queries: list[RustCompiledQuery],
        hydrate_classes: list[HydrationTarget],
        *,
        commit: bool,
    ) -> Sequence[tuple[Sequence[object], int]]:
        if isinstance(self._rust_exec, RustTx):
            return await self._rust_exec.execute_pipeline(
                queries, commit=commit, hydrate_classes=hydrate_classes
            )
        if self._read_only_wrap:
            if self._ro_tx is None:
                self._ro_tx = await self._rust_exec.begin(read_only=True)
            tx = self._ro_tx
            if commit:
                self._ro_tx = None
            try:
                return await tx.execute_pipeline(
                    queries, commit=commit, hydrate_classes=hydrate_classes
                )
            except BaseException:
                self._ro_tx = None
                await tx.rollback()
                raise
        return await self._rust_exec.execute_pipeline(queries, hydrate_classes=hydrate_classes)

    async def _resolve_deferred_probes(
        self,
        raw_entries: list[tuple[RustCompiledQuery, _PipeEntry, _EntryProbe]],
    ) -> list[tuple[RustCompiledQuery, _PipeEntry, _PendingProbe | None]]:
        resolved: list[tuple[RustCompiledQuery, _PipeEntry, _PendingProbe | None]] = []
        for compiled, handle, slot in raw_entries:
            if isinstance(slot, _DeferredProbe):
                safe_funcs = await ensure_safe_functions(
                    self._rust_exec, compiled, search_path=self._search_path
                )
                probed, pending = prepare_query_probe(
                    slot.stmt,
                    compiled,
                    safe_functions=safe_funcs,
                    caller_override=slot.caller,
                    active_role=self._active_role,
                    search_path=self._search_path,
                )
                resolved.append((probed, handle, pending))
            else:
                resolved.append((compiled, handle, slot))
        return resolved

    async def _flush_entries(self, *, commit: bool) -> None:
        if not self._entries:
            if commit:
                if isinstance(self._rust_exec, RustTx):
                    await self._rust_exec.commit()
                elif self._ro_tx is not None:
                    tx, self._ro_tx = self._ro_tx, None
                    await tx.commit()
            return
        raw_entries = list(self._entries)
        self._entries.clear()
        entries = await self._resolve_deferred_probes(raw_entries)
        queries = [q for q, _, _ in entries]
        hydrate_classes = [h._hydrate_cls for _, h, _ in entries]
        try:
            results = await self._execute_entries(queries, hydrate_classes, commit=commit)
        except Exception as exc:
            _flush_completed_probes(entries, exc=exc)
            raise
        await _finish_entry_probes(self._rust_exec, entries, results)

    async def _finish(self) -> None:
        final_commit = self._commit or self._read_only_wrap
        wave_idx = 0
        while True:
            is_last_wave = wave_idx >= len(self._waves)
            await self._flush_entries(commit=(final_commit and is_last_wave))
            if is_last_wave:
                break
            builder = self._waves[wave_idx]
            wave_idx += 1
            builder()

    async def _abort(self) -> None:
        if self._ro_tx is not None:
            tx, self._ro_tx = self._ro_tx, None
            await tx.rollback()
