"""Render benchmark Markdown tables and theme-aware SVG bar charts from `bench/results.json`."""

import json
from dataclasses import dataclass
from html import escape
from pathlib import Path
from typing import Any

from docsgen.paths import BENCH_RESULTS, DIAGRAMS_DIR

_MULT = "\u00d7"
_SANS = 'Geist,system-ui,-apple-system,"Segoe UI",sans-serif'
_MONO = '"Geist Mono",ui-monospace,Menlo,monospace'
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
class _BarRow:
    label: str
    value: float
    value_text: str
    note: str = ""
    tone: str = "peer"


@dataclass(frozen=True, kw_only=True, slots=True)
class _DualBarRow:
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


def _fmt_instr(n: int | None) -> str:
    if n is None:
        return "n/a"
    if n >= 1_000_000_000:
        return f"{n / 1_000_000_000:.2f}B"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.0f}k"
    return str(n)


def _fmt_bytes(n: int | float | None) -> str:
    if n is None:
        return "n/a"
    val = float(n)
    if val >= 1024 * 1024:
        return f"{val / (1024 * 1024):.2f} MiB"
    if val >= 1024:
        return f"{val / 1024:.1f} KiB"
    return f"{val:.0f} B"


def _fmt_ms(ms: float) -> str:
    return f"{ms:.2f} ms" if ms < 100 else f"{ms:.1f} ms"


def _ratio(peer: float, base: float) -> str:
    if base <= 0:
        return "—"
    r = peer / base
    if abs(r - 1.0) < 0.05:
        return f"1.0{_MULT}"
    return f"{r:.1f}{_MULT}"


def _adapters(data: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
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


def _render_single_chart(
    *,
    aria_label: str,
    title: str,
    subtitle: str,
    rows: list[_BarRow],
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


def _render_dual_chart(
    *,
    aria_label: str,
    title: str,
    subtitle: str,
    left_heading: str,
    right_heading: str,
    rows: list[_DualBarRow],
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
        return float(instr), f"{_fmt_instr(instr)} instr"
    cpu_ms = float(work.get("cpu_ms_median", 0.0))
    return cpu_ms, f"{_fmt_ms(cpu_ms)} CPU"


def _instr_key(sc: dict[str, Any]) -> float:
    w = sc["work"]
    return float(w.get("instructions_median") or w.get("cpu_ms_median") or 0.0)


def chart_files(data: dict[str, Any] | None = None) -> dict[Path, str]:
    """Build all 7 tailored benchmark SVG charts keyed by destination path."""
    loaded = load_results() if data is None else data
    if loaded is None:
        return {}
    adapters = _adapters(loaded)
    scale = loaded["scale"]
    out: dict[Path, str] = {}

    rows_tx: list[_BarRow] = []
    for name, info in adapters:
        sc = info["scenarios"].get("pipeline_tx")
        if sc is None:
            continue
        rtts = int(sc["wire"]["rtts"])
        _, instr_txt = _metric_value(sc["work"])
        ms_txt = _fmt_ms(float(sc["work"]["wall_ms_median"]))
        rows_tx.append(
            _BarRow(
                label=info["label"],
                value=float(rtts),
                value_text=f"{rtts} RTT{'s' if rtts != 1 else ''}",
                note=f"{instr_txt}, {ms_txt}",
                tone="fast" if name == "pgdorm" else "peer",
            )
        )
    rows_tx.sort(key=lambda r: (r.value, r.label))
    out[DIAGRAMS_DIR / "bench-pipeline-tx.svg"] = _render_single_chart(
        aria_label="Multi-statement checkout transaction wire round trips across 7 Python ORMs",
        title="1. Multi-Statement Transaction — Wire Round Trips (lower is better)",
        subtitle="BEGIN + INSERT booking + 3 INSERT charges + COMMIT",
        rows=rows_tx,
        footer=(
            "Wire RTTs counted by PG v3 Sync/Query proxy. "
            f"Add RTTs {_MULT} your DB ping for cloud latency."
        ),
    )

    rows_ins: list[_BarRow] = []
    for name, info in adapters:
        sc = info["scenarios"].get("bulk_insert")
        if sc is None:
            continue
        val, val_txt = _metric_value(sc["work"])
        ph = sc["plan_hygiene"]
        shapes = f"{ph['insert_sql_shapes']}/{ph['in_sql_shapes']} SQL shapes"
        rows_ins.append(
            _BarRow(
                label=info["label"],
                value=val,
                value_text=val_txt,
                note=f"{shapes}, {_fmt_ms(float(sc['work']['wall_ms_median']))}",
                tone="pgdorm" if name == "pgdorm" else "peer",
            )
        )
    rows_ins.sort(key=lambda r: r.value)
    out[DIAGRAMS_DIR / "bench-bulk-insert.svg"] = _render_single_chart(
        aria_label="Bulk insert CPU instructions and SQL plan shapes across 7 Python ORMs",
        title=(
            f"2. Bulk Insert ({scale['oltp_rows']:,} rows) "
            "— Client CPU Instructions (lower is better)"
        ),
        subtitle="Hardware instructions retired + distinct SQL shapes across 5 batch / 5 IN sizes",
        rows=rows_ins,
        footer="pgdorm emits 1 UNNEST shape and 1 = ANY($1) shape regardless of batch size.",
    )

    rows_read: list[_DualBarRow] = []
    for name, info in adapters:
        sc = info["scenarios"].get("bulk_read_oltp")
        if sc is None:
            continue
        val, val_txt = _metric_value(sc["work"])
        bpr = float(sc["memory"].get("retained_bytes_per_row") or 0.0)
        rows_read.append(
            _DualBarRow(
                label=info["label"],
                left_value=val,
                left_text=val_txt,
                right_value=bpr,
                right_text=f"{bpr:.0f} B/row",
                tone="pgdorm" if name == "pgdorm" else "peer",
            )
        )
    rows_read.sort(key=lambda r: r.left_value)
    out[DIAGRAMS_DIR / "bench-oltp-read.svg"] = _render_dual_chart(
        aria_label="Bulk OLTP model hydration CPU instructions and retained memory per row",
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

    rows_json: list[_BarRow] = []
    for name, info in adapters:
        sc = info["scenarios"].get("api_json")
        if sc is None:
            continue
        val, val_txt = _metric_value(sc["work"])
        label = "pgdorm (pool.json)" if name == "pgdorm" else info["label"]
        peak_s = _fmt_bytes(sc["memory"]["peak_py_bytes"])
        ms_s = _fmt_ms(float(sc["work"]["wall_ms_median"]))
        rows_json.append(
            _BarRow(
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
            p_peak = _fmt_bytes(pv["memory"]["peak_py_bytes"])
            p_ms = _fmt_ms(float(pv["work"]["wall_ms_median"]))
            rows_json.append(
                _BarRow(
                    label="pgdorm (OLTP+Pyd)",
                    value=pval,
                    value_text=ptxt,
                    note=f"{p_peak} peak, {p_ms}",
                    tone="pgdorm",
                )
            )
    rows_json.sort(key=lambda r: r.value)
    out[DIAGRAMS_DIR / "bench-api-json.svg"] = _render_single_chart(
        aria_label="API JSON serialization CPU instructions across 7 Python ORMs",
        title=(
            f"4. API JSON Endpoint ({scale['json_rows']:,} rows) "
            "— Client CPU Instructions (lower is better)"
        ),
        subtitle="Query to UTF-8 JSON bytes; includes zero-hydration pool.json() and OLTP+Pydantic",
        rows=rows_json,
        footer="Peer ORMs use their fastest idiomatic ORM path (zero raw SQL strings).",
    )

    rows_split: list[_BarRow] = []
    for name, info in adapters:
        sc = info["scenarios"].get("split_load")
        if sc is None:
            continue
        val, val_txt = _metric_value(sc["work"])
        rtts = int(sc["wire"]["rtts"])
        rows_split.append(
            _BarRow(
                label=info["label"],
                value=val,
                value_text=val_txt,
                note=f"{rtts} RTTs, {_fmt_ms(float(sc['work']['wall_ms_median']))}",
                tone="pgdorm" if name == "pgdorm" else "peer",
            )
        )
    rows_split.sort(key=lambda r: r.value)
    n_parents = scale["split_parents"]
    n_children = n_parents * scale["split_children_per_parent"]
    out[DIAGRAMS_DIR / "bench-split-load.svg"] = _render_single_chart(
        aria_label="Parent-child graph loading CPU instructions and wire RTTs across 7 Python ORMs",
        title=(
            f"5. Parent + Children ({n_parents} + {n_children:,} rows) "
            "— CPU & RTTs (lower is better)"
        ),
        subtitle="pgdorm split_load() (= ANY($1)) vs selectinload / prefetch_related / 2-query",
        rows=rows_split,
        footer="RTT differences come from session BEGIN/ROLLBACK and asyncpg pool RESET ALL.",
    )

    rows_arrow: list[_DualBarRow] = []
    for name, info in adapters:
        sc = info["scenarios"].get("arrow_polars")
        if sc is None:
            continue
        ev, etxt = _metric_value(sc["export"]["work"])
        iv, itxt = _metric_value(sc["ingest"]["work"])
        rows_arrow.append(
            _DualBarRow(
                label=info["label"],
                left_value=ev,
                left_text=etxt,
                right_value=iv,
                right_text=itxt,
                tone="fast" if name == "pgdorm" else "peer",
            )
        )
    rows_arrow.sort(key=lambda r: r.left_value)
    out[DIAGRAMS_DIR / "bench-arrow-polars.svg"] = _render_dual_chart(
        aria_label="PostgreSQL to Polars export and ingest CPU instructions across 7 Python ORMs",
        title=(
            f"6. PostgreSQL \u2194 Polars ({scale['arrow_rows']:,} rows) "
            "— CPU Instructions (lower is better)"
        ),
        subtitle="pgdorm zero-copy Arrow C Stream + COPY BINARY vs ORM row/dict bridges",
        left_heading="PG \u2192 Polars export",
        right_heading="Polars \u2192 PG ingest",
        rows=rows_arrow,
        footer="pgdorm streams binary COPY straight to/from Arrow buffers (zero Python rows).",
    )

    rows_merge: list[_BarRow] = []
    for name, info in adapters:
        sc = info["scenarios"].get("staging_merge")
        if sc is None:
            continue
        val, val_txt = _metric_value(sc["work"])
        rtts = int(sc["wire"]["rtts"])
        rows_merge.append(
            _BarRow(
                label=info["label"],
                value=val,
                value_text=val_txt,
                note=f"{rtts} RTT{'s' if rtts != 1 else ''}, "
                f"{_fmt_ms(float(sc['work']['wall_ms_median']))}",
                tone="fast" if name == "pgdorm" else "peer",
            )
        )
    rows_merge.sort(key=lambda r: r.value)
    n_feed = scale["merge_updates"] + scale["merge_inserts"]
    out[DIAGRAMS_DIR / "bench-staging-merge.svg"] = _render_single_chart(
        aria_label="Nightly feed sync and delta reporting CPU instructions and wire RTTs",
        title=f"7. Nightly Feed Merge ({n_feed:,} rows) — CPU & RTTs (lower is better)",
        subtitle="Sync updates + inserts and return (action, sku, old_rate, new_rate) audit deltas",
        rows=rows_merge,
        footer="pgdorm fuses temp staging + UNNEST + INDEX + PG 18 MERGE ... RETURNING in 1 RTT.",
    )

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
        f"{scale['split_parents']}{_MULT}{scale['split_children_per_parent']} split-load · "
        f"{scale['arrow_rows']:,} Polars · "
        f"{scale['merge_updates']:,}u+{scale['merge_inserts']:,}i merge · "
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


def _render_summary(loaded: dict[str, Any], adapters: list[tuple[str, dict[str, Any]]]) -> str:
    pg_sc = loaded["adapters"].get("pgdorm", {}).get("scenarios", {})
    rows = [
        "| Scenario | Metric | `pgdorm` | Best Peer ORM | Median Peer | Ratio vs Best Peer |",
        "| :--- | :--- | ---: | ---: | ---: | ---: |",
    ]

    def _add(title: str, metric_label: str, extract: Any, fmt: Any) -> None:
        pg_val = extract(pg_sc)
        peers = [
            (info["label"], extract(info["scenarios"])) for k, info in adapters if k != "pgdorm"
        ]
        peers.sort(key=lambda p: p[1])
        best_lbl, best_val = peers[0]
        med_val = peers[len(peers) // 2][1]
        rows.append(
            f"| {title} | {metric_label} | **{fmt(pg_val)}** | "
            f"{fmt(best_val)} ({best_lbl}) | {fmt(med_val)} | {_ratio(best_val, pg_val)} |"
        )

    _add(
        "1. Multi-Stmt Transaction",
        "Wire RTTs",
        lambda s: float(s["pipeline_tx"]["wire"]["rtts"]),
        lambda v: f"{int(v)} RTT{'s' if int(v) != 1 else ''}",
    )
    _add(
        "2. Bulk Insert (10k)",
        "Client CPU instr",
        lambda s: _instr_key(s["bulk_insert"]),
        lambda v: _fmt_instr(int(v)),
    )
    _add(
        "3. OLTP Read (10k)",
        "Retained heap",
        lambda s: float(s["bulk_read_oltp"]["memory"]["retained_bytes_per_row"] or 0.0),
        lambda v: f"{v:.0f} B/row",
    )
    _add(
        "4. API JSON (2k)",
        "Client CPU instr",
        lambda s: _instr_key(s["api_json"]),
        lambda v: _fmt_instr(int(v)),
    )
    _add(
        "5. Split Load (200+2k)",
        "Client CPU instr",
        lambda s: _instr_key(s["split_load"]),
        lambda v: _fmt_instr(int(v)),
    )
    _add(
        "6a. PG \u2192 Polars (50k)",
        "Client CPU instr",
        lambda s: _instr_key(s["arrow_polars"]["export"]),
        lambda v: _fmt_instr(int(v)),
    )
    _add(
        "6b. Polars \u2192 PG (50k)",
        "Client CPU instr",
        lambda s: _instr_key(s["arrow_polars"]["ingest"]),
        lambda v: _fmt_instr(int(v)),
    )
    _add(
        "7. Nightly Merge (2k)",
        "Wire RTTs",
        lambda s: float(s["staging_merge"]["wire"]["rtts"]),
        lambda v: f"{int(v)} RTT{'s' if int(v) != 1 else ''}",
    )
    return "\n".join(rows)


def _render_scenario_table(section: str, adapters: list[tuple[str, dict[str, Any]]]) -> str:
    if section == "pipeline_tx":
        lines = [
            "| ORM | Wire RTTs | Client CPU Instr | CPU Cycles | Wire Sent / Recv | Localhost ms |",
            "| :--- | ---: | ---: | ---: | ---: | ---: |",
        ]
        ordered = sorted(
            adapters,
            key=lambda kv: (
                kv[1]["scenarios"]["pipeline_tx"]["wire"]["rtts"],
                _instr_key(kv[1]["scenarios"]["pipeline_tx"]),
            ),
        )
        for name, info in ordered:
            sc = info["scenarios"]["pipeline_tx"]
            w, wire = sc["work"], sc["wire"]
            lbl = f"**{info['label']}**" if name == "pgdorm" else info["label"]
            wire_io = f"{_fmt_bytes(wire['bytes_tx'])} / {_fmt_bytes(wire['bytes_rx'])}"
            ms = f"{_fmt_ms(w['wall_ms_median'])} (\u00b1{w['wall_ms_iqr']:.2f})"
            lines.append(
                f"| {lbl} | **{wire['rtts']}** | {_fmt_instr(w['instructions_median'])} | "
                f"{_fmt_instr(w['cycles_median'])} | {wire_io} | {ms} |"
            )
        return "\n".join(lines)

    if section == "bulk_insert":
        lines = [
            "| ORM | CPU Instr | RTTs | Wire Sent | Insert Shapes | IN/ANY Shapes | Localhost ms |",
            "| :--- | ---: | ---: | ---: | :---: | :---: | ---: |",
        ]
        ordered = sorted(adapters, key=lambda kv: _instr_key(kv[1]["scenarios"]["bulk_insert"]))
        for name, info in ordered:
            sc = info["scenarios"]["bulk_insert"]
            w, wire, ph = sc["work"], sc["wire"], sc["plan_hygiene"]
            lbl = f"**{info['label']}**" if name == "pgdorm" else info["label"]
            lines.append(
                f"| {lbl} | {_fmt_instr(w['instructions_median'])} | {wire['rtts']} | "
                f"{_fmt_bytes(wire['bytes_tx'])} | {ph['insert_sql_shapes']} | "
                f"{ph['in_sql_shapes']} | {_fmt_ms(w['wall_ms_median'])} |"
            )
        return "\n".join(lines)

    if section == "bulk_read_oltp":
        lines = [
            "| ORM | CPU Instr | Retained (B/row) | Peak Py Heap "
            "| RTTs | Wire Recv | Localhost ms |",
            "| :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
        ordered = sorted(adapters, key=lambda kv: _instr_key(kv[1]["scenarios"]["bulk_read_oltp"]))
        for name, info in ordered:
            sc = info["scenarios"]["bulk_read_oltp"]
            w, mem, wire = sc["work"], sc["memory"], sc["wire"]
            lbl = f"**{info['label']}**" if name == "pgdorm" else info["label"]
            bpr_val = mem["retained_bytes_per_row"]
            bpr = f"{bpr_val:.0f} B" if bpr_val is not None else "n/a"
            lines.append(
                f"| {lbl} | {_fmt_instr(w['instructions_median'])} | {bpr} | "
                f"{_fmt_bytes(mem['peak_py_bytes'])} | {wire['rtts']} | "
                f"{_fmt_bytes(wire['bytes_rx'])} | {_fmt_ms(w['wall_ms_median'])} |"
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
        entries.sort(key=lambda e: _instr_key(e[2]))
        lines = [
            "| ORM / Path | CPU Instr | Peak Py Heap | RTTs | Wire Recv | Localhost ms |",
            "| :--- | ---: | ---: | ---: | ---: | ---: |",
        ]
        for label, is_pg, sc in entries:
            w, mem, wire = sc["work"], sc["memory"], sc["wire"]
            lbl = f"**{label}**" if is_pg else label
            lines.append(
                f"| {lbl} | {_fmt_instr(w['instructions_median'])} | "
                f"{_fmt_bytes(mem['peak_py_bytes'])} | {wire['rtts']} | "
                f"{_fmt_bytes(wire['bytes_rx'])} | {_fmt_ms(w['wall_ms_median'])} |"
            )
        return "\n".join(lines)

    if section == "split_load":
        lines = [
            "| ORM | CPU Instr | Wire RTTs | Peak Py Heap | Wire Recv | Localhost ms |",
            "| :--- | ---: | ---: | ---: | ---: | ---: |",
        ]
        ordered = sorted(adapters, key=lambda kv: _instr_key(kv[1]["scenarios"]["split_load"]))
        for name, info in ordered:
            sc = info["scenarios"]["split_load"]
            w, mem, wire = sc["work"], sc["memory"], sc["wire"]
            lbl = f"**{info['label']}**" if name == "pgdorm" else info["label"]
            lines.append(
                f"| {lbl} | {_fmt_instr(w['instructions_median'])} | {wire['rtts']} | "
                f"{_fmt_bytes(mem['peak_py_bytes'])} | {_fmt_bytes(wire['bytes_rx'])} | "
                f"{_fmt_ms(w['wall_ms_median'])} |"
            )
        return "\n".join(lines)

    if section == "arrow_polars":
        lines = [
            "| ORM | Export Instr | Export Peak Py | Export ms "
            "| Ingest Instr | Wire Sent | Ingest ms |",
            "| :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
        ordered = sorted(
            adapters, key=lambda kv: _instr_key(kv[1]["scenarios"]["arrow_polars"]["export"])
        )
        for name, info in ordered:
            sc = info["scenarios"]["arrow_polars"]
            ex, ing = sc["export"], sc["ingest"]
            lbl = f"**{info['label']}**" if name == "pgdorm" else info["label"]
            ex_i = _fmt_instr(ex["work"]["instructions_median"])
            ex_p = _fmt_bytes(ex["memory"]["peak_py_bytes"])
            ex_m = _fmt_ms(ex["work"]["wall_ms_median"])
            in_i = _fmt_instr(ing["work"]["instructions_median"])
            in_w = _fmt_bytes(ing["wire"]["bytes_tx"])
            in_m = _fmt_ms(ing["work"]["wall_ms_median"])
            lines.append(f"| {lbl} | {ex_i} | {ex_p} | {ex_m} | {in_i} | {in_w} | {in_m} |")
        return "\n".join(lines)

    if section == "staging_merge":
        lines = [
            "| ORM | Wire RTTs | CPU Instr | Peak Py Heap | Wire Sent / Recv | Localhost ms |",
            "| :--- | ---: | ---: | ---: | ---: | ---: |",
        ]
        ordered = sorted(adapters, key=lambda kv: _instr_key(kv[1]["scenarios"]["staging_merge"]))
        for name, info in ordered:
            sc = info["scenarios"]["staging_merge"]
            w, mem, wire = sc["work"], sc["memory"], sc["wire"]
            lbl = f"**{info['label']}**" if name == "pgdorm" else info["label"]
            wire_io = f"{_fmt_bytes(wire['bytes_tx'])} / {_fmt_bytes(wire['bytes_rx'])}"
            lines.append(
                f"| {lbl} | **{wire['rtts']}** | {_fmt_instr(w['instructions_median'])} | "
                f"{_fmt_bytes(mem['peak_py_bytes'])} | {wire_io} | {_fmt_ms(w['wall_ms_median'])} |"
            )
        return "\n".join(lines)

    raise KeyError(f"Unknown bench region section: {section!r}")


def render_section(section: str, data: dict[str, Any] | None = None) -> str:
    """Render a Markdown table or metadata block for `<!-- dorm:bench <section> -->`."""
    loaded = load_results() if data is None else data
    if loaded is None:
        return (
            "> *No benchmark snapshot found (`bench/results.json`). "
            "Run `uv run --no-sync python -m bench.run`.*"
        )
    adapters = _adapters(loaded)
    if section == "meta":
        return _render_meta(loaded, adapters)
    if section == "summary":
        return _render_summary(loaded, adapters)
    return _render_scenario_table(section, adapters)
