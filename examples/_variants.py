from collections.abc import Sequence

import pgdorm as pg
from schema import ALL_TABLES


def replace_tables(
    base: Sequence[type[pg.Table]],
    *replacements: type[pg.Table],
) -> tuple[type[pg.Table], ...]:
    """Return a table group with matching physical tables replaced by evolution variants.

    Each replacement class uses the same singular ``snake_case`` table name as its
    canonical counterpart in ``examples/schema.py`` (or introduces a new table at the end).
    """
    by_name: dict[str, type[pg.Table]] = {t.__pg_table__: t for t in replacements}
    result: list[type[pg.Table]] = []
    seen: set[str] = set()
    for table in base:
        name = table.__pg_table__
        result.append(by_name.get(name, table))
        seen.add(name)
    for table in replacements:
        if table.__pg_table__ not in seen:
            result.append(table)
    return tuple(result)


RENOVATED_TABLES: tuple[type[pg.Table], ...] = ALL_TABLES
