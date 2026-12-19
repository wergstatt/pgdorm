import hashlib
from collections.abc import Sequence

from pgdorm._pgdorm import auto_pg_ident, clamp_pg_ident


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
    using: str | None = None,
    opclass: str | None = None,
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
    if using is not None:
        using_norm = using.strip().lower()
        if using_norm and using_norm != "btree":
            parts.extend(("|u:", using_norm))
    if opclass is not None:
        oc_norm = opclass.strip()
        if oc_norm:
            parts.extend(("|oc:", oc_norm))
    return auto_pg_ident("ix", table, parts)


def auto_ck_ident(table: str, expr_sql: str) -> str:
    return auto_pg_ident("ck", table, [expr_sql.strip()])


def auto_temporal_ident(table: str, cols: Sequence[str], range_col: str, *, is_pk: bool) -> str:
    return auto_pg_ident("tp" if is_pk else "tu", table, [*cols, range_col])


def auto_nn_ident(table: str, col: str) -> str:
    return auto_pg_ident("nn", table, [col])


def expr_slug(expr_sql: str) -> str:
    """Deterministic short identifier slug for an expression index column."""
    return f"expr_{hashlib.blake2b(expr_sql.encode(), digest_size=4).hexdigest()}"


def auto_ex_ident(
    table: str,
    using: str,
    elements: Sequence[tuple[str, str]],
    where_sql: str | None = None,
) -> str:
    payload = "|".join(
        (
            table,
            using.strip().lower(),
            ",".join(f"{col}:{op}" for col, op in elements),
            where_sql.strip() if where_sql is not None else "",
        )
    )
    digest = hashlib.blake2b(payload.encode("utf-8"), digest_size=3).hexdigest()
    cols_slug = "__".join(col for col, _ in elements)
    return clamp_pg_ident(f"ex__{table}__{cols_slug}__{digest}")
