from collections.abc import Sequence

from pgdorm._pgdorm import auto_pg_ident


def auto_pk_ident(table: str, cols: Sequence[str]) -> str:
    return auto_pg_ident("pk", table, list(cols))


def auto_uq_ident(table: str, cols: Sequence[str]) -> str:
    return auto_pg_ident("uq", table, list(cols))


def auto_fk_ident(table: str, cols: Sequence[str], ref_table: str, ref_cols: Sequence[str]) -> str:
    return auto_pg_ident("fk", table, [*cols, "->", ref_table, *ref_cols])


def auto_ix_ident(
    table: str,
    cols: Sequence[str],
    orders: Sequence[str] = (),
    *,
    unique: bool = False,
    where_sql: str | None = None,
) -> str:
    parts = [
        *cols,
        "|",
        *orders,
        "|",
        "u" if unique else "n",
        "|",
        where_sql.strip() if where_sql is not None else "",
    ]
    return auto_pg_ident("ix", table, parts)


def auto_ck_ident(table: str, expr_sql: str) -> str:
    return auto_pg_ident("ck", table, [expr_sql.strip()])


def auto_temporal_ident(table: str, cols: Sequence[str], range_col: str, *, is_pk: bool) -> str:
    return auto_pg_ident("tp" if is_pk else "tu", table, [*cols, range_col])


def auto_nn_ident(table: str, col: str) -> str:
    return auto_pg_ident("nn", table, [col])
