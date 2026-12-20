"""Beyond-AST telemetry ingestion: SQL branch coverage shapes and VCS churn hotspots."""

import json
import re
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from pgdorm.codegraph._schema import (
    CodeRepo,
    CodeWorkspace,
    EdgeKindType,
    LanguageType,
    NodeKindType,
    ProvenanceType,
    SymbolEdge,
    SymbolMeta,
    SymbolNode,
)
from pgdorm.codegraph._sync._workspace_ctx import BASE_WORKSPACE
from pgdorm.query import delete, insert_many, select, update
from pgdorm.runtime import Pool, Transaction

TELEMETRY_SQL_COV_FILE = "__telemetry__/sql_cov"
_SQL_TABLE_RE = re.compile(
    r'\b(?:FROM|JOIN|INTO|UPDATE|TABLE)\s+(?:"?[A-Za-z_]\w*"?\.)?"?([A-Za-z_]\w*)"?',
    re.IGNORECASE,
)
_CAMEL_RE = re.compile(r"(?<!^)(?=[A-Z])")
_WRITE_SQL_PREFIXES = ("INSERT", "UPDATE", "DELETE", "MERGE")
_JJ_SUMMARY_PREFIXES = ("A ", "M ", "D ", "R ", "C ")
_CALLABLE_KINDS: frozenset[int] = frozenset(
    {int(NodeKindType.FUNCTION), int(NodeKindType.METHOD), int(NodeKindType.ENTRYPOINT)}
)


class ChurnRunner(Protocol):
    """Callable executing a VCS history command and returning stdout text."""

    def __call__(self, argv: Sequence[str], *, cwd: Path) -> str: ...


@dataclass(frozen=True, kw_only=True, slots=True)
class TelemetryStats:
    """Counters returned by telemetry ingestion routines."""

    sql_shapes_upserted: int = 0
    sql_edges_written: int = 0
    hotspots_updated: int = 0


def _camel_to_snake(name: str) -> str:
    return _CAMEL_RE.sub("_", name).lower()


def _normalize_path(raw: str, root: str = "") -> str:
    cleaned = raw.replace("\\", "/").strip()
    norm_root = root.replace("\\", "/").rstrip("/")
    if norm_root and cleaned.startswith(f"{norm_root}/"):
        cleaned = cleaned[len(norm_root) + 1 :]
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.lstrip("/")


def detect_vcs_churn_command(root: Path, *, limit_commits: int = 200) -> list[str]:
    """Choose `jj` when `.jj` exists, otherwise `git`."""
    if (root / ".jj").exists():
        return ["jj", "--no-pager", "log", "--no-graph", "--summary", "-n", str(limit_commits)]
    return ["git", "log", "--name-only", "--pretty=format:", "-n", str(limit_commits)]


def _default_churn_runner(argv: Sequence[str], *, cwd: Path) -> str:
    try:
        proc = subprocess.run(  # noqa: S603
            list(argv),
            cwd=cwd,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return ""
    return proc.stdout if proc.returncode == 0 else ""


def _parse_jj_summary_path(raw: str) -> str:
    if "{" in raw and "=>" in raw and "}" in raw:
        before, rest = raw.split("{", maxsplit=1)
        inner, after = rest.split("}", maxsplit=1)
        _, new_part = inner.split("=>", maxsplit=1)
        return _normalize_path(f"{before}{new_part.strip()}{after}")
    return _normalize_path(raw)


def parse_churn_output(output: str, *, is_jj: bool) -> dict[str, int]:
    """Count per-file commit touches from `jj log --summary` or `git log --name-only`."""
    counts: dict[str, int] = {}
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if is_jj:
            if not line.startswith(_JJ_SUMMARY_PREFIXES):
                continue
            path = _parse_jj_summary_path(line[2:].strip())
        else:
            path = _normalize_path(line)
        if path:
            counts[path] = counts.get(path, 0) + 1
    return counts


def collect_vcs_churn(
    root: Path,
    *,
    limit_commits: int = 200,
    runner: ChurnRunner | None = None,
) -> dict[str, int]:
    """Collect recent per-file VCS commit churn, returning `{}` if VCS CLI is unavailable."""
    is_jj = (root / ".jj").exists()
    cmd = detect_vcs_churn_command(root, limit_commits=limit_commits)
    exec_fn = runner if runner is not None else _default_churn_runner
    return parse_churn_output(exec_fn(cmd, cwd=root), is_jj=is_jj)


def load_sql_coverage_payload(
    source: Mapping[str, object] | Path | str,
) -> Mapping[str, object]:
    """Load and validate a `_pgdorm_pytest` SQL coverage JSON payload or file path."""
    if isinstance(source, Mapping):
        return source
    path = Path(source)
    try:
        parsed: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Failed to load SQL coverage JSON {path}: {exc}") from exc
    if not isinstance(parsed, Mapping):
        raise TypeError(f"Expected JSON object in SQL coverage file {path}")
    return parsed


def _int_field(mapping: Mapping[str, object], key: str, default: int = 0) -> int:
    val = mapping.get(key)
    return val if isinstance(val, int) and not isinstance(val, bool) else default


def _str_field(mapping: Mapping[str, object], key: str, default: str = "") -> str:
    val = mapping.get(key)
    return val if isinstance(val, str) else default


def _extract_branch_counts(entry: Mapping[str, object]) -> tuple[int, int, int]:
    branches_raw = entry.get("branches")
    default_total = len(branches_raw) if isinstance(branches_raw, list) else 0
    total = _int_field(entry, "total_count", default_total)
    covered = _int_field(entry, "covered_count", -1)
    if covered < 0:
        hex_mask = _str_field(entry, "hit_mask_hex")
        if hex_mask:
            try:
                covered = int(hex_mask, 16).bit_count()
            except ValueError:
                covered = 0
        else:
            covered = 0
    covered = min(covered, total)
    return total, covered, max(0, total - covered)


def _extract_callsites(entry: Mapping[str, object], report_root: str) -> list[tuple[str, int]]:
    raw = entry.get("callsites")
    if not isinstance(raw, list):
        return []
    out: list[tuple[str, int]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        fp = _normalize_path(_str_field(item, "file"), report_root)
        ln = _int_field(item, "line", 1)
        if fp:
            out.append((fp, ln))
    return out


def _find_enclosing_symbol(
    callables: Sequence[tuple[int, int, str]],
    line: int,
) -> str | None:
    best_key: str | None = None
    best_span: int | None = None
    for start, end, sym_key in callables:
        if start <= line <= end:
            span = end - start
            if best_span is None or span < best_span:
                best_span = span
                best_key = sym_key
    return best_key


def _extract_sql_table_names(sql: str) -> tuple[str, ...]:
    seen: dict[str, None] = {}
    for match in _SQL_TABLE_RE.finditer(sql):
        seen[match.group(1).lower()] = None
    return tuple(seen)


async def _resolve_workspace_ids(
    tx: Transaction,
    *,
    repo_key: str,
    workspace: str,
) -> tuple[int, int | None] | None:
    repo_row = await tx.one_or_none(
        select(CodeRepo).columns(CodeRepo.code_repo_id).where(CodeRepo.repo_key == repo_key)
    )
    if repo_row is None:
        return None
    repo_id = int(repo_row[0])
    ws_rows = await tx.all(
        select(CodeWorkspace)
        .columns(CodeWorkspace.code_workspace_id, CodeWorkspace.name)
        .where(
            (CodeWorkspace.code_repo_id == repo_id)
            & CodeWorkspace.name.in_any((workspace, BASE_WORKSPACE))
        )
    )
    by_name = {str(r[1]): int(r[0]) for r in ws_rows}
    if workspace not in by_name:
        return None
    base_ws_id = by_name.get(BASE_WORKSPACE)
    ws_id = by_name[workspace]
    return ws_id, base_ws_id if base_ws_id != ws_id else None


async def _load_symbol_lookup(
    tx: Transaction,
    ws_ids: tuple[int, ...],
) -> tuple[dict[str, str], dict[str, list[tuple[int, int, str]]]]:
    rows = await tx.all(
        select(SymbolNode)
        .columns(
            SymbolNode.symbol_key,
            SymbolNode.node_kind_type_id,
            SymbolNode.name,
            SymbolNode.file_path,
            SymbolNode.start_line,
            SymbolNode.end_line,
        )
        .where(SymbolNode.code_workspace_id.in_any(ws_ids))
    )
    table_by_sql: dict[str, str] = {}
    callables: dict[str, list[tuple[int, int, str]]] = {}
    for r in rows:
        skey = str(r[0])
        kind_id = int(str(r[1]))
        name = str(r[2])
        fp = str(r[3])
        if kind_id == int(NodeKindType.PG_TABLE):
            table_by_sql.setdefault(_camel_to_snake(name), skey)
            table_by_sql.setdefault(name.lower(), skey)
        elif kind_id in _CALLABLE_KINDS:
            callables.setdefault(fp, []).append((int(str(r[4])), int(str(r[5])), skey))
    return table_by_sql, callables


@dataclass(frozen=True, kw_only=True, slots=True)
class _ShapeIngestCtx:
    ws_id: int
    table_by_sql: dict[str, str]
    callables: dict[str, list[tuple[int, int, str]]]
    edges: list[SymbolEdge]


@dataclass(frozen=True, kw_only=True, slots=True)
class _ShapeEdgeSpec:
    shape_key: str
    sql: str
    op_tag: str
    cov_detail: str


def _build_sql_shape_records(
    ws_id: int,
    queries: Sequence[object],
    report_root: str,
    table_by_sql: dict[str, str],
    callables: dict[str, list[tuple[int, int, str]]],
) -> tuple[list[SymbolNode], list[SymbolEdge]]:
    nodes_by_key: dict[str, SymbolNode] = {}
    edges: list[SymbolEdge] = []
    ctx = _ShapeIngestCtx(ws_id=ws_id, table_by_sql=table_by_sql, callables=callables, edges=edges)
    for raw in queries:
        if not isinstance(raw, Mapping):
            continue
        shape_hash = _str_field(raw, "shape_hash")
        if not shape_hash:
            continue
        sql = _str_field(raw, "sql")
        op_tag = _str_field(raw, "op_tag")
        total, covered, missed = _extract_branch_counts(raw)
        execs = _int_field(raw, "executions", 0)
        callsites = _extract_callsites(raw, report_root)
        first_line = callsites[0][1] if callsites else 1
        shape_key = f"sql:{shape_hash}"
        nodes_by_key[shape_key] = SymbolNode(
            code_workspace_id=ws_id,
            file_path=TELEMETRY_SQL_COV_FILE,
            symbol_key=shape_key,
            node_kind_type_id=NodeKindType.SQL_SHAPE,
            language_type_id=LanguageType.PYTHON,
            name=f"{op_tag or 'sql'}:{shape_hash[:10]}",
            qualified_name=f"sql.{op_tag or 'query'}.{shape_hash[:12]}",
            signature=f"{covered}/{total} branches ({execs} execs)",
            start_line=first_line,
            end_line=first_line,
            is_exported=True,
            metadata_json=SymbolMeta(
                shape_hash=shape_hash,
                compiled_sql=sql[:1000],
                total_branches=total,
                covered_branches=covered,
                missed_branches=missed,
                executions=execs,
            ),
        )
        _append_shape_edges(
            ctx,
            _ShapeEdgeSpec(
                shape_key=shape_key, sql=sql, op_tag=op_tag, cov_detail=f"{covered}/{total}"
            ),
            callsites,
        )
    return list(nodes_by_key.values()), edges


def _append_shape_edges(
    ctx: _ShapeIngestCtx,
    spec: _ShapeEdgeSpec,
    callsites: Sequence[tuple[str, int]],
) -> None:
    seen_callers: set[tuple[str, int]] = set()
    for fp, ln in callsites:
        enclosing = _find_enclosing_symbol(ctx.callables.get(fp, ()), ln)
        if enclosing is None or (enclosing, ln) in seen_callers:
            continue
        seen_callers.add((enclosing, ln))
        ctx.edges.append(
            SymbolEdge(
                code_workspace_id=ctx.ws_id,
                file_path=TELEMETRY_SQL_COV_FILE,
                source_key=enclosing,
                target_key=spec.shape_key,
                edge_kind_type_id=EdgeKindType.EXECUTES_SHAPE,
                provenance_type_id=ProvenanceType.RUNTIME_OBSERVED,
                line=ln,
                confidence=100,
                detail=spec.cov_detail,
            )
        )
    is_write = spec.sql.lstrip().upper().startswith(_WRITE_SQL_PREFIXES)
    tbl_edge_kind = EdgeKindType.WRITES_TABLE if is_write else EdgeKindType.READS_TABLE
    for tbl_sql_name in _extract_sql_table_names(spec.sql):
        if (tbl_key := ctx.table_by_sql.get(tbl_sql_name)) is None:
            continue
        ctx.edges.append(
            SymbolEdge(
                code_workspace_id=ctx.ws_id,
                file_path=TELEMETRY_SQL_COV_FILE,
                source_key=spec.shape_key,
                target_key=tbl_key,
                edge_kind_type_id=tbl_edge_kind,
                provenance_type_id=ProvenanceType.RUNTIME_OBSERVED,
                line=1,
                confidence=100,
                detail=spec.op_tag,
            )
        )


async def ingest_sql_coverage(
    pool: Pool,
    cov_payload: Mapping[str, object] | Path | str,
    *,
    repo_key: str,
    workspace: str = BASE_WORKSPACE,
) -> TelemetryStats:
    """Ingest `_pgdorm_pytest` SQL branch coverage JSON into `SQL_SHAPE` nodes and edges."""
    payload = load_sql_coverage_payload(cov_payload)
    raw_queries = payload.get("queries")
    if not isinstance(raw_queries, list):
        raise TypeError("SQL coverage payload is missing a 'queries' list.")
    report_root = _str_field(payload, "root")
    async with pool.transaction() as tx:
        resolved = await _resolve_workspace_ids(tx, repo_key=repo_key, workspace=workspace)
        if resolved is None:
            return TelemetryStats()
        ws_id, base_ws_id = resolved
        ws_ids = (ws_id, base_ws_id) if base_ws_id is not None else (ws_id,)
        table_by_sql, callables = await _load_symbol_lookup(tx, ws_ids)
        await tx.execute(
            delete(SymbolEdge).where(
                (SymbolEdge.code_workspace_id == ws_id)
                & (SymbolEdge.file_path == TELEMETRY_SQL_COV_FILE)
            )
        )
        await tx.execute(
            delete(SymbolNode).where(
                (SymbolNode.code_workspace_id == ws_id)
                & (SymbolNode.file_path == TELEMETRY_SQL_COV_FILE)
            )
        )
        nodes, edges = _build_sql_shape_records(
            ws_id, raw_queries, report_root, table_by_sql, callables
        )
        if nodes:
            await tx.execute(
                insert_many(SymbolNode, nodes).on_conflict_do_update(
                    SymbolNode.code_workspace_id,
                    SymbolNode.symbol_key,
                    by_name=True,
                    exclude=(SymbolNode.code_workspace_id, SymbolNode.symbol_key),
                )
            )
        if edges:
            await tx.execute(insert_many(SymbolEdge, edges))
    return TelemetryStats(sql_shapes_upserted=len(nodes), sql_edges_written=len(edges))


async def ingest_churn_hotspots(
    pool: Pool,
    churn_by_file: Mapping[str, int],
    *,
    repo_key: str,
    workspace: str = BASE_WORKSPACE,
) -> int:
    """Update `SymbolNode.hotspot_score = commits * cognitive_complexity` for matching files."""
    norm_churn = {_normalize_path(k): v for k, v in churn_by_file.items() if v > 0}
    if not norm_churn:
        return 0
    async with pool.transaction() as tx:
        resolved = await _resolve_workspace_ids(tx, repo_key=repo_key, workspace=workspace)
        if resolved is None:
            return 0
        ws_id, _ = resolved
        updated = 0
        for file_path, commits in norm_churn.items():
            updated += await tx.execute(
                update(SymbolNode)
                .set(hotspot_score=SymbolNode.cognitive_complexity * commits)
                .where(
                    (SymbolNode.code_workspace_id == ws_id)
                    & (SymbolNode.file_path == file_path)
                    & SymbolNode.cognitive_complexity.is_not_null()
                )
            )
    return updated
