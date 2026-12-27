"""Source snippet formatting, callsite excerpts, and live file-source fetching."""

from collections.abc import Sequence

from pgdorm.codegraph._query._models import SymbolMatch
from pgdorm.codegraph._query._overlay import ResolvedWorkspace, effective_ws_ids, is_masked_base_row
from pgdorm.codegraph._schema import GraphFile
from pgdorm.query import select
from pgdorm.runtime import Pool

_SHORT_CONTAINER_MAX_LINES = 40
_SHORT_PAD_THRESHOLD = 4
_SHORT_PAD_CONTEXT = 2


def format_snippet(
    source: str,
    start_line: int,
    end_line: int,
    *,
    max_lines: int = 120,
    pad_short: bool = False,
) -> str:
    if not source:
        return ""
    lines = source.splitlines()
    total = len(lines)
    if start_line < 1 or start_line > total:
        return ""
    s_line = start_line
    e_line = min(max(start_line, end_line), total)
    if pad_short and (e_line - s_line + 1) <= _SHORT_PAD_THRESHOLD:
        s_line = max(1, s_line - _SHORT_PAD_CONTEXT)
        e_line = min(total, e_line + _SHORT_PAD_CONTEXT)
    span = e_line - s_line + 1
    truncated = 0
    if span > max_lines:
        truncated = span - max_lines
        e_line = s_line + max_lines - 1
    rendered = [f"{ln:4d}| {lines[ln - 1]}" for ln in range(s_line, e_line + 1)]
    if truncated > 0:
        rendered.append(f"... ({truncated} more lines)")
    return "\n".join(rendered)


def extract_callsite_snippet(source: str, line: int, *, context: int = 1) -> str:
    if not source or line < 1:
        return ""
    lines = source.splitlines()
    if line > len(lines):
        return ""
    start = max(1, line - context)
    end = min(len(lines), line + context)
    return "\n".join(f"{ln:8d}| {lines[ln - 1]}" for ln in range(start, end + 1))


def should_include_container_snippet(sym: SymbolMatch) -> bool:
    if sym.kind == "FILE":
        return False
    return (sym.end_line - sym.start_line + 1) <= _SHORT_CONTAINER_MAX_LINES


async def fetch_file_sources(
    pool: Pool | None,
    ws: ResolvedWorkspace | None,
    file_paths: Sequence[str],
) -> dict[str, str]:
    if not file_paths or pool is None or ws is None:
        return {}
    path_tuple = tuple(dict.fromkeys(file_paths))
    sources: dict[str, str] = {}
    for wid in effective_ws_ids(ws):
        rows = await pool.all(
            select(GraphFile)
            .columns(GraphFile.file_path, GraphFile.source_text, GraphFile.is_tombstone)
            .where((GraphFile.code_workspace_id == wid) & GraphFile.file_path.in_any(path_tuple))
        )
        for fp, text, is_tomb in rows:
            fp_s = str(fp)
            if is_masked_base_row(ws, wid, fp_s):
                continue
            if not is_tomb:
                sources[fp_s] = str(text)
    return sources
