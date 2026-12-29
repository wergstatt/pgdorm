"""Session-level Connection handle passed to `PoolConfig.after_connect` callbacks."""

from pgdorm.query import Executable
from pgdorm.query._internal import compile_statement
from pgdorm.runtime._exec._read_executor import hydrate_result
from pgdorm.runtime._exec._runner import active_runner
from pgdorm.runtime._primitives import (
    PgConnection,
    PoolEngine,
    WireStmt,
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
        res = await active_runner().run_silent(self._conn, self._engine, stmt, compiled)
        return hydrate_result(res, stmt)

    async def execute(self, stmt: Executable[object]) -> int:
        compiled = compile_statement(stmt, search_path=self._search_path)
        res = await active_runner().run_silent(self._conn, self._engine, stmt, compiled)
        return res.rows_affected

    async def set_config(self, name: str, value: str) -> None:
        stmt = WireStmt(
            sql="SELECT set_config($1, $2, false)",
            params=(name, value),
            param_oids=(25, 25),
            result_binary=True,
            cacheable=False,
            silent=True,
        )
        try:
            await self._conn.execute_batch([stmt])
        except BaseException as exc:
            raise translate_wire_error(exc) from exc
