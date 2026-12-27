"""SQL coverage and VCS churn telemetry live PostgreSQL ingestion."""

import json
import re
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from pgdorm.codegraph._schema import (
    BASE_WORKSPACE,
    CodeRepo,
    CodeWorkspace,
    EdgeKindType,
    GraphFile,
    LanguageType,
    NodeKindType,
    ProvenanceType,
    SymbolEdge,
    SymbolMeta,
    SymbolNode,
    symbol_meta_from_raw,
)
from pgdorm.model import coalesce, lit
from pgdorm.query import delete, insert_many, select, update
from pgdorm.runtime import Pool

_JJ_RENAME_RE = re.compile(r"\{[^{}]*=>\s*([^{}]*)\}")


def detect_vcs_churn_command(root: Path, *, days: int = 90) -> list[str]:
    if (Path(root) / ".jj").exists():
        return [
            "jj",
            "--no-pager",
            "log",
            "--no-graph",
            "-T",
            'diff.summary() ++ "\\n"',
            "-n",
            "200",
        ]
    return ["git", "log", f"--since={days}.days", "--name-only", "--pretty=format:"]


def normalize_churn_path(raw: str) -> str:
    cleaned = raw.strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.strip("/")


def parse_churn_output(output: str, *, is_jj: bool) -> dict[str, int]:
    counts: dict[str, int] = {}
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if is_jj:
            parts = line.split(maxsplit=1)
            if len(parts) != 2 or parts[0] not in ("M", "A", "D", "R", "C"):
                continue
            path_part = _JJ_RENAME_RE.sub(lambda m: m.group(1).strip(), parts[1])
            norm = normalize_churn_path(path_part)
        else:
            norm = normalize_churn_path(line)
        if norm:
            counts[norm] = counts.get(norm, 0) + 1
    return counts


def collect_vcs_churn(root: Path, *, days: int = 90) -> dict[str, int]:
    resolved = Path(root).resolve()
    cmd = detect_vcs_churn_command(resolved, days=days)
    is_jj = cmd[0] == "jj"
    exe = shutil.which(cmd[0])
    if exe is None:
        return {}
    try:
        proc = subprocess.run(  # noqa: S603
            [exe, *cmd[1:]],
            cwd=resolved,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return {}
    return parse_churn_output(proc.stdout, is_jj=is_jj) if proc.returncode == 0 else {}


def load_sql_coverage_payload(
    source: Path | str | Mapping[str, object],
) -> Mapping[str, object]:
    if isinstance(source, Mapping):
        return source
    path = Path(source)
    try:
        loaded: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Failed to load SQL coverage JSON from {path}: {exc}") from exc
    if not isinstance(loaded, Mapping):
        raise TypeError(
            f"Expected JSON object in SQL coverage payload, got {type(loaded).__name__}"
        )
    return loaded


def extract_branch_counts(entry: Mapping[str, object]) -> tuple[int, int, int]:
    total_raw = entry.get("total_count")
    cov_raw = entry.get("covered_count")
    if (
        isinstance(total_raw, int)
        and not isinstance(total_raw, bool)
        and isinstance(cov_raw, int)
        and not isinstance(cov_raw, bool)
    ):
        total = max(0, total_raw)
        covered = max(0, min(total, cov_raw))
        return total, covered, total - covered
    branches = entry.get("branches")
    total = len(branches) if isinstance(branches, Sequence) and not isinstance(branches, str) else 0
    mask_hex = entry.get("hit_mask_hex")
    covered = 0
    if isinstance(mask_hex, str) and mask_hex.strip():
        try:
            covered = int(mask_hex.strip(), 16).bit_count()
        except ValueError:
            covered = 0
    covered = min(total, covered)
    return total, covered, total - covered


def _parse_single_callsite(item: object, prefix: str) -> tuple[str, int] | None:
    if not isinstance(item, Mapping):
        return None
    raw_file = item.get("file")
    raw_line = item.get("line")
    if not isinstance(raw_file, str) or not raw_file.strip():
        return None
    if not isinstance(raw_line, int) or isinstance(raw_line, bool):
        return None
    norm = raw_file.replace("\\", "/")
    if prefix and norm.startswith(prefix):
        norm = norm[len(prefix) :]
    norm = normalize_churn_path(norm)
    return (norm, raw_line) if norm else None


def extract_callsites(entry: Mapping[str, object], root_str: str) -> list[tuple[str, int]]:
    raw_sites = entry.get("callsites")
    if not isinstance(raw_sites, Sequence) or isinstance(raw_sites, (str, bytes)):
        return []
    prefix = root_str.rstrip("/") + "/" if root_str else ""
    return [hit for item in raw_sites if (hit := _parse_single_callsite(item, prefix)) is not None]


def find_enclosing_symbol(spans: Sequence[tuple[int, int, str]], line: int) -> str | None:
    best_key: str | None = None
    best_len = 10**9
    for start, end, sym_key in spans:
        if start <= line <= end and (end - start) < best_len:
            best_len = end - start
            best_key = sym_key
    return best_key


def camel_to_snake(name: str) -> str:
    out: list[str] = []
    for idx, ch in enumerate(name):
        if (
            ch.isupper()
            and idx > 0
            and (name[idx - 1].islower() or (idx + 1 < len(name) and name[idx + 1].islower()))
        ):
            out.append("_")
        out.append(ch.lower())
    return "".join(out)


_SQL_TBL_RE = re.compile(
    r'\b(?:FROM|JOIN|INTO|UPDATE)\s+(?:"([A-Za-z_]\w*)"\.)?"([A-Za-z_]\w*)"',
    re.IGNORECASE,
)

_TELEMETRY_FILE = "__telemetry__/sql_cov"

_extract_branch_counts = extract_branch_counts

_extract_callsites = extract_callsites

_find_enclosing_symbol = find_enclosing_symbol


@dataclass(frozen=True, kw_only=True, slots=True)
class TelemetryStats:
    sql_shapes_upserted: int = 0
    sql_edges_written: int = 0
    hotspots_updated: int = 0


async def _resolve_ws_ids(
    pool: Pool, *, repo_key: str, workspace: str
) -> tuple[int, int | None] | None:
    repo_row = await pool.one_or_none(
        select(CodeRepo).columns(CodeRepo.code_repo_id).where(CodeRepo.repo_key == repo_key)
    )
    if repo_row is None:
        return None
    repo_id = int(repo_row[0])
    ws_rows = await pool.all(
        select(CodeWorkspace)
        .columns(CodeWorkspace.code_workspace_id, CodeWorkspace.name, CodeWorkspace.is_base)
        .where(CodeWorkspace.code_repo_id == repo_id)
    )
    ws_id = next((int(r[0]) for r in ws_rows if str(r[1]) == workspace), None)
    if ws_id is None:
        return None
    base_id = next((int(r[0]) for r in ws_rows if r[2]), None)
    return ws_id, base_id


async def _load_effective_spans_and_tables(
    pool: Pool, ws_id: int, base_id: int | None
) -> tuple[dict[str, list[tuple[int, int, str]]], dict[tuple[str, str], str]]:
    ws_ids = (base_id, ws_id) if (base_id is not None and base_id != ws_id) else (ws_id,)
    ov_files: set[str] = set()
    if len(ws_ids) == 2:
        ov_files = {
            str(r[0])
            for r in await pool.all(
                select(GraphFile)
                .columns(GraphFile.file_path)
                .where(GraphFile.code_workspace_id == ws_id)
            )
        }
    spans_by_file: dict[str, list[tuple[int, int, str]]] = {}
    table_map: dict[tuple[str, str], str] = {}
    for wid in ws_ids:
        rows = await pool.all(
            select(SymbolNode)
            .columns(
                SymbolNode.file_path,
                SymbolNode.start_line,
                SymbolNode.end_line,
                SymbolNode.symbol_key,
                SymbolNode.node_kind_type_id,
                SymbolNode.name,
                SymbolNode.metadata_json,
            )
            .where(SymbolNode.code_workspace_id == wid)
        )
        for fp_r, s_ln, e_ln, skey, kind_id, name_r, meta_r in rows:
            fp = str(fp_r)
            if wid != ws_id and fp in ov_files:
                continue
            if int(kind_id) == int(NodeKindType.PG_TABLE):
                meta = symbol_meta_from_raw(meta_r)
                sname = (meta.schema_name or "public").lower()
                tname = camel_to_snake(str(name_r))
                table_map[(sname, tname)] = str(skey)
                table_map[("", tname)] = str(skey)
            elif int(kind_id) != int(NodeKindType.FILE):
                spans_by_file.setdefault(fp, []).append((int(s_ln), int(e_ln), str(skey)))
    return spans_by_file, table_map


def _append_callsite_edges(
    entry: Mapping[str, object],
    *,
    ws_id: int,
    shape_key: str,
    root_str: str,
    spans_by_file: Mapping[str, list[tuple[int, int, str]]],
    edges: list[SymbolEdge],
) -> None:
    seen_cs: set[tuple[str, int]] = set()
    for fp, ln in extract_callsites(entry, root_str):
        if (fp, ln) in seen_cs:
            continue
        seen_cs.add((fp, ln))
        enc = find_enclosing_symbol(spans_by_file.get(fp, ()), ln)
        if enc is not None:
            edges.append(
                SymbolEdge(
                    code_workspace_id=ws_id,
                    file_path=_TELEMETRY_FILE,
                    source_key=enc,
                    target_key=shape_key,
                    edge_kind_type_id=EdgeKindType.EXECUTES_SQL_SHAPE,
                    provenance_type_id=ProvenanceType.SQL_TELEMETRY,
                    line=ln,
                    confidence=100,
                )
            )


def _append_table_edges(
    sql_txt: str,
    *,
    ws_id: int,
    shape_key: str,
    op_tag: str,
    table_map: Mapping[tuple[str, str], str],
    edges: list[SymbolEdge],
) -> None:
    ek = (
        EdgeKindType.WRITES_TABLE
        if op_tag.lower() in ("insert", "update", "delete", "merge")
        else EdgeKindType.READS_TABLE
    )
    seen_tbl: set[str] = set()
    for m in _SQL_TBL_RE.finditer(sql_txt):
        sch = (m.group(1) or "").lower()
        tbl = m.group(2).lower()
        tkey = table_map.get((sch, tbl)) or table_map.get(("", tbl))
        if tkey is not None and tkey not in seen_tbl:
            seen_tbl.add(tkey)
            edges.append(
                SymbolEdge(
                    code_workspace_id=ws_id,
                    file_path=_TELEMETRY_FILE,
                    source_key=shape_key,
                    target_key=tkey,
                    edge_kind_type_id=ek,
                    provenance_type_id=ProvenanceType.SQL_TELEMETRY,
                    line=1,
                    confidence=100,
                )
            )


def _build_shape_nodes_and_edges(
    queries: Sequence[object],
    *,
    ws_id: int,
    root_str: str,
    spans_by_file: Mapping[str, list[tuple[int, int, str]]],
    table_map: Mapping[tuple[str, str], str],
) -> tuple[list[SymbolNode], list[SymbolEdge]]:
    nodes: list[SymbolNode] = []
    edges: list[SymbolEdge] = []
    for entry in queries:
        if not isinstance(entry, Mapping):
            continue
        sh = entry.get("shape_hash")
        if not isinstance(sh, str) or not sh.strip():
            continue
        op_tag = str(entry.get("op_tag") or "sql")
        total, cov, missed = extract_branch_counts(entry)
        raw_exec = entry.get("executions")
        execs = raw_exec if (isinstance(raw_exec, int) and not isinstance(raw_exec, bool)) else 0
        shape_key = f"sql:{sh}"
        meta_obj = SymbolMeta(
            total_branches=total,
            covered_branches=cov,
            missed_branches=missed,
            executions=execs,
        )
        nodes.append(
            SymbolNode(
                code_workspace_id=ws_id,
                file_path=_TELEMETRY_FILE,
                symbol_key=shape_key,
                node_kind_type_id=NodeKindType.SQL_SHAPE,
                language_type_id=LanguageType.PYTHON,
                name=f"{op_tag}:{sh[:8]}",
                qualified_name=f"sql.{op_tag}.{sh}",
                signature=f"{cov}/{total} branches",
                start_line=1,
                end_line=1,
                is_exported=True,
                metadata_json=meta_obj,
            )
        )
        _append_callsite_edges(
            entry,
            ws_id=ws_id,
            shape_key=shape_key,
            root_str=root_str,
            spans_by_file=spans_by_file,
            edges=edges,
        )
        _append_table_edges(
            str(entry.get("sql") or ""),
            ws_id=ws_id,
            shape_key=shape_key,
            op_tag=op_tag,
            table_map=table_map,
            edges=edges,
        )
    return nodes, edges


async def ingest_sql_coverage(
    pool: Pool,
    payload: Path | str | Mapping[str, object],
    *,
    repo_key: str,
    workspace: str = BASE_WORKSPACE,
) -> TelemetryStats:
    data = load_sql_coverage_payload(payload)
    queries = data.get("queries")
    if not isinstance(queries, list):
        raise TypeError("SQL coverage payload is missing a 'queries' list")
    resolved = await _resolve_ws_ids(pool, repo_key=repo_key, workspace=workspace)
    if resolved is None:
        return TelemetryStats()
    ws_id, base_id = resolved
    spans_by_file, table_map = await _load_effective_spans_and_tables(pool, ws_id, base_id)
    root_str = str(data.get("root") or "")
    nodes, edges = _build_shape_nodes_and_edges(
        queries, ws_id=ws_id, root_str=root_str, spans_by_file=spans_by_file, table_map=table_map
    )
    async with pool.transaction() as tx:
        await tx.execute(
            delete(SymbolEdge).where(
                (SymbolEdge.code_workspace_id == ws_id) & (SymbolEdge.file_path == _TELEMETRY_FILE)
            )
        )
        await tx.execute(
            delete(SymbolNode).where(
                (SymbolNode.code_workspace_id == ws_id) & (SymbolNode.file_path == _TELEMETRY_FILE)
            )
        )
        if nodes:
            await tx.execute(insert_many(SymbolNode, nodes))
        if edges:
            await tx.execute(insert_many(SymbolEdge, edges))
    return TelemetryStats(sql_shapes_upserted=len(nodes), sql_edges_written=len(edges))


async def ingest_churn_hotspots(
    pool: Pool,
    churn: Mapping[str, int],
    *,
    repo_key: str,
    workspace: str = BASE_WORKSPACE,
) -> int:
    positive = {k: v for k, v in churn.items() if v > 0}
    if not positive:
        return 0
    resolved = await _resolve_ws_ids(pool, repo_key=repo_key, workspace=workspace)
    if resolved is None:
        return 0
    ws_id, _ = resolved
    kinds = (NodeKindType.FUNCTION, NodeKindType.METHOD, NodeKindType.ENTRYPOINT)
    async with pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        handles = [
            pipe.add(
                update(SymbolNode)
                .set(
                    hotspot_score=(coalesce(SymbolNode.cognitive_complexity, lit(0)) + lit(1))
                    * lit(c_val)
                )
                .where(
                    (SymbolNode.code_workspace_id == ws_id)
                    & (SymbolNode.file_path == fp)
                    & SymbolNode.node_kind_type_id.in_any(kinds)
                )
            )
            for fp, c_val in positive.items()
        ]
    return sum(int(h.rows_affected) for h in handles)


__all__ = [
    "TelemetryStats",
    "collect_vcs_churn",
    "detect_vcs_churn_command",
    "ingest_churn_hotspots",
    "ingest_sql_coverage",
    "load_sql_coverage_payload",
    "parse_churn_output",
]
