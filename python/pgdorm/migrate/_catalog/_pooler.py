from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from pgdorm.runtime import Pipeline, Pool, Transaction


def pooler_search_path(pool: Pool) -> dict[str, str]:
    """Transaction-local `search_path` making a transaction-pooled `Pool` resolve like a direct one.

    Poolers reject the `-c search_path="<schema>",public` startup option direct pools send, so the
    server keeps `"$user", public`: unqualified names in `<schema>` stop resolving, and
    `format_type()` / `pg_get_*def()` schema-qualify them (an enum renders as `t_x.mood`).
    """
    if pool.pool_mode == "transaction" and pool._search_path:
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
