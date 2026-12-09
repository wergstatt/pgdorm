"""Capture, parse, and render live `examples/__probes__/<slug>.sql` SQL coverage transcripts."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from docsgen.paths import EXAMPLES_DIR

PROBES_DIR = EXAMPLES_DIR / "__probes__"

_SUMMARY_RE = re.compile(
    r"^-- summary: (\d+)/(\d+) branches \(([\d.]+)%\) · (\d+) queries",
    re.MULTILINE,
)
_BLOCK_RE = re.compile(r"^-- ══ query (\d+) · (.+) ══$")
_FILTER_LINE_MARKER = "count(*) FILTER (WHERE "


@dataclass(frozen=True, kw_only=True, slots=True)
class ProbeBranch:
    index: int
    hit: bool
    hit_count: int
    kind: str
    outcome: str
    sql_fragment: str
    diagnosis: str = ""


@dataclass(frozen=True, kw_only=True, slots=True)
class ProbeQuery:
    label: str
    op_tag: str | None
    covered: int
    total: int
    executions: int
    timing: str | None
    app_sql: str
    branches: tuple[ProbeBranch, ...]
    probe_sql: str | None
    unprobeable_reason: str | None = None
    unprobeable_ack_reason: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class ProbeBlock:
    index: int
    label: str
    text: str


@dataclass(frozen=True, kw_only=True, slots=True)
class ParsedProbes:
    slug: str
    covered: int
    total: int
    pct: str
    n_queries: int
    blocks: tuple[ProbeBlock, ...]


def probes_path(slug: str) -> Path:
    return PROBES_DIR / f"{slug}.sql"


def _annotate_probe_sql(probe_sql: str, branches: Sequence[ProbeBranch]) -> str:
    cleaned = probe_sql.strip().rstrip(";")
    raw_lines = cleaned.splitlines()
    filter_indices = [i for i, ln in enumerate(raw_lines) if _FILTER_LINE_MARKER in ln]
    if len(filter_indices) < len(branches):
        targets = [b for b in branches if b.kind != "dml_match"]
    else:
        targets = list(branches)
    width = max(2, len(str(len(branches))))
    for line_idx, branch in zip(filter_indices, targets, strict=False):
        status = "HIT" if branch.hit else "MISS"
        raw_lines[line_idx] = f"{raw_lines[line_idx]} -- [{branch.index:>{width}}] {status}"
    if raw_lines:
        raw_lines[-1] = f"{raw_lines[-1]};"
    return "\n".join(raw_lines)


def _format_branch_lines(branches: Sequence[ProbeBranch]) -> list[str]:
    if not branches:
        return ["-- branches: none (branchless query)"]
    width = max(2, len(str(len(branches))))
    kind_width = max(len(f"{b.kind}:{b.outcome}") for b in branches)
    frag_width = max(len(b.sql_fragment) for b in branches)
    lines = [f"-- branches ({len(branches)} total):"]
    for b in branches:
        tag = f"[HIT  {b.hit_count}x]" if b.hit else f"[MISS {b.hit_count}x]"
        ko = f"{b.kind}:{b.outcome}"
        if b.diagnosis:
            lines.append(
                f"--   [{b.index:>{width}}] {tag} {ko:<{kind_width}} — "
                f"{b.sql_fragment:<{frag_width}}  ({b.diagnosis})"
            )
        else:
            lines.append(f"--   [{b.index:>{width}}] {tag} {ko:<{kind_width}} — {b.sql_fragment}")
    return lines


def _format_query_block(idx: int, q: ProbeQuery) -> list[str]:
    pct = 100.0 if q.total == 0 else (q.covered / q.total) * 100.0
    exec_word = "exec" if q.executions == 1 else "execs"
    timing_part = f" · timing: {q.timing}" if q.timing else ""
    lines = [
        f"-- ══ query {idx} · {q.label} ══",
        f"-- coverage: {q.covered}/{q.total} branches ({pct:.1f}%) · "
        f"{q.executions} {exec_word}{timing_part}",
        "--",
        "-- application SQL:",
        *(f"--   {ln}" if ln else "--" for ln in q.app_sql.strip().splitlines()),
        "--",
    ]
    if q.unprobeable_reason is not None:
        ack_part = (
            f", ack: {q.unprobeable_ack_reason}" if q.unprobeable_ack_reason is not None else ""
        )
        lines.append(
            f"-- SKIP: unprobeable ({q.unprobeable_reason}{ack_part}) "
            "— excluded from coverable denominator"
        )
        return lines
    lines.extend(_format_branch_lines(q.branches))
    lines.append("--")
    if q.probe_sql:
        lines.append("-- shadow probe SQL (unnamed, inside SAVEPOINT _pgdorm_cov):")
        lines.append(_annotate_probe_sql(q.probe_sql, q.branches))
    else:
        lines.append("-- shadow probe SQL: none (branches derived from PostgreSQL command result)")
    return lines


def format_probes(
    slug: str,
    queries: Sequence[ProbeQuery],
    *,
    branchless: int = 0,
    unprobeable: int = 0,
    probe_errors: int = 0,
) -> str:
    covered = sum(q.covered for q in queries if q.unprobeable_reason is None)
    total = sum(q.total for q in queries if q.unprobeable_reason is None)
    pct = 100.0 if total == 0 else (covered / total) * 100.0
    lines = [
        f"-- pgdorm coverage probes · example `{slug}`",
        "-- Captured live from PostgreSQL by tests/docs/test_examples.py.",
        "-- Regenerate: uv run --no-sync pytest tests/docs/test_examples.py --update-examples",
        f"-- summary: {covered}/{total} branches ({pct:.1f}%) · {len(queries)} queries · "
        f"{branchless} branchless · {unprobeable} unprobeable · {probe_errors} probe errors",
    ]
    for idx, q in enumerate(queries, start=1):
        lines.append("")
        lines.extend(_format_query_block(idx, q))
    return "\n".join(lines) + "\n"


def parse_probes(slug: str, text: str) -> ParsedProbes:
    m_sum = _SUMMARY_RE.search(text)
    if m_sum is None:
        raise ValueError(f"Malformed probe transcript for {slug!r}: missing `-- summary:` header")
    covered = int(m_sum.group(1))
    total = int(m_sum.group(2))
    pct = m_sum.group(3)
    n_queries = int(m_sum.group(4))

    blocks: list[ProbeBlock] = []
    cur_idx: int | None = None
    cur_label = ""
    cur_lines: list[str] = []

    def _flush() -> None:
        nonlocal cur_idx, cur_label, cur_lines
        if cur_idx is not None:
            blocks.append(
                ProbeBlock(
                    index=cur_idx,
                    label=cur_label,
                    text="\n".join(cur_lines).strip(),
                )
            )
        cur_idx = None
        cur_label = ""
        cur_lines = []

    for line in text.splitlines():
        if m_blk := _BLOCK_RE.match(line):
            _flush()
            cur_idx = int(m_blk.group(1))
            cur_label = m_blk.group(2)
            cur_lines = [line]
        elif cur_idx is not None:
            cur_lines.append(line)
    _flush()

    return ParsedProbes(
        slug=slug,
        covered=covered,
        total=total,
        pct=pct,
        n_queries=n_queries,
        blocks=tuple(blocks),
    )


def load(slug: str) -> ParsedProbes | None:
    path = probes_path(slug)
    if not path.is_file():
        return None
    return parse_probes(slug, path.read_text(encoding="utf-8"))


def find_query(parsed: ParsedProbes, needle: str) -> ProbeBlock | None:
    for block in parsed.blocks:
        if needle in block.label or needle in block.text:
            return block
    return None


def render_book_probes(parsed: ParsedProbes) -> tuple[str, str]:
    """Return `(sql_body, summary_text)` for `<!-- dorm:probes <slug> -->`."""
    q_word = "query" if parsed.n_queries == 1 else "queries"
    summary = (
        f"🔬 Compiled SQL coverage probes: {parsed.covered}/{parsed.total} branches "
        f"({parsed.pct}%) across {parsed.n_queries} {q_word} (captured live on PostgreSQL)"
    )
    body = "\n\n".join(block.text for block in parsed.blocks)
    return body, summary
