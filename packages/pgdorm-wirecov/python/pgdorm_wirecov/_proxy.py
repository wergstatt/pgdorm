import os
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from types import TracebackType
from typing import Self

from pgdorm.testing import (
    SqlBranch,
    SqlBranchKind,
    SqlCallsite,
    SqlCoverageReport,
    SqlQueryCoverage,
)
from pgdorm_wirecov._pgdorm_wirecov import (
    RustBranchSpec,
    RustCoverageProxy,
    RustProxyQuery,
    RustProxyStats,
)

_SRC_COMMENT_RE = re.compile(
    r"/\*\s*src:(?P<file>[^\s:*]+):(?P<line>\d+)(?:\s*\((?P<func>[^)]+)\))?\s*\*/"
)

type CallsiteResolver = Callable[[SqlQueryCoverage], Sequence[SqlCallsite]]


@dataclass(frozen=True, kw_only=True, slots=True)
class ProxyConfigSpec:
    """FFI configuration passed to `RustCoverageProxy.start(spec)`."""

    upstream_dsn: str
    listen_host: str = "127.0.0.1"
    listen_port: int = 0
    include_pg_catalog: bool = False
    capture_probe_sql: bool = False
    schema_override: None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class ProxyStats:
    """Live connection and query coverage counters for a `SqlCoverageProxy`."""

    connections_accepted: int = 0
    connections_active: int = 0
    queries_observed: int = 0
    queries_probed: int = 0
    queries_skipped: int = 0
    ddl_statements_seen: int = 0
    ddl_refreshes: int = 0
    copy_out_unwrapped: int = 0
    copy_in_passthrough: int = 0
    excluded_catalog_queries: int = 0
    probe_errors: int = 0


def _convert_stats(raw: RustProxyStats) -> ProxyStats:
    return ProxyStats(
        connections_accepted=raw.connections_accepted,
        connections_active=raw.connections_active,
        queries_observed=raw.queries_observed,
        queries_probed=raw.queries_probed,
        queries_skipped=raw.queries_skipped,
        ddl_statements_seen=raw.ddl_statements_seen,
        ddl_refreshes=raw.ddl_refreshes,
        copy_out_unwrapped=raw.copy_out_unwrapped,
        copy_in_passthrough=raw.copy_in_passthrough,
        excluded_catalog_queries=raw.excluded_catalog_queries,
        probe_errors=raw.probe_errors,
    )


def _convert_branches(raw_branches: Sequence[RustBranchSpec]) -> tuple[SqlBranch, ...]:
    ordered = sorted(raw_branches, key=lambda b: b.index)
    return tuple(
        SqlBranch(
            branch_id=b.branch_id,
            kind=SqlBranchKind(b.kind),
            outcome=b.outcome,
            sql_fragment=b.sql_fragment,
            description=b.description,
            decision_id=b.decision_id,
        )
        for b in ordered
    )


def _canonicalize_callsites(callsites: Iterable[SqlCallsite]) -> tuple[SqlCallsite, ...]:
    by_loc: dict[tuple[str, int, str], SqlCallsite] = {}
    for cs in callsites:
        key = (cs.file, cs.line, cs.function)
        existing = by_loc.get(key)
        if existing is None or (cs.is_definition and not existing.is_definition):
            by_loc[key] = cs
    return tuple(
        sorted(by_loc.values(), key=lambda c: (not c.is_definition, c.file, c.line, c.function))
    )


def _rel_posix_path(file_path: str, base_dir: Path) -> str:
    raw = file_path.replace("\\", "/")
    p = Path(raw)
    if not p.is_absolute():
        return p.as_posix()
    try:
        return p.resolve().relative_to(base_dir).as_posix()
    except ValueError:
        return p.as_posix()


def _query_sort_key(q: SqlQueryCoverage) -> tuple[str, int, str]:
    if q.callsites:
        first = q.callsites[0]
        return (first.file, first.line, q.shape_hash)
    return ("~", 0, q.shape_hash)


def extract_comment_callsites(
    raw_sql: str | None,
    canonical_sql: str,
) -> tuple[SqlCallsite, ...]:
    """Extract `/* src:<path>:<line> [(<func>)] */` callsite comments from wire SQL."""
    text = raw_sql or canonical_sql
    found: list[SqlCallsite] = []
    for match in _SRC_COMMENT_RE.finditer(text):
        file_path = match.group("file")
        line_no = int(match.group("line"))
        func_name = (match.group("func") or "<sql>").strip() or "<sql>"
        found.append(SqlCallsite(file=file_path, line=line_no, function=func_name))
    return _canonicalize_callsites(found)


def _normalize_callsites(
    callsites: Sequence[SqlCallsite],
    root_path: Path,
) -> tuple[SqlCallsite, ...]:
    return _canonicalize_callsites(
        replace(cs, file=_rel_posix_path(cs.file, root_path)) for cs in callsites
    )


def _convert_proxy_query(
    entry: RustProxyQuery,
    *,
    root_path: Path,
    callsite_resolver: CallsiteResolver | None,
) -> SqlQueryCoverage:
    branches = _convert_branches(entry.branches)
    hit_counts = tuple(entry.hit_counts)
    hit_mask = sum(1 << i for i, c in enumerate(hit_counts) if c > 0)
    comment_callsites = _normalize_callsites(
        extract_comment_callsites(entry.sample_raw_sql, entry.sql),
        root_path,
    )
    query = SqlQueryCoverage(
        shape_hash=f"{entry.shape_hash:016x}",
        sql=entry.sql,
        op_tag=entry.op_tag,
        callsites=comment_callsites,
        branches=branches,
        hit_mask=hit_mask,
        hit_counts=hit_counts,
        executions=entry.executions,
        unprobeable_reason=entry.unprobeable_reason,
        probe_errors=tuple(sorted(entry.probe_errors)),
        probe_sql=entry.probe_sql,
        probe_timing=entry.probe_timing,
    )
    if callsite_resolver is None:
        return query
    resolved = callsite_resolver(query)
    if not resolved:
        return query
    merged = _normalize_callsites((*query.callsites, *resolved), root_path)
    return replace(query, callsites=merged)


class SqlCoverageProxy:
    """Loopback PostgreSQL v3 wire proxy that collects structural SQL branch coverage."""

    __slots__ = (
        "_capture_probe_sql",
        "_closed",
        "_include_pg_catalog",
        "_listen_host",
        "_listen_port",
        "_root",
        "_rust",
        "_upstream_dsn",
    )

    def __init__(
        self,
        upstream_dsn: str,
        *,
        listen_host: str = "127.0.0.1",
        listen_port: int = 0,
        include_pg_catalog: bool = False,
        capture_probe_sql: bool = False,
        root: Path | str | None = None,
    ) -> None:
        self._upstream_dsn = upstream_dsn
        self._listen_host = listen_host
        self._listen_port = listen_port
        self._include_pg_catalog = include_pg_catalog
        self._capture_probe_sql = capture_probe_sql
        self._root = os.path.realpath(str(root) if root is not None else str(Path.cwd()))
        self._rust: RustCoverageProxy | None = None
        self._closed = False

    def _require_rust(self) -> RustCoverageProxy:
        if self._rust is None:
            raise RuntimeError("SqlCoverageProxy has not been started; call await proxy.start().")
        return self._rust

    async def start(self) -> Self:
        if self._rust is not None and not self._closed:
            raise RuntimeError("SqlCoverageProxy is already running.")
        spec = ProxyConfigSpec(
            upstream_dsn=self._upstream_dsn,
            listen_host=self._listen_host,
            listen_port=self._listen_port,
            include_pg_catalog=self._include_pg_catalog,
            capture_probe_sql=self._capture_probe_sql,
        )
        self._rust = await RustCoverageProxy.start(spec)
        self._closed = False
        return self

    async def close(self) -> None:
        if self._rust is None or self._closed:
            return
        self._closed = True
        await self._rust.close()

    async def __aenter__(self) -> Self:
        return await self.start()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.close()

    @property
    def listen_host(self) -> str:
        return self._require_rust().listen_host

    @property
    def listen_port(self) -> int:
        return self._require_rust().listen_port

    @property
    def dsn(self) -> str:
        return self._require_rust().dsn

    async def refresh_catalog(self) -> None:
        await self._require_rust().refresh_catalog()

    def reset(self) -> None:
        self._require_rust().reset()

    def stats(self) -> ProxyStats:
        return _convert_stats(self._require_rust().stats())

    def report(
        self,
        *,
        callsite_resolver: CallsiteResolver | None = None,
    ) -> SqlCoverageReport:
        rust = self._require_rust()
        root_path = Path(self._root)
        queries = tuple(
            sorted(
                (
                    _convert_proxy_query(
                        entry,
                        root_path=root_path,
                        callsite_resolver=callsite_resolver,
                    )
                    for entry in rust.snapshot()
                ),
                key=_query_sort_key,
            )
        )
        return SqlCoverageReport(queries=queries, root=self._root)
