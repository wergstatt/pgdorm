from collections.abc import Sequence

from pgdorm._pgdorm import (
    PostgresError,
    RustCompiledDdl,
    RustCompiledQuery,
    create_extension_ddl,
    ddl_as_query,
)
from pgdorm.model import (
    EXTENSION_SCHEMA,
    AnyTable,
    SchemaLintError,
    order_tables_for_ddl,
    required_extensions,
)
from pgdorm.query import compile_type_table_seed
from pgdorm.runtime._executors import Transaction


async def _commit_batch(tx: Transaction, queries: list[RustCompiledQuery]) -> None:
    # One pipeline, one Sync: BEGIN (lazy), every statement, and COMMIT share a single RTT.
    await tx._rust.execute_pipeline(queries, commit=True)
    tx._committed = True


async def create_all_tables(
    tx: Transaction,
    tables: Sequence[AnyTable],
    *,
    search_path: str | None,
) -> list[str]:
    """Create extensions, tables (FK/CTI order), and TypeTable seeds as one committed pipeline.

    `BEGIN`, every statement, and `COMMIT` share a single Sync, so a whole schema costs 1 RTT.
    """
    ordered = order_tables_for_ddl(tables, default_schema=search_path)
    queries: list[RustCompiledQuery] = []
    executed: list[str] = []
    owner_by_sql: dict[str, AnyTable] = {}
    for name in required_extensions(ordered):
        ddl = create_extension_ddl(name, EXTENSION_SCHEMA)
        queries.append(ddl_as_query(ddl))
        executed.append(ddl.sql)
    for tbl in ordered:
        for ddl in RustCompiledDdl.create_table_from_ir(
            tbl._to_ir_spec(), default_schema=search_path
        ):
            queries.append(ddl_as_query(ddl))
            executed.append(ddl.sql)
            owner_by_sql[ddl.sql] = tbl
        if tbl.__pg_is_type_table__ and tbl.__pg_type_seeds__:
            schema = tbl.__pg_schema__ or search_path
            seed_sql, compiled = compile_type_table_seed(tbl, search_path=schema)
            queries.append(compiled)
            executed.append(seed_sql)
    try:
        await _commit_batch(tx, queries)
    except PostgresError as err:
        owner = owner_by_sql.get(err.sql or "")
        if owner is not None and err.sqlstate == "42704" and 'access method "gist"' in err.message:
            raise SchemaLintError(
                f"Table {owner.__name__!r}: a WITHOUT OVERLAPS key column type "
                "has no GiST operator class, even with `btree_gist`."
            ) from err
        raise
    return executed


async def drop_all_tables(
    tx: Transaction,
    tables: Sequence[AnyTable],
    *,
    search_path: str | None,
    cascade: bool = False,
) -> list[str]:
    """Drop `tables` in reverse FK/CTI order (`DROP TABLE IF EXISTS`) as one committed pipeline."""
    ordered = order_tables_for_ddl(tables, default_schema=search_path)
    ddls: list[RustCompiledDdl] = []
    for tbl in reversed(ordered):
        # Mirror create_all: temp tables and tables without a known schema stay unqualified so
        # the session search_path resolves the drop to the very relation it created.
        target_schema = (
            None if tbl.__pg_temp_mode__ is not None else tbl.__pg_schema__ or search_path
        )
        ddls.append(RustCompiledDdl.drop_table(target_schema, tbl.__pg_table__, cascade=cascade))
    await _commit_batch(tx, [ddl_as_query(ddl) for ddl in ddls])
    return [ddl.sql for ddl in ddls]
