import hashlib
from collections.abc import Sequence

from pgdorm._pgdorm import auto_pg_ident


def auto_pk_ident(table: str, cols: Sequence[str]) -> str:
    return auto_pg_ident("pk", table, list(cols))


def auto_uq_ident(table: str, cols: Sequence[str]) -> str:
    return auto_pg_ident("uq", table, list(cols))


def auto_fk_ident(table: str, cols: Sequence[str], ref_table: str, ref_cols: Sequence[str]) -> str:
    return auto_pg_ident("fk", table, [*cols, "->", ref_table, *ref_cols])


def _normalize_active_opclasses(opclasses: Sequence[str | None]) -> tuple[str, ...]:
    trimmed = [oc.strip() if oc is not None else "" for oc in opclasses]
    end = 0
    for idx, entry in enumerate(trimmed):
        if entry:
            end = idx + 1
    return tuple(trimmed[:end])


def auto_ix_ident(
    table: str,
    cols: Sequence[str],
    orders: Sequence[str] = (),
    *,
    unique: bool = False,
    where_sql: str | None = None,
    using: str | None = None,
    opclasses: Sequence[str | None] = (),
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
    active_ocs = _normalize_active_opclasses(opclasses)
    if active_ocs:
        parts.extend(("|oc:", *active_ocs))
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
    parts = [
        using.strip().lower(),
        *(f"{col}:{op}" for col, op in elements),
        where_sql.strip() if where_sql is not None else "",
    ]
    return auto_pg_ident("ex", table, parts)
