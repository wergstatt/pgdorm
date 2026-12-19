"""Explicit DSN resolution and native-wire database bootstrap for `pgdorm.codegraph`."""

import os
from urllib.parse import urlsplit, urlunsplit

from pgdorm._pgdorm import PostgresError
from pgdorm.runtime import Pool

ENV_DSN_VAR = "PGDORM_CODEGRAPH_DSN"
_INVALID_CATALOG_SQLSTATE = "3D000"


def resolve_dsn(dsn: str | None = None) -> str:
    """Return an explicit PostgreSQL DSN from argument or `PGDORM_CODEGRAPH_DSN`."""
    candidate = (dsn if dsn is not None else os.environ.get(ENV_DSN_VAR, "")).strip()
    if not candidate:
        raise ValueError(
            "No PostgreSQL DSN configured for pgdorm.codegraph. Pass --dsn or set:\n"
            f'  export {ENV_DSN_VAR}="postgresql://user:pass@localhost:5432/pgdorm_codegraph"'
        )
    return candidate


def _split_database_dsn(dsn: str) -> tuple[str, str]:
    parsed = urlsplit(dsn)
    db_name = parsed.path.lstrip("/")
    if not db_name:
        raise ValueError(f"PostgreSQL DSN is missing a database name: {dsn!r}")
    admin_dsn = urlunsplit(
        (parsed.scheme, parsed.netloc, "/postgres", parsed.query, parsed.fragment)
    )
    return db_name, admin_dsn


async def ensure_database(dsn: str) -> bool:
    """Create the target database via native wire DDL if it returns SQLSTATE `3D000`."""
    db_name, admin_dsn = _split_database_dsn(dsn)
    try:
        pool = await Pool.connect(dsn, max_size=1)
    except PostgresError as exc:
        if exc.sqlstate != _INVALID_CATALOG_SQLSTATE:
            raise
    else:
        await pool.close()
        return False

    async with await Pool.connect(admin_dsn, max_size=1) as admin_pool:
        await admin_pool.create_database(db_name)
    return True
