"""Session-level Connection handle passed to `PoolConfig.after_connect` callbacks."""

from pgdorm.query import Executable
from pgdorm.query._internal import compile_statement
from pgdorm.runtime._exec._compile_wire import compiled_to_wire
from pgdorm.runtime._exec._probe_wire import is_sql_cov_active, run_probed_silent
from pgdorm.runtime._exec._read_executor import hydrate_result
from pgdorm.runtime._primitives import (
    PgConnection,
    PoolEngine,
    WireStmt,
    encode_param,
    translate_wire_error,
)


class Connection:
    """Thin typed connection facade passed to `PoolConfig(after_connect=...)`."""

    __slots__ = ("_conn", "_engine", "_search_path")

    def __init__(
        self,
        conn: PgConnection,
        *,
        engine: PoolEngine | None = None,
        search_path: str | None = None,
    ) -> None:
        self._conn = conn
        self._engine = engine
        self._search_path = search_path

    async def all[T](self, stmt: Executable[T]) -> list[T]:
        compiled = compile_statement(stmt, search_path=self._search_path)
        if is_sql_cov_active() and self._engine is not None:
            res = await run_probed_silent(self._conn, self._engine, stmt, compiled)
            return hydrate_result(res, stmt)  # ty: ignore[invalid-explicit-return]
        wire = compiled_to_wire(compiled, silent=True)
        try:
            res = (await self._conn.execute_batch([wire]))[0]
        except BaseException as exc:
            raise translate_wire_error(exc) from exc
        return hydrate_result(res, stmt)  # ty: ignore[invalid-explicit-return]

    async def execute(self, stmt: Executable[object]) -> int:
        compiled = compile_statement(stmt, search_path=self._search_path)
        if is_sql_cov_active() and self._engine is not None:
            res = await run_probed_silent(self._conn, self._engine, stmt, compiled)
            return res.rows_affected
        wire = compiled_to_wire(compiled, silent=True)
        try:
            res = (await self._conn.execute_batch([wire]))[0]
        except BaseException as exc:
            raise translate_wire_error(exc) from exc
        return res.rows_affected

    async def set_config(self, name: str, value: str) -> None:
        p1, f1 = encode_param(name, 25)
        p2, f2 = encode_param(value, 25)
        stmt = WireStmt(
            sql="SELECT set_config($1, $2, false)",
            params=(p1, p2),
            param_formats=(f1, f2),
            param_oids=(25, 25),
            result_binary=True,
            cacheable=False,
            silent=True,
        )
        try:
            await self._conn.execute_batch([stmt])
        except BaseException as exc:
            raise translate_wire_error(exc) from exc
