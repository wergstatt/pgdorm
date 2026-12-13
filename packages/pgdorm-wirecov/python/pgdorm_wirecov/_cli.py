import asyncio
import inspect
import json
import math
import os
import re
import signal
import sys
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

lazy from cyclopts import App

from pgdorm.testing import SqlCallsite, SqlCoverageReport, SqlQueryCoverage
from pgdorm.typing import SqlReportTargets
from pgdorm_wirecov._proxy import CallsiteResolver, SqlCoverageProxy
lazy from pgdorm_wirecov._cli_parser import build_standalone_app, register_sql_cov_command


@dataclass(frozen=True, kw_only=True, slots=True)
class _SourceMapPattern:
    regex: re.Pattern[str] | None
    contains: str | None
    callsites: tuple[SqlCallsite, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class SqlCovCmd:
    dsn: str | None = None
    config: Path | None = None
    as_json: bool = False
    listen: str = "127.0.0.1:0"
    reports: tuple[str, ...] = ()
    fail_under: float | None = None
    fail_on_probe_error: bool = False
    fail_on_unprobeable: bool = False
    include_pg_catalog: bool = False
    capture_probe_sql: bool = False
    base_dir: Path | None = None
    source_map: Path | None = None
    dsn_envs: tuple[str, ...] = ("DATABASE_URL",)
    command: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class SqlCovResult:
    output: str = ""
    stderr: str = ""
    exit_code: int = 0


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


def build_child_env(
    upstream_dsn: str,
    proxy_host: str,
    proxy_port: int,
    proxy_dsn: str,
    dsn_envs: Sequence[str],
) -> dict[str, str]:
    """Build child process environment pointing libpq and DSN variables at the coverage proxy."""
    env = dict(os.environ)
    for stale_key in (
        "PGHOSTADDR",
        "PGCHANNELBINDING",
        "PGSSLNEGOTIATION",
        "PGSSLROOTCERT",
        "PGSSLCERT",
        "PGSSLKEY",
    ):
        env.pop(stale_key, None)
    pairs: list[tuple[str, str]] = [
        ("PGHOST", proxy_host),
        ("PGPORT", str(proxy_port)),
        ("PGSSLMODE", "disable"),
        *((var_name, proxy_dsn) for var_name in dsn_envs if var_name),
    ]
    parsed = urlsplit(upstream_dsn)
    for env_key, raw_val in (
        ("PGUSER", parsed.username),
        ("PGPASSWORD", parsed.password),
        ("PGDATABASE", parsed.path.lstrip("/")),
    ):
        if raw_val:
            pairs.append((env_key, unquote(raw_val)))
    env.update(pairs)
    return env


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


def _read_pyproject_dsn(config_path: Path | None) -> str | None:
    target = config_path or (Path.cwd() / "pyproject.toml")
    if not target.is_file():
        return None
    data = tomllib.loads(target.read_text(encoding="utf-8"))
    tool = data.get("tool")
    if not isinstance(tool, Mapping):
        return None
    pgdorm_cfg = tool.get("pgdorm")
    if not isinstance(pgdorm_cfg, Mapping):
        return None
    raw = pgdorm_cfg.get("dsn")
    return raw if isinstance(raw, str) and raw else None


def _resolve_dsn(cmd: SqlCovCmd) -> str | None:
    if raw := (cmd.dsn or os.environ.get("DATABASE_URL") or _read_pyproject_dsn(cmd.config)):
        return raw
    sys.stderr.write("Error: no DSN configured. Pass --dsn or set DATABASE_URL.\n")
    return None


async def _wait_for_shutdown_signal() -> None:
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    installed: list[signal.Signals] = []
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
            installed.append(sig)
        except NotImplementedError:
            pass
    try:
        await stop_event.wait()
    finally:
        for sig in installed:
            loop.remove_signal_handler(sig)


async def run_sql_cov(cmd: SqlCovCmd, dsn: str) -> SqlCovResult:
    """Start `SqlCoverageProxy`, run wrapped command or daemon mode, and emit coverage reports."""
    try:
        _validate_fail_under(cmd.fail_under)
        listen_host, listen_port = parse_listen_addr(cmd.listen)
        targets = SqlReportTargets.parse(cmd.reports, default_term_missing=not cmd.as_json)
        resolver = load_source_map(cmd.source_map) if cmd.source_map is not None else None
    except (ValueError, TypeError) as exc:
        return SqlCovResult(output="", stderr=f"Error: {exc}", exit_code=2)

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
            child_env = build_child_env(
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

    if cmd.as_json:
        output = report.to_json()
    elif targets.show_term:
        output = report.format_term(show_missing=targets.show_missing, base_dir=cmd.base_dir)
    else:
        output = ""
    stderr = f"FAIL: {gate_failure}" if gate_failure is not None else ""
    exit_code = child_rc if child_rc != 0 else (1 if gate_failure is not None else 0)
    return SqlCovResult(output=output, stderr=stderr, exit_code=exit_code)


async def execute_sql_cov_cmd(cmd: SqlCovCmd) -> int:
    dsn = _resolve_dsn(cmd)
    if dsn is None:
        return 1
    res = await run_sql_cov(cmd, dsn)
    if res.stderr:
        sys.stderr.write(f"{res.stderr}\n")
    if res.output:
        sys.stdout.write(f"{res.output}\n")
    return res.exit_code


def register_cli(app: App) -> None:
    """Register `pgdorm sql-cov` on the core `pgdorm` Cyclopts app via `pgdorm.cli`."""
    register_sql_cov_command(app)


async def run_wirecov_cli(argv: Sequence[str]) -> int:
    try:
        app = build_standalone_app()
    except ModuleNotFoundError as exc:
        if exc.name == "cyclopts":
            sys.stderr.write(
                "Error: the `pgdorm-wirecov` CLI requires the optional 'cli' extra.\n"
                'Install it with: uv add "pgdorm-wirecov[cli]" '
                '(or pip install "pgdorm-wirecov[cli]").\n'
            )
            return 1
        raise
    res: object = app(list(argv), result_action="return_value")
    if res is None:
        return 0
    if inspect.isawaitable(res):
        awaited: object = await res
        assert isinstance(awaited, int)
        return awaited
    assert isinstance(res, int)
    return res


def main(argv: Sequence[str] | None = None) -> int:
    return asyncio.run(run_wirecov_cli(list(argv) if argv is not None else sys.argv[1:]))
