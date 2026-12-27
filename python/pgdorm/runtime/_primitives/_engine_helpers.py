"""Credential, search_path, loop-bucket, and session-attribute helpers for PoolEngine."""

import asyncio
import inspect
from collections import deque
from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from pgdorm.runtime._primitives._codecs_enc import encode_param
from pgdorm.runtime._primitives._codecs_oids import oid_for_pg_type_name
from pgdorm.runtime._primitives._dsn import ParsedDsn, ParsedHost
from pgdorm.runtime._primitives._errors import WireTransportError, translate_wire_error
from pgdorm.runtime._primitives._hydrate import hydrate_rows
from pgdorm.runtime._primitives._options import PoolConfig
from pgdorm.runtime._primitives._wire import PgConnection, PgConnOptions
from pgdorm.runtime._primitives._wire_types import ColumnDesc, WireStmt


class LoopBucket:
    """Event-loop-bound semaphore and connection queues for multi-loop & free-threaded safety."""

    __slots__ = ("idle", "in_use", "loop", "sem", "waiters")

    def __init__(self, loop: asyncio.AbstractEventLoop, max_size: int) -> None:
        self.loop = loop
        self.sem = asyncio.Semaphore(max_size)
        self.idle: deque[PgConnection] = deque()
        self.in_use: set[PgConnection] = set()
        self.waiters = 0


@runtime_checkable
class _CompiledSqlProto(Protocol):
    sql: str


@runtime_checkable
class _HasParamsProto(Protocol):
    params: Sequence[object]


@runtime_checkable
class _HasParamTypesProto(Protocol):
    param_types: Sequence[str]


@runtime_checkable
class _HasParamOidsProto(Protocol):
    param_oids: Sequence[int]


def compiled_to_silent_wire(compiled: object) -> WireStmt:
    sql = compiled.sql if isinstance(compiled, _CompiledSqlProto) else ""
    params_in = compiled.params if isinstance(compiled, _HasParamsProto) else ()
    param_types = compiled.param_types if isinstance(compiled, _HasParamTypesProto) else ()
    param_oids_raw = compiled.param_oids if isinstance(compiled, _HasParamOidsProto) else ()
    enc_params: list[bytes | None] = []
    fmts: list[int] = []
    oids: list[int] = []
    for i, val in enumerate(params_in):
        oid = param_oids_raw[i] if i < len(param_oids_raw) else 0
        if oid == 0 and i < len(param_types):
            oid = oid_for_pg_type_name(param_types[i])
        p, f = encode_param(val, oid)
        enc_params.append(p)
        fmts.append(f)
        oids.append(oid)
    return WireStmt(
        sql=sql,
        params=tuple(enc_params),
        param_formats=tuple(fmts),
        param_oids=tuple(oids),
        result_binary=True,
        cacheable=False,
        silent=True,
    )


def make_silent_wire_stmts(stmts: list[WireStmt]) -> list[WireStmt]:
    return [
        WireStmt(
            sql=s.sql,
            params=s.params,
            param_formats=s.param_formats,
            param_oids=s.param_oids,
            result_binary=s.result_binary,
            cacheable=False,
            silent=True,
        )
        for s in stmts
    ]


def hydrate_silent_rows(
    raw_rows: list[bytes], columns: tuple[ColumnDesc, ...]
) -> list[tuple[object, ...]]:
    return hydrate_rows(raw_rows, columns)  # ty: ignore[invalid-explicit-return]


def quote_pg_ident(ident: str) -> str:
    return '"' + ident.replace('"', '""') + '"'


def format_search_path(search_path: str | list[str] | tuple[str, ...] | None) -> str | None:
    if search_path is None:
        return None
    if isinstance(search_path, str):
        return quote_pg_ident(search_path)
    if not search_path:
        return None
    return ", ".join(quote_pg_ident(s) for s in search_path)


async def resolve_secret(provider: object, fallback: str | None) -> str:
    if provider is None:
        return fallback or ""
    if isinstance(provider, str):
        return provider
    if callable(provider):
        res = provider()
        if inspect.isawaitable(res):
            res = await res
        if isinstance(res, str):
            return res
        raise TypeError(f"Credential provider must return str, got {type(res).__name__}")
    raise TypeError(
        f"password must be str or callable returning str, got {type(provider).__name__}"
    )


def validate_secret_provider(provider: object, name: str) -> None:
    if provider is not None and not isinstance(provider, str) and not callable(provider):
        raise TypeError(f"{name} must be a str or callable, got {type(provider).__name__}")


async def check_session_attrs(conn: PgConnection, tsa: str) -> bool:
    if tsa == "any":
        return True
    res = await conn.execute_batch(
        [WireStmt(sql="SHOW transaction_read_only", result_binary=False, cacheable=False)]
    )
    is_ro = bool(res and res[0].raw_rows and b"on" in res[0].raw_rows[0])
    if tsa in ("read-write", "primary"):
        return not is_ro
    if tsa in ("read-only", "standby", "prefer-standby"):
        return is_ro
    return True


async def _connect_single_host(
    dsn: ParsedDsn, host: ParsedHost, opts: PgConnOptions
) -> PgConnection:
    coro = PgConnection.connect(host, dsn, opts)
    if dsn.connect_timeout is not None:
        return await asyncio.wait_for(coro, timeout=dsn.connect_timeout)
    return await coro


async def _try_connect_host(
    dsn: ParsedDsn, host: ParsedHost, opts: PgConnOptions
) -> tuple[PgConnection | None, BaseException | None]:
    try:
        return await _connect_single_host(dsn, host, opts), None
    except TimeoutError as exc:
        return None, exc
    except Exception as exc:  # noqa: BLE001 — fail over to next configured host
        return None, translate_wire_error(exc)


async def open_raw_connection(
    dsn: ParsedDsn,
    config: PoolConfig,
    *,
    prepared_statements: bool,
) -> PgConnection:
    pw = await resolve_secret(config.password, dsn.password)
    tok = await resolve_secret(config.oauth_token, None) if config.oauth_token is not None else None
    opts = PgConnOptions(
        password=pw,
        oauth_token=tok,
        application_name=config.application_name,
        startup_timeout_options=config.startup_timeout_options(),
        prepared_statements=prepared_statements,
        prepare_threshold=config.prepare_threshold,
        stmt_cache_capacity=config.stmt_cache_capacity,
    )
    tsa = dsn.target_session_attrs
    last_err: BaseException | None = None
    fallback_conn: PgConnection | None = None
    for host in dsn.hosts:
        conn, err = await _try_connect_host(dsn, host, opts)
        if conn is None:
            last_err = err
            continue
        if await check_session_attrs(conn, tsa):
            if fallback_conn is not None:
                fallback_conn.close()
            return conn
        if tsa == "prefer-standby" and fallback_conn is None:
            fallback_conn = conn
        else:
            conn.close()
    if fallback_conn is not None:
        return fallback_conn
    if last_err is not None:
        raise last_err
    raise WireTransportError(f"No PostgreSQL host satisfied target_session_attrs={tsa!r}")
