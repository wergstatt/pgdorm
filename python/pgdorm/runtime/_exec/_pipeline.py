from collections.abc import Sequence
from datetime import timedelta
from typing import overload

from pgdorm._pgdorm import RustCompiledQuery, RustTx
from pgdorm.enums import TableLockMode
from pgdorm.model import (
    BoundCol,
    ColBase,
    Create,
    Expr,
    Patch,
    Table,
)
from pgdorm.query import Executable, ResultRow, StageOptions, func, select_expr
from pgdorm.query._internal import compile_lock_table_batch, compile_stage_batch, compile_statement
from pgdorm.runtime._exec._pipeline_read import PipeHandle, ReadPipeline
from pgdorm.runtime._exec._read_executor import _MISSING
from pgdorm.runtime._primitives import (
    AdvisoryLockKey,
    PgKeyValue,
    build_advisory_xact_lock_query,
    build_delete_stmt,
    build_insert_stmt,
    build_update_stmt,
)
lazy from pgdorm.runtime._primitives import Channel, NotifyPayload, resolve_notify

_DEFAULT_STAGE_OPTIONS = StageOptions()


class Pipeline(ReadPipeline):
    """Read-write 1-RTT wire pipeline for `Pool` and `Transaction`."""

    __slots__ = ()

    def add[RetT](self, stmt: Executable[RetT]) -> PipeHandle[RetT]:
        return self._add_stmt(stmt)

    def scalar[T](self, target: Expr[T] | Executable[tuple[T]]) -> PipeHandle[T]:
        return self._add_scalar(target)

    def _add_compiled(self, query: RustCompiledQuery) -> None:
        self._entries.append((query, PipeHandle[ResultRow](None), None))

    @overload
    def insert[T: Table](
        self, row: T | Create[T], *, into: None = None, tag: str | None = None
    ) -> PipeHandle[T]: ...

    @overload
    def insert[T: Table, OutT](
        self, row: T | Create[T], *, into: type[OutT], tag: str | None = None
    ) -> PipeHandle[OutT]: ...

    def insert[T: Table, OutT](
        self, row: T | Create[T], *, into: type[OutT] | None = None, tag: str | None = None
    ) -> PipeHandle[T] | PipeHandle[OutT]:
        return self.add(build_insert_stmt(row, into=into, tag=tag))

    @overload
    def update[T: Table](
        self,
        target: T,
        patch: Patch[T],
        *,
        into: None = None,
        tag: str | None = None,
    ) -> PipeHandle[T]: ...

    @overload
    def update[T: Table, OutT](
        self,
        target: T,
        patch: Patch[T],
        *,
        into: type[OutT],
        tag: str | None = None,
    ) -> PipeHandle[OutT]: ...

    @overload
    def update[T: Table](
        self,
        target: PgKeyValue,
        patch: Patch[T],
        *,
        by: None = None,
        into: None = None,
        tag: str | None = None,
    ) -> PipeHandle[T]: ...

    @overload
    def update[T: Table, OutT](
        self,
        target: PgKeyValue,
        patch: Patch[T],
        *,
        by: None = None,
        into: type[OutT],
        tag: str | None = None,
    ) -> PipeHandle[OutT]: ...

    @overload
    def update[T: Table, V](
        self,
        target: V,
        patch: Patch[T],
        *,
        by: BoundCol[T, V],
        into: None = None,
        tag: str | None = None,
    ) -> PipeHandle[T]: ...

    @overload
    def update[T: Table, V, OutT](
        self,
        target: V,
        patch: Patch[T],
        *,
        by: BoundCol[T, V],
        into: type[OutT],
        tag: str | None = None,
    ) -> PipeHandle[OutT]: ...

    def update(
        self,
        target: object,
        patch: Patch[Table],
        *,
        by: ColBase | None = None,
        into: type[object] | None = None,
        tag: str | None = None,
    ) -> PipeHandle[object]:
        return self.add(build_update_stmt(target, patch, by=by, into=into, tag=tag))

    @overload
    def delete[T: Table](
        self, target: T, /, *, into: None = None, tag: str | None = None
    ) -> PipeHandle[ResultRow]: ...

    @overload
    def delete[T: Table, OutT](
        self, target: T, /, *, into: type[OutT], tag: str | None = None
    ) -> PipeHandle[OutT]: ...

    @overload
    def delete[T: Table](
        self, target: type[T], pk_value: PgKeyValue, /, *, into: None = None, tag: str | None = None
    ) -> PipeHandle[ResultRow]: ...

    @overload
    def delete[T: Table, OutT](
        self, target: type[T], pk_value: PgKeyValue, /, *, into: type[OutT], tag: str | None = None
    ) -> PipeHandle[OutT]: ...

    @overload
    def delete[T: Table, V](
        self, target: BoundCol[T, V], value: V, /, *, into: None = None, tag: str | None = None
    ) -> PipeHandle[ResultRow]: ...

    @overload
    def delete[T: Table, V, OutT](
        self, target: BoundCol[T, V], value: V, /, *, into: type[OutT], tag: str | None = None
    ) -> PipeHandle[OutT]: ...

    def delete(
        self,
        target: object,
        value: object = _MISSING,
        /,
        *,
        into: type[object] | None = None,
        tag: str | None = None,
    ) -> PipeHandle[object]:
        return self.add(
            build_delete_stmt(target, value, has_value=(value is not _MISSING), into=into, tag=tag)
        )

    def advisory_xact_lock(self, key: AdvisoryLockKey, *, shared: bool = False) -> None:
        """Queue a transaction-scoped advisory lock inside a transaction pipeline."""
        in_tx = isinstance(self._rust_exec, RustTx)
        if not in_tx:
            raise RuntimeError(
                "Pipeline.advisory_xact_lock() requires a transaction pipeline "
                "(use `async with pool.transaction() as tx: async with tx.pipeline() as pipe:`)"
            )
        self.add(build_advisory_xact_lock_query(key, shared=shared))

    @overload
    def notify(self, channel: str, payload: NotifyPayload = "") -> None: ...

    @overload
    def notify[T](self, channel: Channel[T], payload: T) -> None: ...

    def notify(self, channel: str | Channel[object], payload: object = "") -> None:
        """Queue a `pg_notify(...)` call in the current 1-RTT pipeline."""
        ch_name, encoded = resolve_notify(channel, payload)
        self._add_compiled(
            compile_statement(
                select_expr(func("pg_notify", ch_name, encoded)),
                search_path=self._search_path,
            )
        )

    def lock(
        self,
        *tables: type[Table],
        mode: TableLockMode,
        timeout: float | timedelta | None = None,
        nowait: bool = False,
        reason: str | None = None,
    ) -> None:
        """Queue deterministic `LOCK TABLE` (with `lock_timeout`) inside a transaction pipeline."""
        in_tx = isinstance(self._rust_exec, RustTx)
        if not in_tx:
            raise RuntimeError(
                "Pipeline.lock() requires a transaction pipeline "
                "(use `async with pool.transaction() as tx: async with tx.pipeline() as pipe:`)"
            )
        for q in compile_lock_table_batch(
            tables,
            mode=mode,
            timeout=timeout,
            nowait=nowait,
            reason=reason,
            search_path=self._search_path,
        ):
            self._add_compiled(q)

    def stage[T: Table](
        self,
        table: type[T],
        rows: Sequence[object],
        options: StageOptions = _DEFAULT_STAGE_OPTIONS,
    ) -> None:
        for compiled in compile_stage_batch(
            table,
            rows,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
            options=options,
        ):
            self._add_compiled(compiled)
