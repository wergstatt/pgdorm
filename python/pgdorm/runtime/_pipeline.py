from collections.abc import Callable, Sequence
from typing import Any, overload

from pgdorm._pgdorm import RustCompiledQuery, RustPool, RustTx
from pgdorm.query import (
    Delete,
    Insert,
    InsertMany,
    InsertSubtype,
    Merge,
    PoolMode,
    Select,
    Update,
    compile_stage_batch,
    compile_statement,
)
from pgdorm.schema import Col, Table


class PipeHandle[RetT]:
    __slots__ = ("_hydrate_table", "_rows", "_rows_affected", "_table")

    def __init__(self, table: type[Table], *, hydrate_table: bool) -> None:
        self._table = table
        self._hydrate_table = hydrate_table
        self._rows: list[Any] | None = None
        self._rows_affected: int = 0

    def _resolve(self, rows: list[Any], rows_affected: int) -> None:
        self._rows = rows
        self._rows_affected = rows_affected

    def all(self) -> list[RetT]:
        if self._rows is None:
            raise RuntimeError("Pipeline has not flushed yet; access handle after `async with`")
        return self._rows

    def one(self) -> RetT:
        rows = self.all()
        if len(rows) != 1:
            raise LookupError(f"Expected exactly 1 row, got {len(rows)}")
        return rows[0]

    @property
    def rows_affected(self) -> int:
        if self._rows is None:
            raise RuntimeError("Pipeline has not flushed yet")
        return self._rows_affected


class Pipeline:
    __slots__ = ("_commit", "_entries", "_pool_mode", "_rust_exec", "_search_path", "_waves")

    def __init__(
        self,
        rust_exec: RustPool | RustTx,
        *,
        search_path: str | None = None,
        pool_mode: PoolMode = "direct",
        commit: bool = False,
    ) -> None:
        self._rust_exec = rust_exec
        self._search_path = search_path
        self._pool_mode: PoolMode = pool_mode
        self._commit = commit
        self._entries: list[tuple[RustCompiledQuery, PipeHandle[Any]]] = []
        self._waves: list[Callable[[Pipeline], None]] = []

    @overload
    def add[RetT](self, stmt: Select[RetT]) -> PipeHandle[RetT]: ...

    @overload
    def add[RetT](
        self,
        stmt: (
            Insert[Any, RetT]
            | InsertMany[Any, RetT]
            | InsertSubtype[Any, RetT]
            | Update[Any, RetT]
            | Delete[Any, RetT]
            | Merge[Any, Any, RetT]
        ),
    ) -> PipeHandle[RetT]: ...

    def add(self, stmt: Any) -> PipeHandle[Any]:
        compiled = compile_statement(stmt, search_path=self._search_path)
        handle: PipeHandle[Any] = PipeHandle(
            stmt._table, hydrate_table=bool(getattr(stmt, "_hydrate_table", False))
        )
        self._entries.append((compiled, handle))
        return handle

    def stage[T: Table](
        self,
        table: type[T],
        rows: Sequence[T],
        *,
        index_on: Sequence[Col[Any]] = (),
        analyze: bool = True,
    ) -> None:
        for compiled in compile_stage_batch(
            table,
            rows,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
            index_on=index_on,
            analyze=analyze,
        ):
            self._entries.append((compiled, PipeHandle(table, hydrate_table=False)))

    def wave(self, builder: Callable[[Pipeline], None]) -> Callable[[Pipeline], None]:
        self._waves.append(builder)
        return builder

    async def flush(self) -> None:
        await self._flush_entries(commit=False)

    async def _flush_entries(self, *, commit: bool) -> None:
        if not self._entries:
            if commit and isinstance(self._rust_exec, RustTx):
                await self._rust_exec.commit()
            return
        queries = [q for q, _ in self._entries]
        entries = list(self._entries)
        self._entries.clear()
        hydrate_classes = [h._table if h._hydrate_table else None for _, h in entries]
        if isinstance(self._rust_exec, RustTx):
            results = await self._rust_exec.execute_pipeline(
                queries, commit=commit, hydrate_classes=hydrate_classes
            )
        else:
            results = await self._rust_exec.execute_pipeline(
                queries, hydrate_classes=hydrate_classes
            )
        for (_, handle), (rows, rows_affected) in zip(entries, results, strict=True):
            handle._resolve(rows, rows_affected)

    async def _finish(self) -> None:
        wave_idx = 0
        while True:
            is_last_wave = wave_idx >= len(self._waves)
            await self._flush_entries(commit=(self._commit and is_last_wave))
            if is_last_wave:
                break
            builder = self._waves[wave_idx]
            wave_idx += 1
            builder(self)
