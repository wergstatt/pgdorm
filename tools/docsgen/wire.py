import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from docsgen.paths import WIRE_DIR

_FLUSH_RE = re.compile(r"^-- flush(?: \d+)? · (\d+) RTT(?: · error (\w+))?$")
_STMT_RE = re.compile(r"^-- \[(\d+)\](?: → (\d+) (rows?|affected))?(?: · ref:([0-9a-f]{8}))?$")
_SETUP_RE = re.compile(r"^(BEGIN|COMMIT|CREATE |ALTER |COMMENT )")
_TYPE_SEED_RE = re.compile(
    r'^INSERT INTO (?:"?[a-z_][a-z0-9_]*"?\.)?"?[a-z_]+_type"? .*ON CONFLICT', re.DOTALL
)
_TOTAL_RE = re.compile(r"^-- round trips: (\d+)$", re.MULTILINE)

BOOK_STATEMENT_LIMIT = 40


@dataclass(frozen=True, kw_only=True, slots=True)
class Stmt:
    sql: str
    rows: int = 0
    affected: int = 0


@dataclass(frozen=True, kw_only=True, slots=True)
class Flush:
    rtts: int
    statements: tuple[Stmt, ...]
    error: str | None = None


def wire_path(slug: str) -> Path:
    return WIRE_DIR / f"{slug}.sql"


def _is_dedupable_meta_sql(sql: str) -> bool:
    return ("pg_catalog." in sql or "_pgdm." in sql) and "CREATE " not in sql


def _stmt_digest(sql: str) -> str:
    return hashlib.sha256(sql.rstrip().encode("utf-8")).hexdigest()[:8]


def _stmt_meta(idx: int, st: Stmt) -> str:
    if st.rows:
        return f"-- [{idx}] → {st.rows} {'row' if st.rows == 1 else 'rows'}"
    if st.affected:
        return f"-- [{idx}] → {st.affected} affected"
    return f"-- [{idx}]"


def _format_stmt_lines(idx: int, st: Stmt, seen: dict[str, str]) -> tuple[str, ...]:
    body = st.sql.rstrip()
    meta = _stmt_meta(idx, st)
    if _is_dedupable_meta_sql(body):
        digest = _stmt_digest(body)
        if digest in seen:
            if seen[digest] == body:
                return (f"{meta} · ref:{digest}",)
        else:
            seen[digest] = body
    return (meta, body)


def format_transcript(slug: str, flushes: list[Flush]) -> str:
    lines = [
        f"-- pgdorm wire transcript · example `{slug}`",
        "-- Captured live from PostgreSQL by tests/test_examples.py.",
        "-- Regenerate: uv run --no-sync pytest tests/test_examples.py --update-examples",
        f"-- round trips: {sum(fl.rtts for fl in flushes)}",
    ]
    seen: dict[str, str] = {}
    for fl in flushes:
        err = f" · error {fl.error}" if fl.error else ""
        lines.extend(("", f"-- flush · {fl.rtts} RTT{err}"))
        for j, st in enumerate(fl.statements, start=1):
            lines.extend(_format_stmt_lines(j, st, seen))
    return "\n".join(lines) + "\n"


def recorded_round_trips(text: str) -> int | None:
    """The `-- round trips: N` budget line of a pinned transcript (None for legacy files)."""
    m = _TOTAL_RE.search(text)
    return int(m.group(1)) if m else None


def check_wire_budget(
    example_name: str,
    pinned_text: str,
    flushes: Sequence[Flush],
    *,
    accept_growth: bool = False,
) -> None:
    """Ratchet: regenerating a transcript may lower RTTs/statements, never silently raise them."""
    if accept_growth or not pinned_text.strip():
        return
    budget_rtts = recorded_round_trips(pinned_text)
    pinned_flushes = parse_transcript(pinned_text)
    budget_stmts = (
        sum(len(fl.statements) for fl in pinned_flushes)
        if pinned_flushes or budget_rtts is not None
        else None
    )
    live_rtts = sum(fl.rtts for fl in flushes)
    live_stmts = sum(len(fl.statements) for fl in flushes)
    rtts_grew = budget_rtts is not None and live_rtts > budget_rtts
    stmts_grew = budget_stmts is not None and live_stmts > budget_stmts
    if not (rtts_grew or stmts_grew):
        return
    details = [
        f"{label} {budget} -> {live}"
        for label, budget, live in (
            ("round trips", budget_rtts, live_rtts),
            ("statements", budget_stmts, live_stmts),
        )
        if budget is not None
    ]
    raise AssertionError(
        f"{example_name}: wire budget grew ({', '.join(details)}). "
        "Inspect `jj diff -- examples/__wire__/` and try pipelining (`pool.pipeline()`), "
        "reusing fetched snapshots/rows, coalescing into constant-shape `UNNEST`/`LEFT JOIN`, "
        "or fusing `BEGIN`/`set_config`/`COMMIT` before re-running with "
        "PGDORM_ACCEPT_RTT_GROWTH=1 and justifying the growth in review."
    )


def _resolve_stmt_ref(ref: str, seen: dict[str, str]) -> str:
    resolved = seen.get(ref)
    if resolved is None:
        raise ValueError(f"Unknown wire transcript statement ref: {ref}")
    return resolved


def _handle_stmt_line(
    match: re.Match[str], seen: dict[str, str]
) -> tuple[tuple[int, int] | None, Stmt | None]:
    count = int(match.group(2) or 0)
    parsed_meta = (0, count) if match.group(3) == "affected" else (count, 0)
    if (ref := match.group(4)) is not None:
        return None, Stmt(
            sql=_resolve_stmt_ref(ref, seen), rows=parsed_meta[0], affected=parsed_meta[1]
        )
    return parsed_meta, None


def parse_transcript(text: str) -> list[Flush]:
    flushes: list[Flush] = []
    header: tuple[int, str | None] | None = None
    stmts: list[Stmt] = []
    meta: tuple[int, int] | None = None
    sql: list[str] = []
    seen: dict[str, str] = {}

    def close_stmt() -> None:
        nonlocal meta, sql
        if meta is not None:
            body = "\n".join(sql).strip()
            stmts.append(Stmt(sql=body, rows=meta[0], affected=meta[1]))
            if _is_dedupable_meta_sql(body):
                seen.setdefault(_stmt_digest(body), body)
        meta, sql = None, []

    def close_flush() -> None:
        nonlocal header, stmts
        close_stmt()
        if header is not None:
            flushes.append(Flush(rtts=header[0], error=header[1], statements=tuple(stmts)))
        header, stmts = None, []

    for line in text.splitlines():
        if m := _FLUSH_RE.match(line):
            close_flush()
            header = (int(m.group(1)), m.group(2))
        elif m := _STMT_RE.match(line):
            close_stmt()
            meta, ref_stmt = _handle_stmt_line(m, seen)
            if ref_stmt is not None:
                stmts.append(ref_stmt)
        elif meta is not None:
            sql.append(line)
    close_flush()
    return flushes


def load(slug: str) -> list[Flush] | None:
    path = wire_path(slug)
    if not path.is_file():
        return None
    return parse_transcript(path.read_text(encoding="utf-8"))


def _is_setup(fl: Flush) -> bool:
    return all(_SETUP_RE.match(s.sql) or _TYPE_SEED_RE.match(s.sql) for s in fl.statements)


def split_setup(flushes: list[Flush]) -> tuple[list[Flush], list[Flush]]:
    n = 0
    while n < len(flushes) and _is_setup(flushes[n]):
        n += 1
    return flushes[:n], flushes[n:]


def find_statement(flushes: list[Flush], needle: str) -> str | None:
    for fl in flushes:
        for st in fl.statements:
            if needle in st.sql:
                return st.sql
    return None


def summarize(slug: str) -> tuple[int, int] | None:
    flushes = load(slug)
    if flushes is None:
        return None
    _, rest = split_setup(flushes)
    return sum(len(f.statements) for f in rest), sum(f.rtts for f in rest)


def _stmt_result_comment(st: Stmt) -> str | None:
    if st.rows:
        return f"-- → {st.rows} {'row' if st.rows == 1 else 'rows'}"
    if st.affected:
        return f"-- → {st.affected} affected"
    return None


def _render_flush_block(idx: int, fl: Flush) -> list[str]:
    pipelined = f" · {len(fl.statements)} statements pipelined" if len(fl.statements) > 1 else ""
    lines = ["", f"-- ── round trip {idx}{pipelined} ──"]
    for st in fl.statements:
        lines.append(st.sql.rstrip() + ";")
        comment = _stmt_result_comment(st)
        if comment is not None:
            lines.append(comment)
    if fl.error:
        lines.append(f"-- ✗ PostgreSQL rejected this round trip: SQLSTATE {fl.error}")
    return lines


def render_book_sql(slug: str, flushes: list[Flush]) -> tuple[str, int, int]:
    """SQL block body for the book plus (statements, round trips) after schema setup."""
    setup, rest = split_setup(flushes)
    n_setup = sum(len(f.statements) for f in setup)
    n_stmts = sum(len(f.statements) for f in rest)
    n_rtts = sum(f.rtts for f in rest)
    out: list[str] = []
    if n_setup:
        out.append(
            f"-- ⚙ schema setup (create_all): {n_setup} statements omitted · "
            f"full transcript in examples/__wire__/{slug}.sql"
        )
    shown = 0
    for i, fl in enumerate(rest, start=1):
        if shown >= BOOK_STATEMENT_LIMIT:
            remaining = sum(len(f.statements) for f in rest[i - 1 :])
            out.extend(("", f"-- … {remaining} more statements in examples/__wire__/{slug}.sql"))
            break
        out.extend(_render_flush_block(i, fl))
        shown += len(fl.statements)
    return "\n".join(out).strip("\n"), n_stmts, n_rtts
