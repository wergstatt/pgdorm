"""Credential, search_path, loop-bucket, and silent-query helpers for PoolEngine."""

import asyncio
import inspect
from collections import deque
from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from pgdorm.runtime._primitives._codecs_oids import oid_for_pg_type_name
from pgdorm.runtime._primitives._driver_conn import PgConnection, PgConnOptions
from pgdorm.runtime._primitives._options import PoolConfig
from pgdorm.runtime._primitives._wire_types import WireStmt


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
    oids_list: list[int] = []
    for i in range(len(params_in)):
        oid = param_oids_raw[i] if i < len(param_oids_raw) else 0
        if oid == 0 and i < len(param_types):
            oid = oid_for_pg_type_name(param_types[i])
        oids_list.append(oid)
    return WireStmt(
        sql=sql,
        params=tuple(params_in),
        param_oids=tuple(oids_list),
        result_binary=True,
        cacheable=False,
        silent=True,
    )


def make_silent_wire_stmts(stmts: list[WireStmt]) -> list[WireStmt]:
    return [
        WireStmt(
            sql=s.sql,
            params=s.params,
            param_oids=s.param_oids,
            result_binary=s.result_binary,
            cacheable=False,
            silent=True,
        )
        for s in stmts
    ]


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


async def resolve_secret(provider: object) -> str | None:
    if provider is None:
        return None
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


async def open_raw_connection(
    dsn: str,
    config: PoolConfig,
    *,
    prepared_statements: bool,
) -> PgConnection:
    pw = await resolve_secret(config.password)
    opts = PgConnOptions(
        password=pw,
        application_name=config.application_name,
        startup_timeout_options=config.startup_timeout_options(),
        prepared_statements=prepared_statements,
        prepare_threshold=config.prepare_threshold,
        stmt_cache_capacity=config.stmt_cache_capacity,
    )
    return await PgConnection.connect(dsn, opts)
