"""Local cross-release query compatibility verification via zero-execution PG `Describe`."""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from pgdorm.migrate._catalog import MigrationError
from pgdorm.model import JsonValue
from pgdorm.runtime import ReadPool, SqlCoverageReport

_MANIFEST_FORMAT = "pgdorm-query-manifest"


@dataclass(frozen=True, kw_only=True, slots=True)
class QueryManifestEntry:
    """Single compiler-emitted query entry from a release query manifest."""

    shape_hash: str
    sql: str
    op_tag: str | None = None
    callsites: tuple[str, ...] = ()
    param_oids: tuple[int, ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class QueryCompatFailure:
    """Single PostgreSQL `Parse`/`Describe` incompatibility for a manifest query."""

    shape_hash: str
    sql: str
    sqlstate: str
    message: str
    op_tag: str | None = None
    callsites: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "shape_hash": self.shape_hash,
            "op_tag": self.op_tag,
            "sqlstate": self.sqlstate,
            "message": self.message,
            "callsites": list(self.callsites),
            "sql": self.sql,
        }


@dataclass(frozen=True, kw_only=True, slots=True)
class QueryCompatReport:
    """Result of verifying a previous release's query manifest against a target database."""

    checked: int
    failures: tuple[QueryCompatFailure, ...] = ()
    manifest_path: str | None = None

    @property
    def ok(self) -> bool:
        return not self.failures

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "ok": self.ok,
            "checked": self.checked,
            "manifest_path": self.manifest_path,
            "failures": [f.to_dict() for f in self.failures],
        }

    def format_text(self) -> str:
        if self.ok:
            return f"Verified {self.checked} query(ies): all compatible."
        lines = [
            f"Verified {self.checked} query(ies): {len(self.failures)} incompatible query(ies)."
        ]
        for fail in self.failures:
            loc = f" ({fail.callsites[0]})" if fail.callsites else ""
            tag = fail.op_tag or fail.shape_hash
            lines.append(f"  - {tag}{loc} [{fail.sqlstate}]: {fail.message}")
        return "\n".join(lines)

    def assert_compatible(self) -> None:
        if not self.ok:
            raise MigrationError(self.format_text())


def _entries_from_report(report: SqlCoverageReport) -> tuple[QueryManifestEntry, ...]:
    return tuple(
        QueryManifestEntry(
            shape_hash=q.shape_hash,
            sql=q.sql,
            op_tag=q.op_tag,
            callsites=tuple(f"{cs.file}:{cs.line}" for cs in q.callsites),
        )
        for q in sorted(report.queries, key=lambda item: (item.shape_hash, item.sql))
    )


def _parse_callsites(raw: object) -> tuple[str, ...]:
    if not isinstance(raw, list):
        return ()
    out: list[str] = []
    for item in raw:
        if isinstance(item, str):
            out.append(item)
        elif isinstance(item, Mapping):
            f_val = item.get("file")
            l_val = item.get("line")
            if f_val is not None and l_val is not None:
                out.append(f"{f_val}:{l_val}")
    return tuple(out)


def _parse_param_oids(raw: object) -> tuple[int, ...]:
    if not isinstance(raw, list):
        return ()
    out: list[int] = []
    for item in raw:
        if not isinstance(item, int) or isinstance(item, bool) or item < 0:
            raise MigrationError(f"Invalid param_oids entry in query manifest: {item!r}")
        out.append(item)
    return tuple(out)


def _parse_manifest_item(item: object, idx: int) -> QueryManifestEntry:
    if not isinstance(item, Mapping):
        raise MigrationError(f"Query manifest entry #{idx} must be a JSON object.")
    sql = item.get("sql")
    shape_hash = item.get("shape_hash")
    if not isinstance(sql, str) or not sql.strip():
        raise MigrationError(f"Query manifest entry #{idx} requires a non-empty 'sql' string.")
    if not isinstance(shape_hash, str) or not shape_hash.strip():
        raise MigrationError(
            f"Query manifest entry #{idx} requires a non-empty 'shape_hash' string."
        )
    raw_tag = item.get("op_tag")
    op_tag = raw_tag if isinstance(raw_tag, str) else None
    return QueryManifestEntry(
        shape_hash=shape_hash,
        sql=sql,
        op_tag=op_tag,
        callsites=_parse_callsites(item.get("callsites")),
        param_oids=_parse_param_oids(item.get("param_oids")),
    )


def _entries_from_mapping(payload: Mapping[str, JsonValue]) -> tuple[QueryManifestEntry, ...]:
    fmt = payload.get("format")
    if fmt is not None and fmt != _MANIFEST_FORMAT:
        raise MigrationError(f"Unsupported query manifest format: {fmt!r}")
    if fmt is None and "queries" not in payload:
        raise MigrationError("Query manifest JSON must contain a 'queries' list.")
    if fmt is None and "schema_version" in payload:
        return _entries_from_report(SqlCoverageReport.from_payload(payload))
    raw_queries = payload.get("queries")
    if not isinstance(raw_queries, Sequence) or isinstance(raw_queries, (str, bytes)):
        raise MigrationError("Query manifest 'queries' field must be a JSON list.")
    return tuple(_parse_manifest_item(item, i) for i, item in enumerate(raw_queries))


type ManifestSource = Path | str | Mapping[str, JsonValue] | SqlCoverageReport


def load_query_manifest(
    source: ManifestSource,
) -> tuple[tuple[QueryManifestEntry, ...], str | None]:
    """Load compiler-emitted queries from a query manifest or `SqlCoverageReport` JSON."""
    if isinstance(source, SqlCoverageReport):
        return _entries_from_report(source), None
    if isinstance(source, Mapping):
        return _entries_from_mapping(source), None
    path = Path(source)
    try:
        raw_text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise MigrationError(f"Failed to read query manifest '{path}': {exc}") from exc
    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise MigrationError(f"Invalid JSON in query manifest '{path}': {exc}") from exc
    if not isinstance(parsed, Mapping):
        raise MigrationError(f"Query manifest '{path}' must contain a JSON object.")
    return _entries_from_mapping(parsed), str(path)


async def verify_queries_against_pool(
    pool: ReadPool,
    against: ManifestSource,
) -> QueryCompatReport:
    """Verify every query in `against` via zero-execution PG `Describe` in 1 pipeline RTT."""
    entries, manifest_path = load_query_manifest(against)
    if not entries:
        return QueryCompatReport(checked=0, failures=(), manifest_path=manifest_path)
    outcomes = await pool._describe_raw([(e.sql, e.param_oids) for e in entries])
    failures: list[QueryCompatFailure] = []
    for entry, outcome in zip(entries, outcomes, strict=True):
        if outcome.error is not None:
            failures.append(
                QueryCompatFailure(
                    shape_hash=entry.shape_hash,
                    sql=entry.sql,
                    sqlstate=outcome.error.sqlstate or "00000",
                    message=outcome.error.message,
                    op_tag=entry.op_tag,
                    callsites=entry.callsites,
                )
            )
    return QueryCompatReport(
        checked=len(entries),
        failures=tuple(failures),
        manifest_path=manifest_path,
    )


__all__ = [
    "ManifestSource",
    "QueryCompatFailure",
    "QueryCompatReport",
    "QueryManifestEntry",
    "load_query_manifest",
    "verify_queries_against_pool",
]
