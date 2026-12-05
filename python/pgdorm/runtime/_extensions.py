from collections.abc import Sequence

from pgdorm._pgdorm import PostgresError, RustCompiledDdl, create_extension_ddl
from pgdorm.model import (
    EXTENSION_SCHEMA,
    AnyTable,
    SchemaLintError,
    order_tables_for_ddl,
    required_extensions,
)
from pgdorm.query import compile_type_table_seed
from pgdorm.runtime._executors import Transaction


async def install_required_extensions(tx: Transaction, tables: Sequence[AnyTable]) -> list[str]:
    """Create the extensions `tables` need (idempotent) inside `tx`; return the executed SQL."""
    executed: list[str] = []
    for name in required_extensions(tables):
        ddl = create_extension_ddl(name, EXTENSION_SCHEMA)
        await tx._execute_ddl(ddl)
        executed.append(ddl.sql)
    return executed


async def create_all_tables(
    tx: Transaction,
    tables: Sequence[AnyTable],
    *,
    search_path: str | None,
) -> list[str]:
    """Create extensions, tables (in FK/CTI order), and TypeTable seeds inside `tx`."""
    ordered = order_tables_for_ddl(tables, default_schema=search_path)
    executed = await install_required_extensions(tx, ordered)
    for tbl in ordered:
        ddls = RustCompiledDdl.create_table_from_ir(tbl._to_ir_spec(), default_schema=search_path)
        for ddl in ddls:
            try:
                await tx._execute_ddl(ddl)
            except PostgresError as err:
                if err.sqlstate == "42704" and 'access method "gist"' in err.message:
                    raise SchemaLintError(
                        f"Table {tbl.__name__!r}: a WITHOUT OVERLAPS key column type "
                        "has no GiST operator class, even with `btree_gist`."
                    ) from err
                raise
            executed.append(ddl.sql)
        if tbl.__pg_is_type_table__ and tbl.__pg_type_seeds__:
            schema = tbl.__pg_schema__ or search_path
            seed_sql, compiled = compile_type_table_seed(tbl, search_path=schema)
            await tx._execute_compiled(compiled)
            executed.append(seed_sql)
    return executed


async def drop_all_tables(
    tx: Transaction,
    tables: Sequence[AnyTable],
    *,
    search_path: str | None,
    cascade: bool = False,
) -> list[str]:
    """Drop `tables` in reverse FK/CTI topological order inside `tx` (`DROP TABLE IF EXISTS`)."""
    ordered = order_tables_for_ddl(tables, default_schema=search_path)
    executed: list[str] = []
    for tbl in reversed(ordered):
        # Mirror create_all: temp tables and tables without a known schema stay unqualified so
        # the session search_path resolves the drop to the very relation it created.
        target_schema = (
            None if tbl.__pg_temp_mode__ is not None else tbl.__pg_schema__ or search_path
        )
        ddl = RustCompiledDdl.drop_table(target_schema, tbl.__pg_table__, cascade=cascade)
        await tx._execute_ddl(ddl)
        executed.append(ddl.sql)
    return executed
