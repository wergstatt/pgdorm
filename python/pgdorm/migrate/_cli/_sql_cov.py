import asyncio
import json
import math
import re
import signal
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from pgdorm.migrate._cli._types import CmdResult, SqlCovCmd
from pgdorm.runtime import (
    CallsiteResolver,
    SqlCallsite,
    SqlCoverageProxy,
    SqlCoverageReport,
    SqlQueryCoverage,
    SqlReportTargets,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class _SourceMapPattern:
    regex: re.Pattern[str] | None
    contains: str | None
    callsites: tuple[SqlCallsite, ...]


def parse_listen_addr(raw: str) -> tuple[str, int]:
    """Parse `HOST:PORT` or `[IPV6]:PORT` into `(host, port)`."""
    text = raw.strip()
    if text.startswith("["):
        end = text.find("]")
        if end < 0 or end + 1 >= len(text) or text[end + 1] != ":":
            raise ValueError(f"Invalid --listen address: {raw!r} (expected HOST:PORT).")
        host = text[1:end]
        port_text = text[end + 2 :]
    else:
        if ":" not in text:
            raise ValueError(f"Invalid --listen address: {raw!r} (expected HOST:PORT).")
        host, port_text = text.rsplit(":", 1)
    if not host:
        raise ValueError(f"Invalid --listen host in {raw!r}.")
    try:
        port = int(port_text)
    except ValueError as exc:
        raise ValueError(f"Invalid --listen port in {raw!r}.") from exc
    if not (0 <= port <= 65535):
        raise ValueError(f"--listen port must be between 0 and 65535 (got {port}).")
    return host, port


def _parse_callsite_obj(raw: object) -> SqlCallsite:
    if not isinstance(raw, Mapping):
        raise TypeError(f"Expected callsite object in source map, got {type(raw).__name__}.")
    file_val = raw.get("file")
    line_val = raw.get("line")
    func_val = raw.get("function", "<sql>")
    if not isinstance(file_val, str) or not file_val:
        raise ValueError("Source map callsite requires non-empty string 'file'.")
    if isinstance(line_val, bool) or not isinstance(line_val, int) or line_val < 1:
        raise ValueError("Source map callsite requires positive integer 'line'.")
    if not isinstance(func_val, str):
        raise TypeError("Source map callsite 'function' must be a string.")
    return SqlCallsite(file=file_val, line=line_val, function=func_val or "<sql>")


def _parse_callsite_list(raw: object) -> tuple[SqlCallsite, ...]:
    if isinstance(raw, Mapping):
        return (_parse_callsite_obj(raw),)
    if isinstance(raw, list):
        return tuple(_parse_callsite_obj(item) for item in raw)
    raise TypeError(f"Expected callsite object or list in source map, got {type(raw).__name__}.")


def _parse_pattern_entry(raw: object) -> _SourceMapPattern:
    if not isinstance(raw, Mapping):
        raise TypeError("Source map pattern entry must be a JSON object.")
    regex_text = raw.get("regex")
    contains_text = raw.get("contains")
    compiled = None
    if regex_text is not None:
        if not isinstance(regex_text, str):
            raise TypeError("Source map pattern 'regex' must be a string.")
        compiled = re.compile(regex_text, re.DOTALL)
    if contains_text is not None and not isinstance(contains_text, str):
        raise TypeError("Source map pattern 'contains' must be a string.")
    if compiled is None and contains_text is None:
        raise ValueError("Source map pattern entry must specify 'regex' or 'contains'.")
    raw_cs = raw.get("callsites")
    callsites = _parse_callsite_list(raw_cs) if raw_cs is not None else (_parse_callsite_obj(raw),)
    return _SourceMapPattern(regex=compiled, contains=contains_text, callsites=callsites)


def _parse_shapes_map(raw_shapes: object) -> dict[str, tuple[SqlCallsite, ...]]:
    if raw_shapes is None:
        return {}
    if not isinstance(raw_shapes, Mapping):
        raise TypeError("--source-map 'shapes' must be a JSON object.")
    return {
        str(shape_key).lower(): _parse_callsite_list(entry)
        for shape_key, entry in raw_shapes.items()
    }


def _parse_patterns_list(raw_patterns: object) -> tuple[_SourceMapPattern, ...]:
    if raw_patterns is None:
        return ()
    if not isinstance(raw_patterns, list):
        raise TypeError("--source-map 'patterns' must be a JSON array.")
    return tuple(_parse_pattern_entry(entry) for entry in raw_patterns)


def _pattern_matches(pat: _SourceMapPattern, sql: str) -> bool:
    if pat.contains is not None and pat.contains not in sql:
        return False
    return not (pat.regex is not None and pat.regex.search(sql) is None)


def load_source_map(path: Path) -> CallsiteResolver:
    """Load a JSON source-map file into a `CallsiteResolver` for external SQL attribution."""
    try:
        parsed: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Failed to read --source-map {path}: {exc}") from exc
    if not isinstance(parsed, Mapping):
        raise TypeError(f"--source-map {path} must contain a JSON object.")

    by_shape = _parse_shapes_map(parsed.get("shapes"))
    frozen_patterns = _parse_patterns_list(parsed.get("patterns"))

    def _resolve(query: SqlQueryCoverage) -> Sequence[SqlCallsite]:
        out: list[SqlCallsite] = list(by_shape.get(query.shape_hash.lower(), ()))
        for pat in frozen_patterns:
            if _pattern_matches(pat, query.sql):
                out.extend(pat.callsites)
        return out

    return _resolve


def evaluate_sql_cov_gates(report: SqlCoverageReport, cmd: SqlCovCmd) -> str | None:
    """Evaluate `--fail-on-probe-error`, `--fail-on-unprobeable`, and `--fail-under`."""
    if cmd.fail_on_probe_error and report.probe_error_queries:
        return (
            f"SQL coverage observed {len(report.probe_error_queries)} query(ies) with "
            "probe errors (--fail-on-probe-error)."
        )
    if cmd.fail_on_unprobeable and report.unacknowledged_unprobeable_queries:
        return (
            f"SQL coverage observed {len(report.unacknowledged_unprobeable_queries)} "
            "unprobeable query(ies) (--fail-on-unprobeable)."
        )
    if cmd.fail_under is None:
        return None
    if cmd.fail_under > 0.0 and report.total_branches == 0:
        return (
            f"Required SQL branch coverage >= {cmd.fail_under:.1f}%, "
            "but 0 coverable SQL branches were observed."
        )
    if report.total_branches > 0 and report.coverage_pct < cmd.fail_under:
        return (
            f"SQL branch coverage {report.coverage_pct:.2f}% "
            f"({report.covered_branches}/{report.total_branches}) "
            f"is below --fail-under={cmd.fail_under:.1f}%."
        )
    return None


def _validate_fail_under(value: float | None) -> None:
    if value is not None and (math.isnan(value) or value < 0.0 or value > 100.0):
        raise ValueError(f"--fail-under must be between 0 and 100 (got {value!r}).")


async def _wait_for_shutdown_signal() -> None:
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    installed: list[signal.Signals] = []
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
            installed.append(sig)
        except NotImplementedError:  # pragma: no cover - Windows event loop fallback
            pass
    try:
        await stop_event.wait()
    finally:
        for sig in installed:
            loop.remove_signal_handler(sig)


async def run_sql_cov(cmd: SqlCovCmd, dsn: str, *, as_json: bool = False) -> CmdResult:
    """Start `SqlCoverageProxy`, run wrapped command or daemon mode, and emit coverage reports."""
    try:
        _validate_fail_under(cmd.fail_under)
        listen_host, listen_port = parse_listen_addr(cmd.listen)
        targets = SqlReportTargets.parse(cmd.reports, default_term_missing=not as_json)
        resolver = load_source_map(cmd.source_map) if cmd.source_map is not None else None
    except (ValueError, TypeError) as exc:
        return CmdResult(output="", stderr=f"Error: {exc}", exit_code=2)

    proxy = SqlCoverageProxy(
        dsn,
        listen_host=listen_host,
        listen_port=listen_port,
        include_pg_catalog=cmd.include_pg_catalog,
        capture_probe_sql=cmd.capture_probe_sql or targets.needs_probe_sql,
        root=cmd.base_dir,
    )
    child_rc = 0
    async with proxy:
        if cmd.command:
            child_env = SqlCoverageProxy.build_child_env(
                dsn,
                proxy.listen_host,
                proxy.listen_port,
                proxy.dsn,
                cmd.dsn_envs,
            )
            proc = await asyncio.create_subprocess_exec(
                *cmd.command,
                env=child_env,
            )
            child_rc = await proc.wait()
        else:
            sys.stderr.write(f"Listening on {proxy.dsn}\n")
            sys.stderr.flush()
            await _wait_for_shutdown_signal()

    report = proxy.report(callsite_resolver=resolver)
    targets.write_files(report, base_dir=cmd.base_dir)
    gate_failure = evaluate_sql_cov_gates(report, cmd)

    if as_json:
        output = report.to_json()
    elif targets.show_term:
        output = report.format_term(show_missing=targets.show_missing, base_dir=cmd.base_dir)
    else:
        output = ""
    stderr = f"FAIL: {gate_failure}" if gate_failure is not None else ""
    exit_code = child_rc if child_rc != 0 else (1 if gate_failure is not None else 0)
    return CmdResult(output=output, stderr=stderr, exit_code=exit_code)
