"""Single-source read/write query and CRUD shortcut mixins (`_ReadExecutor`, `_WriteExecutor`)."""

from collections.abc import Awaitable, Sequence
from typing import overload

from pgdorm.enums import JsonMode
from pgdorm.model import (
    BoundCol,
    Col,
    Create,
    Expr,
    ExprBase,
    OptimisticLockError,
    Patch,
    Table,
)
from pgdorm.query import (
    CompiledQuery,
    Executable,
    PreparedQuery,
    ReadQuery,
    Select,
    insert_many,
    select_expr,
)
from pgdorm.query._internal import compile_statement
from pgdorm.runtime._exec._exec_helpers import MissingErrorArg
from pgdorm.runtime._exec._read_executor import (
    check_one,
    check_one_or_none,
    hydrate_result,
    unpack_scalar_list,
)
from pgdorm.runtime._exec._write_executor import (
    _is_multi_row_capable_dml,
    run_atomic_single_dml,
)
from pgdorm.runtime._primitives import (
    MISSING_ARG,
    Channel,
    ExplainOptions,
    ExplainPlan,
    ExplainPolicy,
    PgKeyValue,
    PoolEngine,
    WireStmtResult,
    build_delete_stmt,
    build_insert_many_stmt,
    build_insert_stmt,
    build_notify_stmt,
    build_update_stmt,
    build_versioned_delete_stmt,
    build_versioned_update_stmt,
    extract_scalar_row,
    hydrate_rows,
    is_insert_row_sequence,
    optimistic_lock_conflict_msg,
    prepare_exists_query,
    prepare_get_query,
    resolve_notify,
)

_MISSING = MISSING_ARG


class _ReadExecutor:
    """Shared read query surface (`all`, `one`, `scalar`, `json`, `get`, `exists`, `explain`)."""

    __slots__ = ()
    _search_path: str | None
    _atomic_single_dml: bool = False

    def _compile(self, stmt: Executable[object] | PreparedQuery[object]) -> CompiledQuery:
        return compile_statement(stmt, search_path=self._search_path)

    def compile(self, stmt: Executable[object] | PreparedQuery[object]) -> CompiledQuery:
        return self._compile(stmt)

    def _exec_query(
        self, stmt: Executable[object], compiled: CompiledQuery
    ) -> Awaitable[WireStmtResult]:
        raise NotImplementedError

    def _exec_json_query(
        self,
        stmt: Executable[object],
        compiled: CompiledQuery,
        *,
        mode: JsonMode,
        single: bool,
        allow_none: bool,
    ) -> Awaitable[bytes | None]:
        raise NotImplementedError

    async def _exec_explain(
        self,
        stmt: Executable[object],
        options: ExplainOptions | None = None,
        *,
        policy: ExplainPolicy | None = None,
    ) -> ExplainPlan:
        raise NotImplementedError

    def _atomic_dml_engine(self) -> tuple[PoolEngine, Sequence[tuple[str, str]]]:
        raise NotImplementedError

    async def _exec_all[T](self, stmt: Executable[T]) -> list[T]:
        compiled = self._compile(stmt)
        res = await self._exec_query(stmt, compiled)
        return hydrate_result(res, stmt)

    async def _exec_one[T](self, stmt: Executable[T], *, error: MissingErrorArg = None) -> T:
        compiled = self._compile(stmt)
        if self._atomic_single_dml and _is_multi_row_capable_dml(stmt):
            engine, settings = self._atomic_dml_engine()
            return await run_atomic_single_dml(
                engine, stmt, compiled, allow_none=False, local_settings=settings, error=error
            )
        res = await self._exec_query(stmt, compiled)
        return check_one(
            hydrate_result(res, stmt),
            op_tag=compiled.op_tag,
            shape_hash=compiled.shape_hash,
            stmt=stmt,
            error=error,
        )

    async def _exec_one_or_none[T](self, stmt: Executable[T]) -> T | None:
        compiled = self._compile(stmt)
        if self._atomic_single_dml and _is_multi_row_capable_dml(stmt):
            engine, settings = self._atomic_dml_engine()
            return await run_atomic_single_dml(
                engine, stmt, compiled, allow_none=True, local_settings=settings
            )
        res = await self._exec_query(stmt, compiled)
        return check_one_or_none(
            hydrate_result(res, stmt),
            op_tag=compiled.op_tag,
            shape_hash=compiled.shape_hash,
            stmt=stmt,
        )

    async def _exec_scalar[V](self, stmt: Executable[tuple[V]] | Expr[V]) -> V:
        q = select_expr(stmt) if isinstance(stmt, ExprBase) else stmt
        if self._atomic_single_dml and _is_multi_row_capable_dml(q):
            compiled = self._compile(q)
            engine, settings = self._atomic_dml_engine()
            return await run_atomic_single_dml(
                engine,
                q,
                compiled,
                allow_none=False,
                local_settings=settings,
                result_kind="scalar",
            )
        return extract_scalar_row(await self._exec_one(q))

    async def _exec_scalar_or_none[V](self, stmt: Executable[tuple[V]] | Expr[V]) -> V | None:
        q = select_expr(stmt) if isinstance(stmt, ExprBase) else stmt
        if self._atomic_single_dml and _is_multi_row_capable_dml(q):
            compiled = self._compile(q)
            engine, settings = self._atomic_dml_engine()
            return await run_atomic_single_dml(
                engine,
                q,
                compiled,
                allow_none=True,
                local_settings=settings,
                result_kind="scalar",
            )
        row = await self._exec_one_or_none(q)
        return None if row is None else extract_scalar_row(row)

    async def _exec_scalars[V](self, stmt: Executable[tuple[V]] | Expr[V]) -> list[V]:
        q = select_expr(stmt) if isinstance(stmt, ExprBase) else stmt
        return unpack_scalar_list(await self._exec_all(q))

    async def _exec_json(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.SERVER
    ) -> bytes:
        compiled = self._compile(stmt)
        out = await self._exec_json_query(stmt, compiled, mode=mode, single=False, allow_none=False)
        assert out is not None
        return out

    async def _exec_json_one(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.SERVER
    ) -> bytes:
        if not isinstance(mode, JsonMode):
            raise TypeError(f"mode must be a JsonMode enum member, got {mode!r}")
        compiled = self._compile(stmt)
        if self._atomic_single_dml and _is_multi_row_capable_dml(stmt):
            engine, settings = self._atomic_dml_engine()
            return await run_atomic_single_dml(
                engine, stmt, compiled, allow_none=False, local_settings=settings, result_kind=mode
            )
        out = await self._exec_json_query(stmt, compiled, mode=mode, single=True, allow_none=False)
        assert out is not None
        return out

    async def _exec_json_one_or_none(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.SERVER
    ) -> bytes | None:
        if not isinstance(mode, JsonMode):
            raise TypeError(f"mode must be a JsonMode enum member, got {mode!r}")
        compiled = self._compile(stmt)
        if self._atomic_single_dml and _is_multi_row_capable_dml(stmt):
            engine, settings = self._atomic_dml_engine()
            return await run_atomic_single_dml(
                engine, stmt, compiled, allow_none=True, local_settings=settings, result_kind=mode
            )
        return await self._exec_json_query(stmt, compiled, mode=mode, single=True, allow_none=True)

    async def all[T](self, stmt: ReadQuery[T]) -> list[T]:
        return await self._exec_all(stmt)

    async def one[T](self, stmt: ReadQuery[T], *, error: MissingErrorArg = None) -> T:
        return await self._exec_one(stmt, error=error)

    async def one_or_none[T](self, stmt: ReadQuery[T]) -> T | None:
        return await self._exec_one_or_none(stmt)

    async def scalar[V](self, stmt: ReadQuery[tuple[V]] | Expr[V]) -> V:
        return await self._exec_scalar(stmt)

    async def scalar_or_none[V](self, stmt: ReadQuery[tuple[V]] | Expr[V]) -> V | None:
        return await self._exec_scalar_or_none(stmt)

    async def scalars[V](self, stmt: ReadQuery[tuple[V]] | Expr[V]) -> list[V]:
        return await self._exec_scalars(stmt)

    async def json(self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.SERVER) -> bytes:
        return await self._exec_json(stmt, mode=mode)

    async def json_one(self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.SERVER) -> bytes:
        return await self._exec_json_one(stmt, mode=mode)

    async def json_one_or_none(
        self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.SERVER
    ) -> bytes | None:
        return await self._exec_json_one_or_none(stmt, mode=mode)

    async def explain(
        self,
        stmt: ReadQuery[object],
        options: ExplainOptions | None = None,
        *,
        policy: ExplainPolicy | None = None,
    ) -> ExplainPlan:
        return await self._exec_explain(stmt, options, policy=policy)

    async def _get_impl(self, target: object, pk_value: object) -> object:
        tbl, stmt, compiled = prepare_get_query(target, pk_value, search_path=self._search_path)
        res = await self._exec_query(stmt, compiled)
        rows = hydrate_rows(res.rows, res.columns, target=tbl)
        return check_one_or_none(
            rows, op_tag=compiled.op_tag, shape_hash=compiled.shape_hash, stmt=stmt
        )

    @overload
    async def get[T: Table](self, target: type[T], pk_value: PgKeyValue) -> T | None: ...

    @overload
    async def get[T: Table, V](self, target: BoundCol[T, V], pk_value: V) -> T | None: ...

    async def get(self, target: object, pk_value: object) -> object:
        return await self._get_impl(target, pk_value)

    async def _exists_impl(self, target: object, value: object = _MISSING) -> bool:
        stmt, compiled = prepare_exists_query(
            target,
            None if value is _MISSING else value,
            has_value=(value is not _MISSING),
            search_path=self._search_path,
        )
        res = await self._exec_query(stmt, compiled)
        return bool(extract_scalar_row(hydrate_rows(res.rows, res.columns)[0]))

    @overload
    async def exists(self, target: Select[object]) -> bool: ...

    @overload
    async def exists(self, target: type[Table], pk_value: PgKeyValue) -> bool: ...

    @overload
    async def exists[T: Table, V](self, target: BoundCol[T, V], pk_value: V) -> bool: ...

    @overload
    async def exists[V](self, target: Col[V], pk_value: V) -> bool: ...

    async def exists(self, target: object, value: object = _MISSING) -> bool:
        if value is _MISSING:
            return await self._exists_impl(target)
        return await self._exists_impl(target, value)


class _WriteExecutor(_ReadExecutor):
    """Shared read-write query surface widening `ReadQuery` to `Executable` plus CRUD shortcuts."""

    __slots__ = ()

    def _before_write(self) -> None:
        return

    async def all[T](self, stmt: Executable[T]) -> list[T]:
        return await self._exec_all(stmt)

    async def one[T](self, stmt: Executable[T], *, error: MissingErrorArg = None) -> T:
        return await self._exec_one(stmt, error=error)

    async def one_or_none[T](self, stmt: Executable[T]) -> T | None:
        return await self._exec_one_or_none(stmt)

    async def scalar[V](self, stmt: Executable[tuple[V]] | Expr[V]) -> V:
        return await self._exec_scalar(stmt)

    async def scalar_or_none[V](self, stmt: Executable[tuple[V]] | Expr[V]) -> V | None:
        return await self._exec_scalar_or_none(stmt)

    async def scalars[V](self, stmt: Executable[tuple[V]] | Expr[V]) -> list[V]:
        return await self._exec_scalars(stmt)

    async def json(self, stmt: Executable[object], *, mode: JsonMode = JsonMode.SERVER) -> bytes:
        return await self._exec_json(stmt, mode=mode)

    async def json_one(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.SERVER
    ) -> bytes:
        return await self._exec_json_one(stmt, mode=mode)

    async def json_one_or_none(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.SERVER
    ) -> bytes | None:
        return await self._exec_json_one_or_none(stmt, mode=mode)

    async def explain(
        self,
        stmt: Executable[object],
        options: ExplainOptions | None = None,
        *,
        policy: ExplainPolicy | None = None,
    ) -> ExplainPlan:
        return await self._exec_explain(stmt, options, policy=policy)

    async def execute(self, stmt: Executable[object]) -> int:
        compiled = self._compile(stmt)
        res = await self._exec_query(stmt, compiled)
        return res.rows_affected

    @overload
    async def insert[T: Table](
        self, row: T | Create[T], *, into: None = None, tag: str | None = None
    ) -> T: ...

    @overload
    async def insert[T: Table, Out](
        self, row: T | Create[T], *, into: type[Out], tag: str | None = None
    ) -> Out: ...

    @overload
    async def insert[T: Table](
        self, row: Sequence[T | Create[T]], *, into: None = None, tag: str | None = None
    ) -> list[T]: ...

    @overload
    async def insert[T: Table, Out](
        self, row: Sequence[T | Create[T]], *, into: type[Out], tag: str | None = None
    ) -> list[Out]: ...

    async def _insert_impl(
        self, row: object, *, into: object = None, tag: str | None = None
    ) -> object:
        if is_insert_row_sequence(row):
            assert isinstance(row, Sequence)
            self._before_write()
            if not row:
                return []
            return await self.all(build_insert_many_stmt(row, into=into, tag=tag))
        return await self.one(build_insert_stmt(row, into=into, tag=tag))

    async def insert(self, row: object, *, into: object = None, tag: str | None = None) -> object:
        return await self._insert_impl(row, into=into, tag=tag)

    async def insert_many[T: Table](self, rows: Sequence[T | Create[T]]) -> list[T]:
        self._before_write()
        if not rows:
            return []
        first = rows[0]
        tbl: type[T] = first._target if isinstance(first, Create) else type(first)
        return await self.all(insert_many(tbl, rows).returning(tbl))

    @overload
    async def update[T: Table](
        self,
        target: T | PgKeyValue,
        patch: Patch[T],
        *,
        by: None = None,
        into: None = None,
        tag: str | None = None,
    ) -> T: ...

    @overload
    async def update[T: Table, Out](
        self,
        target: T | PgKeyValue,
        patch: Patch[T],
        *,
        by: None = None,
        into: type[Out],
        tag: str | None = None,
    ) -> Out: ...

    @overload
    async def update[T: Table, V](
        self,
        target: V,
        patch: Patch[T],
        *,
        by: BoundCol[T, V],
        into: None = None,
        tag: str | None = None,
    ) -> T: ...

    @overload
    async def update[T: Table, V, Out](
        self,
        target: V,
        patch: Patch[T],
        *,
        by: BoundCol[T, V],
        into: type[Out],
        tag: str | None = None,
    ) -> Out: ...

    async def _update_impl(
        self,
        target: object,
        patch: object,
        *,
        by: object = None,
        into: object = None,
        tag: str | None = None,
    ) -> object:
        stmt = build_update_stmt(target, patch, by=by, into=into, tag=tag)
        if (conflict_msg := optimistic_lock_conflict_msg(target, action="updating")) is not None:
            res = await self.one_or_none(stmt)
            if res is None:
                raise OptimisticLockError(conflict_msg)
            return res
        return await self.one(stmt)

    async def update(
        self,
        target: object,
        patch: object,
        *,
        by: object = None,
        into: object = None,
        tag: str | None = None,
    ) -> object:
        return await self._update_impl(target, patch, by=by, into=into, tag=tag)

    @overload
    async def update_versioned[T: Table](
        self, instance: T, patch: Patch[T], *, into: None = None, tag: str | None = None
    ) -> T: ...

    @overload
    async def update_versioned[T: Table, Out](
        self, instance: T, patch: Patch[T], *, into: type[Out], tag: str | None = None
    ) -> Out: ...

    async def update_versioned(
        self,
        instance: Table,
        patch: Patch[Table],
        *,
        into: type[object] | None = None,
        tag: str | None = None,
    ) -> object:
        ret_stmt, cur_ver = build_versioned_update_stmt(instance, patch, into=into, tag=tag)
        res = await self.one_or_none(ret_stmt)
        if res is None:
            raise OptimisticLockError(
                f"Concurrent modification (optimistic lock conflict) updating "
                f"{type(instance).__name__} at version {cur_ver}"
            )
        return res

    @overload
    async def delete(self, target: Table, *, into: None = None, tag: str | None = None) -> bool: ...

    @overload
    async def delete[Out](
        self, target: Table, *, into: type[Out], tag: str | None = None
    ) -> Out: ...

    @overload
    async def delete(
        self,
        target: type[Table],
        pk_value: PgKeyValue,
        *,
        into: None = None,
        tag: str | None = None,
    ) -> bool: ...

    @overload
    async def delete[Out](
        self,
        target: type[Table],
        pk_value: PgKeyValue,
        *,
        into: type[Out],
        tag: str | None = None,
    ) -> Out: ...

    @overload
    async def delete[T: Table, V](
        self,
        target: BoundCol[T, V],
        pk_value: V,
        *,
        into: None = None,
        tag: str | None = None,
    ) -> bool: ...

    @overload
    async def delete[T: Table, V, Out](
        self,
        target: BoundCol[T, V],
        pk_value: V,
        *,
        into: type[Out],
        tag: str | None = None,
    ) -> Out: ...

    async def _delete_impl(
        self,
        target: object,
        pk_value: object = _MISSING,
        *,
        into: object = None,
        tag: str | None = None,
    ) -> object:
        stmt = build_delete_stmt(
            target,
            None if pk_value is _MISSING else pk_value,
            has_value=(pk_value is not _MISSING),
            into=into,
            tag=tag,
        )
        conflict_msg = optimistic_lock_conflict_msg(target, action="deleting")
        if into is not None:
            if conflict_msg is not None:
                res = await self.one_or_none(stmt)
                if res is None:
                    raise OptimisticLockError(conflict_msg)
                return res
            return await self.one(stmt)
        affected = await self.execute(stmt)
        if affected == 0 and conflict_msg is not None:
            raise OptimisticLockError(conflict_msg)
        return affected > 0

    async def delete(
        self,
        target: object,
        pk_value: object = _MISSING,
        *,
        into: object = None,
        tag: str | None = None,
    ) -> object:
        return await self._delete_impl(target, pk_value, into=into, tag=tag)

    async def delete_versioned[T: Table](self, instance: T, *, tag: str | None = None) -> None:
        stmt, cur_ver = build_versioned_delete_stmt(instance, tag=tag)
        if await self.execute(stmt) == 0:
            raise OptimisticLockError(
                f"Concurrent modification (optimistic lock conflict) deleting "
                f"{type(instance).__name__} at version {cur_ver}"
            )

    async def _notify_impl(self, channel: Channel[object], payload: object = "") -> None:
        self._before_write()
        ch_name, wire_payload = resolve_notify(channel, payload)
        await self.execute(build_notify_stmt(ch_name, wire_payload))

    @overload
    async def notify(self, channel: Channel[str], payload: str = "") -> None: ...

    @overload
    async def notify[P](self, channel: Channel[P], payload: P) -> None: ...

    async def notify(self, channel: Channel[object], payload: object = "") -> None:
        await self._notify_impl(channel, payload)


__all__ = [
    "_MISSING",
    "_ReadExecutor",
    "_WriteExecutor",
]
