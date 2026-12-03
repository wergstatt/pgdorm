from collections.abc import Sequence

from pgdorm._pgdorm import create_extension_ddl
from pgdorm.model import EXTENSION_SCHEMA, Table, required_extensions
from pgdorm.runtime._executors import Transaction


async def install_required_extensions(tx: Transaction, tables: Sequence[type[Table]]) -> list[str]:
    """Create the extensions `tables` need (idempotent) inside `tx`; return the executed SQL."""
    executed: list[str] = []
    for name in required_extensions(tables):
        ddl = create_extension_ddl(name, EXTENSION_SCHEMA)
        await tx._execute_ddl(ddl)
        executed.append(ddl.sql)
    return executed
