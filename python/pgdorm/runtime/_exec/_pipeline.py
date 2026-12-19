from collections.abc import Sequence
from datetime import timedelta
from typing import Literal, overload

from pgdorm._pgdorm import RustCompiledQuery, RustTx
from pgdorm.enums import TableLockMode
from pgdorm.model import (
    BoundCol,
    ColBase,
    Create,
    Expr,
    Patch,
    PgValue,
    Table,
)
from pgdorm.query import (
    Executable,
    ResultRow,
    compile_lock_table_batch,
    compile_stage_batch,
    compile_statement,
    func,
    select_expr,
)
from pgdorm.runtime._exec._pipeline_read import PipeHandle, ReadPipeline
from pgdorm.runtime._primitives import (
    AdvisoryLockKey,
    build_advisory_xact_lock_query,
    build_insert_stmt,
    build_update_stmt,
)
lazy from pgdorm.runtime._primitives import NotifyPayload, encode_notify_payload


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
        patch: Patch[T],
        key: PgValue,
        *,
        by: None = None,
        into: None = None,
        tag: str | None = None,
    ) -> PipeHandle[T]: ...

    @overload
    def update[T: Table, OutT](
        self,
        patch: Patch[T],
        key: PgValue,
        *,
        by: None = None,
        into: type[OutT],
        tag: str | None = None,
    ) -> PipeHandle[OutT]: ...

    @overload
    def update[T: Table, V](
        self,
        patch: Patch[T],
        key: V,
        *,
        by: BoundCol[T, V],
        into: None = None,
        tag: str | None = None,
    ) -> PipeHandle[T]: ...

    @overload
    def update[T: Table, V, OutT](
        self,
        patch: Patch[T],
        key: V,
        *,
        by: BoundCol[T, V],
        into: type[OutT],
        tag: str | None = None,
    ) -> PipeHandle[OutT]: ...

    @overload
    def update[T: Table](
        self,
        instance: T,
        patch: Patch[T],
        *,
        into: None = None,
        tag: str | None = None,
    ) -> PipeHandle[T]: ...

    @overload
    def update[T: Table, OutT](
        self,
        instance: T,
        patch: Patch[T],
        *,
        into: type[OutT],
        tag: str | None = None,
    ) -> PipeHandle[OutT]: ...

    def update(
        self,
        first: Patch[Table] | Table,
        second: object,
        *,
        by: ColBase | None = None,
        into: type[object] | None = None,
        tag: str | None = None,
    ) -> PipeHandle[object]:
        return self.add(build_update_stmt(first, second, by=by, into=into, tag=tag))

    def advisory_xact_lock(self, key: AdvisoryLockKey, *, shared: bool = False) -> None:
        """Queue a transaction-scoped advisory lock inside a transaction pipeline."""
        in_tx = isinstance(self._rust_exec, RustTx)
        if not in_tx:
            raise RuntimeError(
                "Pipeline.advisory_xact_lock() requires a transaction pipeline "
                "(use `async with pool.transaction() as tx: async with tx.pipeline() as pipe:`)"
            )
        self.add(build_advisory_xact_lock_query(key, shared=shared))

    def notify(self, channel: str, payload: NotifyPayload = "") -> None:
        """Queue a `pg_notify(...)` call in the current 1-RTT pipeline."""
        encoded = encode_notify_payload(payload)
        self._add_compiled(
            compile_statement(
                select_expr(func("pg_notify", channel, encoded)),
                search_path=self._search_path,
            )
        )

    def lock(
        self,
        *tables: type[Table],
        mode: TableLockMode,
        timeout: str | timedelta | None = None,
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

    @overload
    def stage[T: Table](
        self,
        table: type[T],
        rows: Sequence[T],
        *,
        index_on: Sequence[ColBase] = (),
        analyze: bool = True,
        by_name: Literal[False] = False,
    ) -> None: ...

    @overload
    def stage[T: Table](
        self,
        table: type[T],
        rows: Sequence[object],
        *,
        index_on: Sequence[ColBase] = (),
        analyze: bool = True,
        by_name: Literal[True],
        exclude: Sequence[ColBase | str] = (),
    ) -> None: ...

    def stage[T: Table](
        self,
        table: type[T],
        rows: Sequence[object],
        *,
        index_on: Sequence[ColBase] = (),
        analyze: bool = True,
        by_name: bool = False,
        exclude: Sequence[ColBase | str] = (),
    ) -> None:
        for compiled in compile_stage_batch(
            table,
            rows,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
            index_on=index_on,
            analyze=analyze,
            by_name=by_name,
            exclude=exclude,
        ):
            self._add_compiled(compiled)
