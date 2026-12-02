"""Render benchmark Markdown tables and theme-aware SVG bar charts from `bench/results.json`."""

import json
from dataclasses import dataclass
from html import escape
from pathlib import Path
from typing import Any

from docsgen.paths import BENCH_RESULTS, DIAGRAMS_DIR, DOCS_DIR, rel_link

_MULT = "\u00d7"
_SANS = 'Geist,system-ui,-apple-system,"Segoe UI",sans-serif'
_MONO = '"JetBrains Mono",ui-monospace,Menlo,monospace'
_SVG_STYLE = (
    ".b-bg{fill:var(--dorm-d-bg,#ffffff)}.b-track{fill:var(--dorm-d-panel,#f4f2ec)}\n"
    ".b-line{stroke:var(--dorm-d-line,#e7e3da);stroke-width:1}\n"
    ".b-pgdorm{fill:var(--dorm-d-primary,#3b4bdb)}.b-fast{fill:var(--dorm-d-ok,#0c8f78)}\n"
    ".b-peer{fill:var(--dorm-d-muted,#5d6579);fill-opacity:0.55}\n"
    f".b-h{{font:750 15px {_SANS};fill:var(--dorm-d-ink,#10131f)}}\n"
    f".b-s{{font:500 11.5px {_SANS};fill:var(--dorm-d-muted,#5d6579)}}\n"
    f".b-sh{{font:700 12px {_SANS};fill:var(--dorm-d-ink,#10131f)}}\n"
    f".b-lbl{{font:500 12px {_SANS};fill:var(--dorm-d-ink,#10131f)}}\n"
    f".b-lbl-b{{font:700 12px {_SANS};fill:var(--dorm-d-primary,#3b4bdb)}}\n"
    f".b-lbl-ok{{font:700 12px {_SANS};fill:var(--dorm-d-ok,#0c8f78)}}\n"
    f".b-val{{font:600 11.5px {_MONO};fill:var(--dorm-d-ink,#10131f)}}\n"
    f".b-sub{{font:500 10.5px {_MONO};fill:var(--dorm-d-muted,#5d6579)}}"
)


@dataclass(frozen=True, kw_only=True, slots=True)
class BarRow:
    label: str
    value: float
    value_text: str
    note: str = ""
    tone: str = "peer"


@dataclass(frozen=True, kw_only=True, slots=True)
class DualBarRow:
    label: str
    left_value: float
    left_text: str
    right_value: float
    right_text: str
    tone: str = "peer"


def load_results(path: Path = BENCH_RESULTS) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    data: Any = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return None
    return data


def fmt_instr(n: int | None) -> str:
    if n is None:
        return "n/a"
    if n >= 1_000_000_000:
        return f"{n / 1_000_000_000:.2f}B"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.0f}k"
    return str(n)


def fmt_bytes(n: int | float | None) -> str:
    if n is None:
        return "n/a"
    val = float(n)
    if val >= 1024 * 1024:
        return f"{val / (1024 * 1024):.2f} MiB"
    if val >= 1024:
        return f"{val / 1024:.1f} KiB"
    return f"{val:.0f} B"


def fmt_ms(ms: float) -> str:
    return f"{ms:.2f} ms" if ms < 100 else f"{ms:.1f} ms"


def _fmt_server_ms(work: dict[str, Any]) -> str:
    val = work.get("server_ms_median")
    if not isinstance(val, (int, float)):
        return "n/a"
    return fmt_ms(float(val))


def peer_range(values: list[int]) -> str:
    lo, hi = min(values), max(values)
    return str(lo) if lo == hi else f"{lo}\u2013{hi}"


def ratio(peer: float, base: float) -> str:
    if base <= 0:
        return "—"
    r = peer / base
    if abs(r - 1.0) < 0.05:
        return f"1.0{_MULT}"
    return f"{r:.1f}{_MULT}"


def ordered_adapters(data: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    order: list[str] = data.get("adapter_order", list(data.get("adapters", {})))
    raw: dict[str, dict[str, Any]] = data["adapters"]
    return [(k, raw[k]) for k in order if k in raw]


def _bar_class(tone: str) -> str:
    if tone == "fast":
        return "b-fast"
    if tone == "pgdorm":
        return "b-pgdorm"
    return "b-peer"


def _label_class(tone: str) -> str:
    if tone == "fast":
        return "b-lbl-ok"
    if tone == "pgdorm":
        return "b-lbl-b"
    return "b-lbl"


def render_single_chart(
    *,
    aria_label: str,
    title: str,
    subtitle: str,
    rows: list[BarRow],
    footer: str,
) -> str:
    w, top, row_h, bar_h = 760, 72, 30, 18
    bar_x, bar_w = 178, 340
    h = top + len(rows) * row_h + 34
    max_v = max((r.value for r in rows), default=1.0) or 1.0

    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" role="img" '
        f'aria-label="{escape(aria_label)}">',
        "<style>",
        _SVG_STYLE,
        "</style>",
        f'<rect width="{w}" height="{h}" class="b-bg"/>',
        f'<text x="20" y="28" class="b-h">{escape(title)}</text>',
        f'<text x="20" y="48" class="b-s">{escape(subtitle)}</text>',
        f'<line x1="20" y1="60" x2="{w - 20}" y2="60" class="b-line"/>',
    ]

    for idx, row in enumerate(rows):
        y = top + idx * row_h
        fill_w = max(6.0, (row.value / max_v) * bar_w)
        mid_y = y + bar_h / 2 + 4
        lines.append(
            f'<text x="{bar_x - 10}" y="{mid_y:.1f}" text-anchor="end" '
            f'class="{_label_class(row.tone)}">{escape(row.label)}</text>'
        )
        lines.append(
            f'<rect x="{bar_x}" y="{y}" width="{bar_w}" height="{bar_h}" rx="4" class="b-track"/>'
        )
        lines.append(
            f'<rect x="{bar_x}" y="{y}" width="{fill_w:.1f}" height="{bar_h}" rx="4" '
            f'class="{_bar_class(row.tone)}"/>'
        )
        val_x = bar_x + bar_w + 12
        note_part = f"  ({row.note})" if row.note else ""
        lines.append(
            f'<text x="{val_x}" y="{mid_y:.1f}" class="b-val">{escape(row.value_text)}'
            f'<tspan class="b-sub">{escape(note_part)}</tspan></text>'
        )

    lines.append(f'<text x="20" y="{h - 10}" class="b-s">{escape(footer)}</text>')
    lines.append("</svg>\n")
    return "\n".join(lines)


def render_dual_chart(
    *,
    aria_label: str,
    title: str,
    subtitle: str,
    left_heading: str,
    right_heading: str,
    rows: list[DualBarRow],
    footer: str,
) -> str:
    w, top, row_h, bar_h = 760, 92, 30, 18
    lx, lw = 152, 200
    rx, rw = 468, 200
    h = top + len(rows) * row_h + 34
    max_l = max((r.left_value for r in rows), default=1.0) or 1.0
    max_r = max((r.right_value for r in rows), default=1.0) or 1.0

    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" role="img" '
        f'aria-label="{escape(aria_label)}">',
        "<style>",
        _SVG_STYLE,
        "</style>",
        f'<rect width="{w}" height="{h}" class="b-bg"/>',
        f'<text x="20" y="28" class="b-h">{escape(title)}</text>',
        f'<text x="20" y="48" class="b-s">{escape(subtitle)}</text>',
        f'<line x1="20" y1="60" x2="{w - 20}" y2="60" class="b-line"/>',
        f'<text x="{lx}" y="79" class="b-sh">{escape(left_heading)}</text>',
        f'<text x="{rx}" y="79" class="b-sh">{escape(right_heading)}</text>',
    ]

    for idx, row in enumerate(rows):
        y = top + idx * row_h
        mid_y = y + bar_h / 2 + 4
        fl = max(6.0, (row.left_value / max_l) * lw)
        fr = max(6.0, (row.right_value / max_r) * rw)
        lines.append(
            f'<text x="{lx - 10}" y="{mid_y:.1f}" text-anchor="end" '
            f'class="{_label_class(row.tone)}">{escape(row.label)}</text>'
        )
        lines.append(
            f'<rect x="{lx}" y="{y}" width="{lw}" height="{bar_h}" rx="4" class="b-track"/>'
        )
        lines.append(
            f'<rect x="{lx}" y="{y}" width="{fl:.1f}" height="{bar_h}" rx="4" '
            f'class="{_bar_class(row.tone)}"/>'
        )
        lines.append(
            f'<text x="{lx + lw + 8}" y="{mid_y:.1f}" class="b-val">{escape(row.left_text)}</text>'
        )
        lines.append(
            f'<rect x="{rx}" y="{y}" width="{rw}" height="{bar_h}" rx="4" class="b-track"/>'
        )
        lines.append(
            f'<rect x="{rx}" y="{y}" width="{fr:.1f}" height="{bar_h}" rx="4" '
            f'class="{_bar_class(row.tone)}"/>'
        )
        lines.append(
            f'<text x="{rx + rw + 8}" y="{mid_y:.1f}" class="b-val">{escape(row.right_text)}</text>'
        )

    lines.append(f'<text x="20" y="{h - 10}" class="b-s">{escape(footer)}</text>')
    lines.append("</svg>\n")
    return "\n".join(lines)


def _metric_value(work: dict[str, Any]) -> tuple[float, str]:
    instr = work.get("instructions_median")
    if isinstance(instr, int) and instr > 0:
        return float(instr), f"{fmt_instr(instr)} instr"
    cpu_ms = float(work.get("cpu_ms_median", 0.0))
    return cpu_ms, f"{fmt_ms(cpu_ms)} CPU"


def instr_key(sc: dict[str, Any]) -> float:
    w = sc["work"]
    return float(w.get("instructions_median") or w.get("cpu_ms_median") or 0.0)


def chart_files(data: dict[str, Any] | None = None) -> dict[Path, str]:
    """Build all 10 tailored benchmark SVG charts keyed by destination path."""
    loaded = load_results() if data is None else data
    if loaded is None:
        return {}
    adapters = ordered_adapters(loaded)
    scale = loaded["scale"]
    out: dict[Path, str] = {}

    rows_tx: list[BarRow] = []
    for name, info in adapters:
        sc = info["scenarios"].get("pipeline_tx")
        if sc is None:
            continue
        rtts = int(sc["wire"]["rtts"])
        _, instr_txt = _metric_value(sc["work"])
        ms_txt = fmt_ms(float(sc["work"]["wall_ms_median"]))
        lbl = "pgdorm (ad-hoc)" if name == "pgdorm" and "prepared_variant" in sc else info["label"]
        rows_tx.append(
            BarRow(
                label=lbl,
                value=float(rtts),
                value_text=f"{rtts} RTT{'s' if rtts != 1 else ''}",
                note=f"{instr_txt}, {ms_txt}",
                tone="pgdorm" if name == "pgdorm" else "peer",
            )
        )
        if name == "pgdorm" and "prepared_variant" in sc:
            pv = sc["prepared_variant"]
            p_rtts = int(pv["wire"]["rtts"])
            _, p_instr = _metric_value(pv["work"])
            p_ms = fmt_ms(float(pv["work"]["wall_ms_median"]))
            rows_tx.append(
                BarRow(
                    label="pgdorm (prepared)",
                    value=float(p_rtts),
                    value_text=f"{p_rtts} RTT{'s' if p_rtts != 1 else ''}",
                    note=f"{p_instr}, {p_ms}",
                    tone="fast",
                )
            )
    rows_tx.sort(
        key=lambda r: (
            r.value,
            0 if r.tone == "fast" else 1 if r.tone == "pgdorm" else 2,
            r.label,
        )
    )
    pg_tx_r = int(loaded["adapters"]["pgdorm"]["scenarios"]["pipeline_tx"]["wire"]["rtts"])
    peer_tx_rs = [
        int(info["scenarios"]["pipeline_tx"]["wire"]["rtts"])
        for k, info in adapters
        if k != "pgdorm" and "pipeline_tx" in info["scenarios"]
    ]
    tx_aria = (
        f"Multi-statement checkout wire RTTs: pgdorm {pg_tx_r} RTT; "
        f"peers {peer_range(peer_tx_rs)} RTTs"
        if peer_tx_rs
        else f"Multi-statement checkout wire RTTs: pgdorm {pg_tx_r} RTT"
    )
    out[DIAGRAMS_DIR / "bench-pipeline-tx.svg"] = render_single_chart(
        aria_label=tx_aria,
        title="1. Multi-Statement Transaction — Wire Round Trips (lower is better)",
        subtitle="BEGIN + INSERT booking + 3 INSERT charges + COMMIT",
        rows=rows_tx,
        footer=(
            "Wire RTTs counted as true client/server network turnarounds. "
            f"Add RTTs {_MULT} your DB ping for cloud latency."
        ),
    )

    rows_ins: list[BarRow] = []
    for name, info in adapters:
        sc = info["scenarios"].get("bulk_insert")
        if sc is None:
            continue
        val, val_txt = _metric_value(sc["work"])
        ph = sc["plan_hygiene"]
        shapes = f"{ph['insert_sql_shapes']}/{ph['in_sql_shapes']} SQL shapes"
        rows_ins.append(
            BarRow(
                label=info["label"],
                value=val,
                value_text=val_txt,
                note=f"{shapes}, {fmt_ms(float(sc['work']['wall_ms_median']))}",
                tone="pgdorm" if name == "pgdorm" else "peer",
            )
        )
    rows_ins.sort(key=lambda r: r.value)
    pg_ins_txt = next((r.value_text for r in rows_ins if r.tone == "pgdorm"), "")
    peer_ins_min = next((r.value_text for r in rows_ins if r.tone != "pgdorm"), "")
    out[DIAGRAMS_DIR / "bench-bulk-insert.svg"] = render_single_chart(
        aria_label=(
            f"Bulk insert client CPU instructions: pgdorm {pg_ins_txt}; best peer {peer_ins_min}"
        ),
        title=(
            f"2. Bulk Insert ({scale['oltp_rows']:,} rows) "
            "— Client CPU Instructions (lower is better)"
        ),
        subtitle="Hardware instructions retired + distinct SQL shapes across 5 batch / 5 IN sizes",
        rows=rows_ins,
        footer="pgdorm emits 1 UNNEST shape and 1 = ANY($1) shape regardless of batch size.",
    )

    rows_read: list[DualBarRow] = []
    for name, info in adapters:
        sc = info["scenarios"].get("bulk_read_oltp")
        if sc is None:
            continue
        val, val_txt = _metric_value(sc["work"])
        bpr = float(sc["memory"].get("retained_bytes_per_row") or 0.0)
        rows_read.append(
            DualBarRow(
                label=info["label"],
                left_value=val,
                left_text=val_txt,
                right_value=bpr,
                right_text=f"{bpr:.0f} B/row",
                tone="pgdorm" if name == "pgdorm" else "peer",
            )
        )
    rows_read.sort(key=lambda r: r.left_value)
    pg_rd = next((r for r in rows_read if r.tone == "pgdorm"), None)
    best_rd_peer = next((r for r in rows_read if r.tone != "pgdorm"), None)
    rd_aria = (
        f"Bulk OLTP read: pgdorm {pg_rd.left_text} and {pg_rd.right_text}; "
        f"fastest peer {best_rd_peer.label} {best_rd_peer.left_text}"
        if pg_rd and best_rd_peer
        else "Bulk OLTP model hydration CPU instructions and retained memory per row"
    )
    out[DIAGRAMS_DIR / "bench-oltp-read.svg"] = render_dual_chart(
        aria_label=rd_aria,
        title=(
            f"3. Bulk OLTP Read ({scale['oltp_rows']:,} rows) "
            "— CPU & Retained Memory (lower is better)"
        ),
        subtitle="Full typed ORM model hydration; CPU and tracemalloc measured in separate passes",
        left_heading="Client CPU instructions",
        right_heading="Retained Python heap (B/row)",
        rows=rows_read,
        footer="pgdorm hydrates Rust binary PG v3 tuples straight into __slots__ (no __dict__).",
    )

    rows_json: list[BarRow] = []
    for name, info in adapters:
        sc = info["scenarios"].get("api_json")
        if sc is None:
            continue
        val, val_txt = _metric_value(sc["work"])
        label = "pgdorm (pool.json)" if name == "pgdorm" else info["label"]
        peak_s = fmt_bytes(sc["memory"]["peak_py_bytes"])
        ms_s = fmt_ms(float(sc["work"]["wall_ms_median"]))
        rows_json.append(
            BarRow(
                label=label,
                value=val,
                value_text=val_txt,
                note=f"{peak_s} peak, {ms_s}",
                tone="fast" if name == "pgdorm" else "peer",
            )
        )
        if name == "pgdorm" and "pydantic_variant" in sc:
            pv = sc["pydantic_variant"]
            pval, ptxt = _metric_value(pv["work"])
            p_peak = fmt_bytes(pv["memory"]["peak_py_bytes"])
            p_ms = fmt_ms(float(pv["work"]["wall_ms_median"]))
            rows_json.append(
                BarRow(
                    label="pgdorm (OLTP+Pyd)",
                    value=pval,
                    value_text=ptxt,
                    note=f"{p_peak} peak, {p_ms}",
                    tone="pgdorm",
                )
            )
    rows_json.sort(key=lambda r: r.value)
    pg_js = next((r for r in rows_json if r.tone == "fast"), None)
    best_js_peer = next((r for r in rows_json if r.tone == "peer"), None)
    js_aria = (
        f"API JSON endpoint CPU instructions: pgdorm pool.json {pg_js.value_text}; "
        f"best peer {best_js_peer.label} {best_js_peer.value_text}"
        if pg_js and best_js_peer
        else "API JSON serialization CPU instructions across 7 Python ORMs"
    )
    out[DIAGRAMS_DIR / "bench-api-json.svg"] = render_single_chart(
        aria_label=js_aria,
        title=(
            f"4. API JSON Endpoint ({scale['json_rows']:,} rows) "
            "— Client CPU Instructions (lower is better)"
        ),
        subtitle="Query to UTF-8 JSON bytes; includes Rust-encoded pool.json() and OLTP+Pydantic",
        rows=rows_json,
        footer="Peer ORMs use their fastest idiomatic ORM path (zero raw SQL strings).",
    )

    rows_split: list[BarRow] = []
    for name, info in adapters:
        sc = info["scenarios"].get("split_load")
        if sc is None:
            continue
        val, val_txt = _metric_value(sc["work"])
        rtts = int(sc["wire"]["rtts"])
        rows_split.append(
            BarRow(
                label=info["label"],
                value=val,
                value_text=val_txt,
                note=f"{rtts} RTTs, {fmt_ms(float(sc['work']['wall_ms_median']))}",
                tone="pgdorm" if name == "pgdorm" else "peer",
            )
        )
    rows_split.sort(key=lambda r: r.value)
    n_parents = scale["split_parents"]
    n_children = n_parents * scale["split_children_per_parent"]
    pg_sp = next((r for r in rows_split if r.tone == "pgdorm"), None)
    best_sp_peer = next((r for r in rows_split if r.tone != "pgdorm"), None)
    sp_aria = (
        f"Parent-child graph load: pgdorm {pg_sp.value_text}; "
        f"best peer {best_sp_peer.label} {best_sp_peer.value_text}"
        if pg_sp and best_sp_peer
        else "Parent-child graph loading CPU instructions and wire RTTs across 7 Python ORMs"
    )
    out[DIAGRAMS_DIR / "bench-split-load.svg"] = render_single_chart(
        aria_label=sp_aria,
        title=(
            f"5. Parent + Children ({n_parents} + {n_children:,} rows) "
            "— CPU & RTTs (lower is better)"
        ),
        subtitle="pgdorm split_load() (= ANY($1)) vs selectinload / prefetch_related / 2-query",
        rows=rows_split,
        footer="RTT differences come from session BEGIN/ROLLBACK and asyncpg pool RESET ALL.",
    )

    rows_arrow: list[DualBarRow] = []
    for name, info in adapters:
        sc = info["scenarios"].get("arrow_polars")
        if sc is None:
            continue
        ev, etxt = _metric_value(sc["export"]["work"])
        iv, itxt = _metric_value(sc["ingest"]["work"])
        rows_arrow.append(
            DualBarRow(
                label=info["label"],
                left_value=ev,
                left_text=etxt,
                right_value=iv,
                right_text=itxt,
                tone="fast" if name == "pgdorm" else "peer",
            )
        )
    rows_arrow.sort(key=lambda r: r.left_value)
    pg_ar = next((r for r in rows_arrow if r.tone == "fast"), None)
    best_ar_peer = next((r for r in rows_arrow if r.tone != "fast"), None)
    ar_aria = (
        f"PostgreSQL and Polars bridge: pgdorm export {pg_ar.left_text} / "
        f"ingest {pg_ar.right_text}; fastest export peer {best_ar_peer.label} "
        f"{best_ar_peer.left_text}"
        if pg_ar and best_ar_peer
        else "PostgreSQL to Polars export and ingest CPU instructions across 7 Python ORMs"
    )
    out[DIAGRAMS_DIR / "bench-arrow-polars.svg"] = render_dual_chart(
        aria_label=ar_aria,
        title=(
            f"6. PostgreSQL \u2194 Polars ({scale['arrow_rows']:,} rows) "
            "— CPU Instructions (lower is better)"
        ),
        subtitle="pgdorm Rust COPY BINARY + Arrow C Stream handoff vs ORM row/dict bridges",
        left_heading="PG \u2192 Polars export",
        right_heading="Polars \u2192 PG ingest",
        rows=rows_arrow,
        footer="pgdorm decodes/encodes binary COPY in Rust with zero Python row objects.",
    )

    rows_merge: list[BarRow] = []
    for name, info in adapters:
        sc = info["scenarios"].get("staging_merge")
        if sc is None:
            continue
        val, val_txt = _metric_value(sc["work"])
        rtts = int(sc["wire"]["rtts"])
        rows_merge.append(
            BarRow(
                label=info["label"],
                value=val,
                value_text=val_txt,
                note=f"{rtts} RTT{'s' if rtts != 1 else ''}, "
                f"{fmt_ms(float(sc['work']['wall_ms_median']))}",
                tone="fast" if name == "pgdorm" else "peer",
            )
        )
    rows_merge.sort(key=lambda r: r.value)
    n_feed = scale["merge_updates"] + scale["merge_inserts"]
    pg_mg = next((r for r in rows_merge if r.tone == "fast"), None)
    best_mg_peer = next((r for r in rows_merge if r.tone != "fast"), None)
    mg_aria = (
        f"Nightly feed merge: pgdorm {pg_mg.value_text} ({pg_mg.note}); "
        f"best peer {best_mg_peer.label} {best_mg_peer.value_text}"
        if pg_mg and best_mg_peer
        else "Nightly feed sync and delta reporting CPU instructions and wire RTTs"
    )
    out[DIAGRAMS_DIR / "bench-staging-merge.svg"] = render_single_chart(
        aria_label=mg_aria,
        title=f"7. Nightly Feed Merge ({n_feed:,} rows) — CPU & RTTs (lower is better)",
        subtitle="Sync updates + inserts and return (action, sku, old_rate, new_rate) audit deltas",
        rows=rows_merge,
        footer="pgdorm fuses temp staging + UNNEST + INDEX + MERGE ... RETURNING OLD/NEW in 1 RTT.",
    )

    if any("rls_tenant_query" in info["scenarios"] for _, info in adapters):
        rows_rls: list[BarRow] = []
        for name, info in adapters:
            sc = info["scenarios"].get("rls_tenant_query")
            if sc is None:
                continue
            rtts = int(sc["wire"]["rtts"])
            _, instr_txt = _metric_value(sc["work"])
            ms_txt = fmt_ms(float(sc["work"]["wall_ms_median"]))
            rows_rls.append(
                BarRow(
                    label=info["label"],
                    value=float(rtts),
                    value_text=f"{rtts} RTT{'s' if rtts != 1 else ''}",
                    note=f"{instr_txt}, {ms_txt}",
                    tone="fast" if name == "pgdorm" else "peer",
                )
            )
        rows_rls.sort(key=lambda r: (r.value, r.label))
        pg_rls_r = int(
            loaded["adapters"]["pgdorm"]["scenarios"]["rls_tenant_query"]["wire"]["rtts"]
        )
        peer_rls_rs = [
            int(info["scenarios"]["rls_tenant_query"]["wire"]["rtts"])
            for k, info in adapters
            if k != "pgdorm" and "rls_tenant_query" in info["scenarios"]
        ]
        rls_aria = (
            f"Multi-tenant RLS request wire RTTs: pgdorm {pg_rls_r} RTT; "
            f"peers {peer_range(peer_rls_rs)} RTTs"
            if peer_rls_rs
            else f"Multi-tenant RLS request wire RTTs: pgdorm {pg_rls_r} RTT"
        )
        out[DIAGRAMS_DIR / "bench-rls-tenant.svg"] = render_single_chart(
            aria_label=rls_aria,
            title="8. Multi-Tenant RLS Request — Wire Round Trips (lower is better)",
            subtitle="BEGIN + set_config(role, tenant) + RLS SELECT + UPDATE RETURNING + COMMIT",
            rows=rows_rls,
            footer="pgdorm fuses transaction-scoped local_settings + pipeline + COMMIT into 1 RTT.",
        )

    if any("nested_json_api" in info["scenarios"] for _, info in adapters):
        rows_nj: list[BarRow] = []
        for name, info in adapters:
            sc = info["scenarios"].get("nested_json_api")
            if sc is None:
                continue
            val, val_txt = _metric_value(sc["work"])
            rtts = int(sc["wire"]["rtts"])
            peak_s = fmt_bytes(sc["memory"]["peak_py_bytes"])
            rows_nj.append(
                BarRow(
                    label=info["label"],
                    value=val,
                    value_text=val_txt,
                    note=f"{rtts} RTT{'s' if rtts != 1 else ''}, {peak_s} peak",
                    tone="fast" if name == "pgdorm" else "peer",
                )
            )
        rows_nj.sort(key=lambda r: r.value)
        pg_nj = next((r for r in rows_nj if r.tone == "fast"), None)
        best_nj_peer = next((r for r in rows_nj if r.tone != "fast"), None)
        nj_aria = (
            f"Nested parent-child JSON API CPU instructions: pgdorm {pg_nj.value_text}; "
            f"best peer {best_nj_peer.label} {best_nj_peer.value_text}"
            if pg_nj and best_nj_peer
            else "Nested parent-child JSON API CPU instructions across 7 Python ORMs"
        )
        out[DIAGRAMS_DIR / "bench-nested-json.svg"] = render_single_chart(
            aria_label=nj_aria,
            title=(
                f"9. Nested JSON API ({n_parents} + {n_children:,} rows) "
                "— Client CPU Instructions (lower is better)"
            ),
            subtitle="pgdorm lateral_jsonb() + pool.json() (1 RTT) vs ORM prefetch + JSON encode",
            rows=rows_nj,
            footer="pgdorm builds nested JSONB in PostgreSQL and emits UTF-8 bytes in Rust.",
        )

    if any("reverse_etl_duckdb" in info["scenarios"] for _, info in adapters):
        rows_retl: list[BarRow] = []
        for name, info in adapters:
            sc = info["scenarios"].get("reverse_etl_duckdb")
            if sc is None:
                continue
            val, val_txt = _metric_value(sc["work"])
            peak_s = fmt_bytes(sc["memory"]["peak_py_bytes"])
            ms_s = fmt_ms(float(sc["work"]["wall_ms_median"]))
            rows_retl.append(
                BarRow(
                    label=info["label"],
                    value=val,
                    value_text=val_txt,
                    note=f"{peak_s} peak, {ms_s}",
                    tone="fast" if name == "pgdorm" else "peer",
                )
            )
        rows_retl.sort(key=lambda r: r.value)
        n_retl_ev = scale.get("reverse_etl_events", 20_000)
        n_retl_bk = scale.get("reverse_etl_buckets_per_cat", 25) * 8
        pg_re = next((r for r in rows_retl if r.tone == "fast"), None)
        best_re_peer = next((r for r in rows_retl if r.tone != "fast"), None)
        re_aria = (
            f"DuckDB Reverse ETL CPU instructions: pgdorm {pg_re.value_text}; "
            f"best peer {best_re_peer.label} {best_re_peer.value_text}"
            if pg_re and best_re_peer
            else "PostgreSQL to DuckDB analytics and Reverse ETL write-back CPU instructions"
        )
        out[DIAGRAMS_DIR / "bench-reverse-etl.svg"] = render_single_chart(
            aria_label=re_aria,
            title=f"10. Reverse ETL via DuckDB ({n_retl_ev:,} \u2192 {n_retl_bk} rows) — CPU",
            subtitle="Extract PG \u2192 DuckDB GROUP BY \u2192 upsert curated table back to PG",
            rows=rows_retl,
            footer="pgdorm bridges PG <-> DuckDB over Arrow C Stream + COPY BINARY + MERGE.",
        )

    from docsgen.bench_stay import maybe_add_deep_join_chart

    maybe_add_deep_join_chart(out, adapters, scale)
    return out


def _render_meta(loaded: dict[str, Any], adapters: list[tuple[str, dict[str, Any]]]) -> str:
    env = loaded["environment"]
    scale = loaded["scale"]
    ram = f" · {env['ram_gb']} GiB RAM" if env.get("ram_gb") else ""
    hw = (
        "macOS `proc_pid_rusage` (`ri_instructions` / `ri_cycles` / `ri_phys_footprint`)"
        if env.get("hw_counters")
        else "OS `process_time_ns`"
    )
    versions = " · ".join(
        f"**{info['label']}** `{info['version']}` ({info['driver']})" for _, info in adapters
    )
    scale_desc = (
        f"{scale['oltp_rows']:,} OLTP/bulk · {scale['json_rows']:,} JSON · "
        f"{scale['split_parents']}{_MULT}{scale['split_children_per_parent']} split/nested · "
        f"{scale['arrow_rows']:,} Polars · "
        f"{scale['merge_updates']:,}u+{scale['merge_inserts']:,}i merge · "
        f"{scale.get('rls_tenants', 20)}{_MULT}{scale.get('rls_rows_per_tenant', 25)} RLS · "
        f"{scale.get('reverse_etl_events', 20_000):,} DuckDB Reverse ETL · "
        f"warmup={scale['warmup']}, repeats={scale['repeats']} (medians)"
    )
    return "\n".join(
        [
            f"- **Machine:** {env['cpu']} ({env['cpu_cores']} cores{ram}) · "
            f"{env['os']} ({env['arch']})",
            f"- **Runtime:** Python `{env['python']}` · PostgreSQL `{env['postgresql']}` · "
            f"Hardware counters: {hw}",
            f"- **Scale (`{scale['name']}`):** {scale_desc}",
            f"- **Libraries:** {versions}",
            f"- **Snapshot:** `{loaded['generated_at']}` · rev `{env.get('vcs_revision', 'n/a')}`",
        ]
    )


def _render_summary(
    loaded: dict[str, Any],
    adapters: list[tuple[str, dict[str, Any]]],
    *,
    src: Path | None = None,
) -> str:
    pg_sc = loaded["adapters"].get("pgdorm", {}).get("scenarios", {})
    rows = [
        "| Scenario | RTTs (`pgdorm` vs Best Peer) | `pgdorm` Instr "
        "| Best Peer Instr | CPU Ratio |",
        "| :--- | ---: | ---: | ---: | ---: |",
    ]

    def _add(title: str, slug: str, extract_sc: Any) -> None:
        pg_item = extract_sc(pg_sc)
        pg_rtt = int(pg_item["wire"]["rtts"])
        pg_instr = instr_key(pg_item)
        peer_items = [
            (info["label"], extract_sc(info["scenarios"])) for k, info in adapters if k != "pgdorm"
        ]
        best_rtt_peer = min(peer_items, key=lambda p: int(p[1]["wire"]["rtts"]))
        best_cpu_peer = min(peer_items, key=lambda p: instr_key(p[1]))
        b_rtt = int(best_rtt_peer[1]["wire"]["rtts"])
        b_cpu = instr_key(best_cpu_peer[1])
        cell = (
            f"[{title}]({rel_link(src, DOCS_DIR / 'benchmarks' / f'{slug}.md')})"
            if src is not None
            else title
        )
        rows.append(
            f"| {cell} | **{pg_rtt}** vs {b_rtt} | **{fmt_instr(int(pg_instr))}** | "
            f"{fmt_instr(int(b_cpu))} ({best_cpu_peer[0]}) | {ratio(b_cpu, pg_instr)} |"
        )

    _add(
        "1. Multi-Stmt Tx (`pg.prepare()`)",
        "pipeline-tx",
        lambda s: s["pipeline_tx"].get("prepared_variant", s["pipeline_tx"]),
    )
    _add("2. Bulk Insert (10k)", "bulk-insert", lambda s: s["bulk_insert"])
    _add("3. OLTP Read (10k)", "bulk-read-oltp", lambda s: s["bulk_read_oltp"])
    _add("4. API JSON (2k)", "api-json", lambda s: s["api_json"])
    _add("5. Split Load (200+2k)", "split-load", lambda s: s["split_load"])
    _add("6a. PG \u2192 Polars (50k)", "arrow-polars", lambda s: s["arrow_polars"]["export"])
    _add("6b. Polars \u2192 PG (50k)", "arrow-polars", lambda s: s["arrow_polars"]["ingest"])
    _add("7. Nightly Merge (2k)", "staging-merge", lambda s: s["staging_merge"])
    if "rls_tenant_query" in pg_sc:
        _add("8. Multi-Tenant RLS", "rls-tenant-query", lambda s: s["rls_tenant_query"])
    if "nested_json_api" in pg_sc:
        _add("9. Nested JSON API (200+2k)", "nested-json-api", lambda s: s["nested_json_api"])
    if "reverse_etl_duckdb" in pg_sc:
        _add(
            "10. Reverse ETL DuckDB (20k)", "reverse-etl-duckdb", lambda s: s["reverse_etl_duckdb"]
        )
    if "deep_join_graph" in pg_sc:
        _add("11. Deep 7-Table Stay Graph", "deep-join-graph", lambda s: s["deep_join_graph"])
    return "\n".join(rows)


def _render_scenario_table(section: str, adapters: list[tuple[str, dict[str, Any]]]) -> str:
    if section == "pipeline_tx":
        entries_tx: list[tuple[str, bool, dict[str, Any]]] = []
        for name, info in adapters:
            sc = info["scenarios"]["pipeline_tx"]
            title = (
                "pgdorm (ad-hoc AST)"
                if name == "pgdorm" and "prepared_variant" in sc
                else info["label"]
            )
            entries_tx.append((title, name == "pgdorm", sc))
            if name == "pgdorm" and "prepared_variant" in sc:
                entries_tx.append(("pgdorm (`pg.prepare()`)", True, sc["prepared_variant"]))
        entries_tx.sort(key=lambda e: (e[2]["wire"]["rtts"], instr_key(e[2])))
        lines = [
            "| ORM / Path | RTTs | Instr | Server ms | Sent / Recv | ms (IQR) |",
            "| :--- | ---: | ---: | ---: | ---: | ---: |",
        ]
        for label, is_pg, sc in entries_tx:
            w, wire = sc["work"], sc["wire"]
            lbl = f"**{label}**" if is_pg else label
            wire_io = f"{fmt_bytes(wire['bytes_tx'])} / {fmt_bytes(wire['bytes_rx'])}"
            ms = f"{fmt_ms(w['wall_ms_median'])} (IQR {w['wall_ms_iqr']:.2f})"
            lines.append(
                f"| {lbl} | **{wire['rtts']}** | {fmt_instr(w['instructions_median'])} | "
                f"{_fmt_server_ms(w)} | {wire_io} | {ms} |"
            )
        return "\n".join(lines)

    if section == "bulk_insert":
        lines = [
            "| ORM | Instr | RTTs | Server ms | Sent | Ins / IN Shapes | ms (med) |",
            "| :--- | ---: | ---: | ---: | ---: | :---: | ---: |",
        ]
        ordered = sorted(adapters, key=lambda kv: instr_key(kv[1]["scenarios"]["bulk_insert"]))
        for name, info in ordered:
            sc = info["scenarios"]["bulk_insert"]
            w, wire, ph = sc["work"], sc["wire"], sc["plan_hygiene"]
            lbl = f"**{info['label']}**" if name == "pgdorm" else info["label"]
            shapes = f"{ph['insert_sql_shapes']} / {ph['in_sql_shapes']}"
            lines.append(
                f"| {lbl} | {fmt_instr(w['instructions_median'])} | {wire['rtts']} | "
                f"{_fmt_server_ms(w)} | {fmt_bytes(wire['bytes_tx'])} | {shapes} | "
                f"{fmt_ms(w['wall_ms_median'])} |"
            )
        return "\n".join(lines)

    if section == "bulk_read_oltp":
        lines = [
            "| ORM | Instr | Heap/row | Peak Py | RTTs | Server ms | ms (med) |",
            "| :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
        ordered = sorted(adapters, key=lambda kv: instr_key(kv[1]["scenarios"]["bulk_read_oltp"]))
        for name, info in ordered:
            sc = info["scenarios"]["bulk_read_oltp"]
            w, mem, wire = sc["work"], sc["memory"], sc["wire"]
            lbl = f"**{info['label']}**" if name == "pgdorm" else info["label"]
            bpr_val = mem["retained_bytes_per_row"]
            bpr = f"{bpr_val:.0f} B" if bpr_val is not None else "n/a"
            lines.append(
                f"| {lbl} | {fmt_instr(w['instructions_median'])} | {bpr} | "
                f"{fmt_bytes(mem['peak_py_bytes'])} | {wire['rtts']} | "
                f"{_fmt_server_ms(w)} | {fmt_ms(w['wall_ms_median'])} |"
            )
        return "\n".join(lines)

    if section == "api_json":
        entries: list[tuple[str, bool, dict[str, Any]]] = []
        for name, info in adapters:
            sc = info["scenarios"]["api_json"]
            title = "pgdorm (`pool.json()`)" if name == "pgdorm" else info["label"]
            entries.append((title, name == "pgdorm", sc))
            if name == "pgdorm" and "pydantic_variant" in sc:
                entries.append(("pgdorm (`pool.all()` + Pydantic)", True, sc["pydantic_variant"]))
        entries.sort(key=lambda e: instr_key(e[2]))
        lines = [
            "| ORM / Path | Instr | Peak Py | RTTs | Server ms | ms (med) |",
            "| :--- | ---: | ---: | ---: | ---: | ---: |",
        ]
        for label, is_pg, sc in entries:
            w, mem, wire = sc["work"], sc["memory"], sc["wire"]
            lbl = f"**{label}**" if is_pg else label
            lines.append(
                f"| {lbl} | {fmt_instr(w['instructions_median'])} | "
                f"{fmt_bytes(mem['peak_py_bytes'])} | {wire['rtts']} | "
                f"{_fmt_server_ms(w)} | {fmt_ms(w['wall_ms_median'])} |"
            )
        return "\n".join(lines)

    if section == "split_load":
        lines = [
            "| ORM | Instr | RTTs | Peak Py | Server ms | ms (med) |",
            "| :--- | ---: | ---: | ---: | ---: | ---: |",
        ]
        ordered = sorted(adapters, key=lambda kv: instr_key(kv[1]["scenarios"]["split_load"]))
        for name, info in ordered:
            sc = info["scenarios"]["split_load"]
            w, mem, wire = sc["work"], sc["memory"], sc["wire"]
            lbl = f"**{info['label']}**" if name == "pgdorm" else info["label"]
            lines.append(
                f"| {lbl} | {fmt_instr(w['instructions_median'])} | {wire['rtts']} | "
                f"{fmt_bytes(mem['peak_py_bytes'])} | {_fmt_server_ms(w)} | "
                f"{fmt_ms(w['wall_ms_median'])} |"
            )
        return "\n".join(lines)

    if section == "arrow_polars":
        lines = [
            "| ORM | Exp Instr | Exp Peak Py | Exp RTTs | Ing Instr | Ing Peak Py | Ing RTTs |",
            "| :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
        ordered = sorted(
            adapters, key=lambda kv: instr_key(kv[1]["scenarios"]["arrow_polars"]["export"])
        )
        for name, info in ordered:
            sc = info["scenarios"]["arrow_polars"]
            ex, ing = sc["export"], sc["ingest"]
            lbl = f"**{info['label']}**" if name == "pgdorm" else info["label"]
            lines.append(
                f"| {lbl} | {fmt_instr(ex['work']['instructions_median'])} | "
                f"{fmt_bytes(ex['memory']['peak_py_bytes'])} | {ex['wire']['rtts']} | "
                f"{fmt_instr(ing['work']['instructions_median'])} | "
                f"{fmt_bytes(ing['memory']['peak_py_bytes'])} | {ing['wire']['rtts']} |"
            )
        return "\n".join(lines)

    if section == "staging_merge":
        lines = [
            "| ORM | RTTs | Instr | Peak Py | Server ms | Sent / Recv | ms (med) |",
            "| :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
        ordered = sorted(adapters, key=lambda kv: instr_key(kv[1]["scenarios"]["staging_merge"]))
        for name, info in ordered:
            sc = info["scenarios"]["staging_merge"]
            w, mem, wire = sc["work"], sc["memory"], sc["wire"]
            lbl = f"**{info['label']}**" if name == "pgdorm" else info["label"]
            wire_io = f"{fmt_bytes(wire['bytes_tx'])} / {fmt_bytes(wire['bytes_rx'])}"
            lines.append(
                f"| {lbl} | **{wire['rtts']}** | {fmt_instr(w['instructions_median'])} | "
                f"{fmt_bytes(mem['peak_py_bytes'])} | {_fmt_server_ms(w)} | "
                f"{wire_io} | {fmt_ms(w['wall_ms_median'])} |"
            )
        return "\n".join(lines)

    if section == "rls_tenant_query":
        lines = [
            "| ORM | RTTs | Instr | Server ms | Sent / Recv | ms (med) |",
            "| :--- | ---: | ---: | ---: | ---: | ---: |",
        ]
        ordered = sorted(
            adapters,
            key=lambda kv: (
                kv[1]["scenarios"]["rls_tenant_query"]["wire"]["rtts"],
                instr_key(kv[1]["scenarios"]["rls_tenant_query"]),
            ),
        )
        for name, info in ordered:
            sc = info["scenarios"]["rls_tenant_query"]
            w, wire = sc["work"], sc["wire"]
            lbl = f"**{info['label']}**" if name == "pgdorm" else info["label"]
            wire_io = f"{fmt_bytes(wire['bytes_tx'])} / {fmt_bytes(wire['bytes_rx'])}"
            lines.append(
                f"| {lbl} | **{wire['rtts']}** | {fmt_instr(w['instructions_median'])} | "
                f"{_fmt_server_ms(w)} | {wire_io} | {fmt_ms(w['wall_ms_median'])} |"
            )
        return "\n".join(lines)

    if section == "nested_json_api":
        lines = [
            "| ORM | Instr | Peak Py | RTTs | Server ms | ms (med) |",
            "| :--- | ---: | ---: | ---: | ---: | ---: |",
        ]
        ordered = sorted(adapters, key=lambda kv: instr_key(kv[1]["scenarios"]["nested_json_api"]))
        for name, info in ordered:
            sc = info["scenarios"]["nested_json_api"]
            w, mem, wire = sc["work"], sc["memory"], sc["wire"]
            lbl = f"**{info['label']}**" if name == "pgdorm" else info["label"]
            lines.append(
                f"| {lbl} | {fmt_instr(w['instructions_median'])} | "
                f"{fmt_bytes(mem['peak_py_bytes'])} | **{wire['rtts']}** | "
                f"{_fmt_server_ms(w)} | {fmt_ms(w['wall_ms_median'])} |"
            )
        return "\n".join(lines)

    if section == "reverse_etl_duckdb":
        lines = [
            "| ORM | Instr | Peak Py | RTTs | Server ms | ms (med) |",
            "| :--- | ---: | ---: | ---: | ---: | ---: |",
        ]
        ordered = sorted(
            adapters, key=lambda kv: instr_key(kv[1]["scenarios"]["reverse_etl_duckdb"])
        )
        for name, info in ordered:
            sc = info["scenarios"]["reverse_etl_duckdb"]
            w, mem, wire = sc["work"], sc["memory"], sc["wire"]
            lbl = f"**{info['label']}**" if name == "pgdorm" else info["label"]
            lines.append(
                f"| {lbl} | {fmt_instr(w['instructions_median'])} | "
                f"{fmt_bytes(mem['peak_py_bytes'])} | {wire['rtts']} | "
                f"{_fmt_server_ms(w)} | {fmt_ms(w['wall_ms_median'])} |"
            )
        return "\n".join(lines)

    from docsgen.bench_stay import render_extra_scenario_table

    return render_extra_scenario_table(section, adapters)


def render_value(key: str, data: dict[str, Any] | None = None) -> str:
    """Resolve an inline `<!-- dorm:benchval <key> -->` value straight from `bench/results.json`."""
    loaded = load_results() if data is None else data
    if loaded is None:
        return "n/a"
    adapters = loaded["adapters"]
    peer_keys = [
        k for k in loaded.get("adapter_order", adapters) if k != "pgdorm" and k in adapters
    ]

    if key == "meta.pipeline_iqr_max_pct":
        pcts = [
            100.0 * w["instructions_iqr"] / w["instructions_median"]
            for info in adapters.values()
            for w in (info["scenarios"]["pipeline_tx"]["work"],)
            if w.get("instructions_median") and w.get("instructions_iqr") is not None
        ]
        return f"{max(pcts):.1f}%" if pcts else "n/a"

    if key == "pipeline_tx.peers.rtts_range":
        vals = [int(adapters[k]["scenarios"]["pipeline_tx"]["wire"]["rtts"]) for k in peer_keys]
        return peer_range(vals)

    if key == "rls_tenant_query.peers.rtts_range":
        vals = [
            int(adapters[k]["scenarios"]["rls_tenant_query"]["wire"]["rtts"]) for k in peer_keys
        ]
        return peer_range(vals)

    if key == "nested_json_api.ratio_range":
        pg_v = instr_key(adapters["pgdorm"]["scenarios"]["nested_json_api"])
        ratios = [
            instr_key(adapters[k]["scenarios"]["nested_json_api"]) / pg_v
            for k in peer_keys
            if pg_v > 0
        ]
        return f"{min(ratios):.0f}{_MULT}\u2013{max(ratios):.0f}{_MULT}"

    if key == "bulk_insert.best_peer.instr":
        best = min(instr_key(adapters[k]["scenarios"]["bulk_insert"]) for k in peer_keys)
        return fmt_instr(int(best))

    if key == "arrow_polars.ingest.peers.peak_py_range":
        peaks = [
            float(adapters[k]["scenarios"]["arrow_polars"]["ingest"]["memory"]["peak_py_bytes"])
            for k in peer_keys
        ]
        return f"{fmt_bytes(min(peaks))}\u2013{fmt_bytes(max(peaks))}"

    if key == "arrow_polars.ingest.ratio_range":
        pg_v = instr_key(adapters["pgdorm"]["scenarios"]["arrow_polars"]["ingest"])
        ratios = [
            instr_key(adapters[k]["scenarios"]["arrow_polars"]["ingest"]) / pg_v
            for k in peer_keys
            if pg_v > 0
        ]
        return f"{min(ratios):.0f}{_MULT}\u2013{max(ratios):.0f}{_MULT}"

    parts = key.split(".")
    if len(parts) == 3:
        sc_name, orm, metric = parts
        item = adapters[orm]["scenarios"][sc_name]
    elif len(parts) == 4:
        sc_name, sub, orm, metric = parts
        item = adapters[orm]["scenarios"][sc_name][sub]
    else:
        raise KeyError(f"Unknown benchval key: {key!r}")

    if metric == "instr":
        return fmt_instr(item["work"]["instructions_median"])
    if metric == "rtts":
        return str(int(item["wire"]["rtts"]))
    if metric == "peak_py":
        return fmt_bytes(item["memory"]["peak_py_bytes"])
    if metric == "wall_ms":
        return fmt_ms(float(item["work"]["wall_ms_median"]))
    if metric == "wall_iqr":
        return f"{float(item['work']['wall_ms_iqr']):.2f} ms"
    if metric == "retained_bpr":
        bpr = item["memory"]["retained_bytes_per_row"]
        return f"{float(bpr):.0f} B/row" if bpr is not None else "n/a"
    raise KeyError(f"Unknown benchval metric in {key!r}")


def render_section(
    section: str,
    data: dict[str, Any] | None = None,
    *,
    src: Path | None = None,
) -> str:
    """Render a Markdown table or metadata block for `<!-- dorm:bench <section> -->`."""
    loaded = load_results() if data is None else data
    if loaded is None:
        return (
            "> *No benchmark snapshot found (`bench/results.json`). "
            "Run `uv run --no-sync python -m bench.run`.*"
        )
    adapters = ordered_adapters(loaded)
    if section == "meta":
        return _render_meta(loaded, adapters)
    if section == "summary":
        return _render_summary(loaded, adapters, src=src)
    return _render_scenario_table(section, adapters)
