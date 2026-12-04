from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager

from pgdorm.enums import PoolMode
from pgdorm.migrate._catalog._models import quote_ident
from pgdorm.model import PgValue
from pgdorm.runtime import Pipeline, Pool, Transaction


def as_int(v: PgValue) -> int:
    if isinstance(v, int) and not isinstance(v, bool):
        return v
    raise TypeError(f"Expected integer catalog value, got {v!r}")  # pragma: no cover


def as_int_list(v: PgValue) -> list[int]:
    raw: PgValue = v or ()
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        return [as_int(n) for n in raw]
    raise TypeError(f"Expected integer sequence catalog value, got {v!r}")  # pragma: no cover


_FK_ACTIONS = frozendict({"r": "RESTRICT", "c": "CASCADE", "d": "SET DEFAULT"})


def pooler_search_path(pool: Pool) -> dict[str, str]:
    """Transaction-local `search_path` making a transaction-pooled `Pool` resolve like a direct one.

    Poolers reject the `-c search_path="<schema>",public` startup option direct pools send, so the
    server keeps `"$user", public`: unqualified names in `<schema>` stop resolving, and
    `format_type()` / `pg_get_*def()` schema-qualify them (an enum renders as `t_x.mood`).
    """
    if pool.pool_mode is PoolMode.TRANSACTION and pool._search_path:
        return {"search_path": '"' + pool._search_path.replace('"', '""') + '",public'}
    return {}


@asynccontextmanager
async def catalog_pipeline(conn: Pool | Transaction) -> AsyncGenerator[Pipeline]:
    """`conn.pipeline()` whose server-rendered catalog text matches direct mode on a pooler.

    The pinned `search_path` rides one fused BEGIN + set_config + reads + COMMIT flush (0 extra
    RTTs).
    """
    if isinstance(conn, Pool) and (pinned := pooler_search_path(conn)):
        async with conn.transaction(local_settings=pinned) as tx, tx.pipeline(commit=True) as pipe:
            yield pipe
    else:
        async with conn.pipeline() as pipe:
            yield pipe


def decode_indoptions(raw_opts: list[int], nkey: int) -> tuple[str, ...]:
    orders = tuple(
        ("DESC" if o & 2 else "DESC NULLS LAST") if o & 1 else ("ASC NULLS FIRST" if o & 2 else "")
        for o in raw_opts[:nkey]
    )
    return orders if any(orders) else ()


def unmanaged_index_reason(
    am_str: str, key_attnums: list[int], natts: int, nkey: int
) -> str | None:
    if am_str != "btree":
        return f"non_btree:{am_str}"
    if any(n == 0 for n in key_attnums):
        return "expression_index"
    return "include_columns" if natts > nkey else None


def decode_confdeltype(
    code: str, setnull_attnums: Sequence[int] | None, col_by_attnum: dict[int, str]
) -> str | None:
    if code == "n":
        if not setnull_attnums:
            return "SET NULL"
        names = ", ".join(
            quote_ident(col_by_attnum[n]) for n in setnull_attnums if n in col_by_attnum
        )
        return f"SET NULL ({names})"
    return _FK_ACTIONS.get(code)
