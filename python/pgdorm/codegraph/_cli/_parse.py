"""Zero-dependency CLI argument parser for `pgdorm-codegraph`."""

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

CLI_HELP = """Usage: pgdorm-codegraph <command> [options]

Commands:
  init              Initialize disposable `_pgdc` schema
  sync              Index repository into CodeGraph
  status            Show repository/workspace index status
  query             Search symbols
  explore           Explore area with snippets & neighborhood
  node              Inspect symbol or file outline
  callers           List callers of a symbol
  callees           List callees of a symbol
  impact            Compute reverse impact blast radius
  affected          Find impacted tests/docs from changed files or VCS diff
  test              Run or list selectively impacted tests (live PG or <80ms offline cache)
  trace             Find shortest path between two symbols
  schema            Inspect ORM tables, columns, and FKs
  audit             Run architectural guardrail audit
  viz               Render Graphviz DOT/SVG visualization (schema|layers|dataflow|calls)
  ingest-telemetry  Ingest SQL coverage and VCS churn telemetry
  stats             Show CodeGraph QueryLog usage stats
  drop-workspace    Drop a non-base overlay workspace
  serve             Start MCP JSON-RPC stdio server (--mcp)
"""

_VALUE_FLAGS: dict[str, str] = {
    "--dsn": "dsn",
    "--root": "root",
    "--repo-key": "repo_key",
    "--workspace": "workspace",
    "--rev": "rev",
    "--from": "from_rev",
    "--to": "to_rev",
    "--tier": "tier",
    "--limit": "limit",
    "--offset": "offset",
    "--max-depth": "max_depth",
    "--direction": "direction",
    "--scope": "caller_scope",
    "--sql-cov": "sql_cov",
    "--mode": "viz_mode",
    "--format": "viz_format",
    "--target": "target",
    "--days": "days",
}
_BOOL_FLAGS: dict[str, tuple[str, bool]] = {
    "--reset": ("reset", True),
    "--diff": ("diff", True),
    "--stack": ("stack", True),
    "--node-ids": ("node_ids", True),
    "--dry-run": ("dry_run", True),
    "--json": ("as_json", True),
    "--no-code": ("include_code", False),
    "--include-docs": ("include_docs", True),
    "--include-tests": ("include_tests", True),
    "--no-sync": ("no_sync", True),
    "--show-snippets": ("show_snippets", True),
    "--with-metrics": ("with_metrics", True),
    "--mcp": ("mcp", True),
}
_INT_FIELDS: frozenset[str] = frozenset({"limit", "offset", "max_depth", "days"})
_PATH_FIELDS: frozenset[str] = frozenset({"root", "sql_cov"})


@dataclass(frozen=True, kw_only=True, slots=True)
class ParsedCommand:
    name: str
    dsn: str | None = None
    root: Path | None = None
    repo_key: str | None = None
    workspace: str | None = None
    reset: bool = False
    query: str = ""
    symbol: str = ""
    source: str = ""
    target: str | None = None
    files: tuple[str, ...] = ()
    diff: bool = False
    rev: str | None = None
    from_rev: str | None = None
    to_rev: str | None = None
    stack: bool = False
    tier: str = "all"
    node_ids: bool = False
    dry_run: bool = False
    as_json: bool = False
    limit: int = 20
    offset: int = 0
    max_depth: int = 4
    direction: str = "forward"
    include_code: bool = True
    include_docs: bool = False
    include_tests: bool = False
    no_sync: bool = False
    caller_scope: str = "all"
    show_snippets: bool = False
    with_metrics: bool = False
    sql_cov: Path | None = None
    viz_mode: str = "dataflow"
    viz_format: str = "dot"
    days: int = 30
    mcp: bool = False


def _coerce_flag_value(field_name: str, raw: str) -> object:
    if field_name in _INT_FIELDS:
        return int(raw)
    if field_name in _PATH_FIELDS:
        return Path(raw)
    return raw


def _parse_tokens(argv: Sequence[str], opts: dict[str, object]) -> list[str]:
    pos: list[str] = []
    i = 1
    while i < len(argv):
        tok = argv[i]
        if tok in _VALUE_FLAGS:
            if i + 1 >= len(argv):
                raise ValueError(f"Missing value for {tok}")
            fname = _VALUE_FLAGS[tok]
            opts[fname] = _coerce_flag_value(fname, argv[i + 1])
            i += 2
        elif tok in _BOOL_FLAGS:
            fname, flag_val = _BOOL_FLAGS[tok]
            opts[fname] = flag_val
            i += 1
        elif tok.startswith("-"):
            raise ValueError(f"Unknown option: {tok}")
        else:
            pos.append(tok)
            i += 1
    return pos


_POS_FIELD: dict[str, str] = {
    "query": "query",
    "explore": "query",
    "node": "symbol",
    "callers": "symbol",
    "callees": "symbol",
    "impact": "symbol",
    "schema": "target",
    "drop-workspace": "workspace",
}


def _apply_positionals(cmd: str, pos: list[str], opts: dict[str, object]) -> None:
    if cmd in ("affected", "test"):
        opts.update(files=tuple(pos))
        return
    if not pos:
        return
    if cmd == "trace":
        opts.update(source=pos[0])
        if len(pos) >= 2:
            opts.update(target=pos[1])
        return
    if (field_name := _POS_FIELD.get(cmd)) is not None:
        opts[field_name] = pos[0]


def parse_cli_args(argv: Sequence[str]) -> ParsedCommand | None:
    if not argv or argv[0] in ("-h", "--help", "help"):
        return None
    if any(t in ("-h", "--help") for t in argv[1:]):
        return None
    cmd = argv[0]
    opts: dict[str, object] = {"max_depth": 6 if cmd == "trace" else 4}
    pos = _parse_tokens(argv, opts)
    _apply_positionals(cmd, pos, opts)
    return ParsedCommand(name=cmd, **opts)  # ty: ignore[invalid-argument-type]
