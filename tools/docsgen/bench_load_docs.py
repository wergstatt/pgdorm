"""Docsgen tables, throughput SVGs, load mosaic, and everyday-vs-tuned renderers."""

import ast
import textwrap
from pathlib import Path
from typing import Any

from docsgen.bench_charts import ChartSpec, DualBarRow, render_dual_chart
from docsgen.bench_fmt import (
    fmt_bytes,
    fmt_instr,
    fmt_instr_cell,
    fmt_ms,
    fmt_server_ms,
    instr_key,
    load_results,
    ordered_adapters,
)
from docsgen.bench_meta import BenchScenarioMeta
from docsgen.paths import BENCH_DIR, DIAGRAMS_DIR, DOCS_DIR, rel_link

type AdapterList = list[tuple[str, dict[str, Any]]]

LOAD_AND_STREAM_KEYS: frozenset[str] = frozenset(
    {"stream_export", "nested_top_n", "contended_booking", "dashboard_queries"}
)

STREAM_TOPN_SCENARIOS: tuple[BenchScenarioMeta, ...] = (
    BenchScenarioMeta(
        key="stream_export",
        slug="stream-export",
        number=19,
        title="Streaming Large Export",
        short_title="Streaming Export",
        chart="bench-stream-export.svg",
        blurb=(
            "Stream 100,000 rows in bounded memory with time-to-first-batch: "
            "1-RTT chunked `pool.stream()` vs server-side cursor peers "
            "(`not available` where absent)."
        ),
        methods=("stream_events",),
        story_path="story/10_pipelining_prepared_stream.md",
        story_label="Chapter 10 · Harbour Wi-Fi",
    ),
    BenchScenarioMeta(
        key="nested_top_n",
        slug="nested-top-n",
        number=20,
        title="2-Level Nested Top-N per Parent",
        short_title="Nested Top-N",
        chart="bench-nested-top-n.svg",
        blurb=(
            "Fetch 50 guests with their latest 3 bookings (out of 200 each) and 5 charges per "
            "booking in 1 RTT via 2-level `pgd.include(..., limit=3)` vs LATERAL & Window peers."
        ),
        methods=("query_nested_top_n",),
        pgdorm_helpers=("_TopChargeOut", "_TopBookingOut", "_TopGuestOut", "_prep_nested_top_n"),
        story_path="story/field_notes_nested_hydration.md",
        story_label="Field Note 3 · Nested Hydration & Graphs",
    ),
)

LOAD_SCENARIOS: tuple[BenchScenarioMeta, ...] = (
    BenchScenarioMeta(
        key="contended_booking",
        slug="contended-booking",
        number=21,
        title="Contended Row Lock (FOR UPDATE)",
        short_title="Contended Lock",
        chart="bench-contended-booking.svg",
        blurb=(
            "16 parallel clients updating the same hot stock row (`FOR UPDATE` → Python pricing "
            "→ writes + commit) under real 0 ms & 1 ms delay: shorter lock hold = higher ops/s."
        ),
        methods=("contended_book_one",),
        pgdorm_helpers=("_PREP_LOCK_STOCK", "_PREP_DEC_STOCK"),
        story_path="story/10_pipelining_prepared_stream.md",
        story_label="Chapter 10 · Harbour Wi-Fi",
    ),
    BenchScenarioMeta(
        key="dashboard_queries",
        slug="dashboard-queries",
        number=22,
        title="8-Query Dashboard Under Load",
        short_title="8-Query Dashboard",
        chart="bench-dashboard-queries.svg",
        blurb=(
            "40 clients sharing a 10-connection pool at real 1 ms delay running 8 independent "
            "indexed queries: 1-RTT single-conn `pool.pipeline()` vs sequential & `asyncio.gather`."
        ),
        methods=("dashboard_queries_seq",),
        pgdorm_helpers=(
            "_PREP_DASH_GUEST",
            "_PREP_DASH_RECENT_BKS",
            "_PREP_DASH_CHARGES",
            "_PREP_DASH_PAYMENTS",
            "_PREP_DASH_ROOM",
            "_PREP_DASH_DORM",
            "_prep_dash_core",
        ),
        story_path="story/10_pipelining_prepared_stream.md",
        story_label="Chapter 10 · Harbour Wi-Fi",
    ),
)

_EVERYDAY_METHODS: dict[tuple[str, str], str] = {
    ("sqlalchemy", "pipeline_tx"): "tx_checkout_everyday",
    ("sqlalchemy", "bulk_update"): "bulk_update_feed_items_everyday",
    ("sqlalchemy", "nested_json_api"): "nested_json_bookings_everyday",
    ("sqlalchemy", "get_or_create_batch"): "get_or_create_feed_items_everyday",
    ("sqlalchemy", "workflow_checkin"): "workflow_checkin_everyday",
    ("sqlalchemy", "contended_booking"): "contended_book_one_everyday",
    ("sqlalchemy", "nested_top_n"): "query_nested_top_n_everyday",
    ("django", "pipeline_tx"): "tx_checkout_everyday",
    ("django", "bulk_update"): "bulk_update_feed_items_everyday",
    ("django", "nested_json_api"): "nested_json_bookings_everyday",
    ("django", "get_or_create_batch"): "get_or_create_feed_items_everyday",
    ("django", "workflow_checkin"): "workflow_checkin_everyday",
    ("django", "contended_booking"): "contended_book_one_everyday_sync",
    ("django", "nested_top_n"): "query_nested_top_n_everyday",
}


def _lbl(name: str, info: dict[str, Any]) -> str:
    return f"**{info['label']}**" if name == "pgdorm" else str(info["label"])


def render_stream_export_table(adapters: AdapterList) -> str:
    lines = [
        "| ORM | Batch | 1st Batch | Instr (Client + PG) "
        "| Peak Py | Peak Py @ 1k | RTTs | ms (med) |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    avail: list[tuple[float, str, dict[str, Any]]] = []
    unavail: list[tuple[str, dict[str, Any]]] = []
    for name, info in adapters:
        sc = info["scenarios"].get("stream_export")
        if sc is None:
            continue
        if sc.get("not_available"):
            unavail.append((name, info))
        else:
            avail.append((instr_key(sc), name, info))
    avail.sort(key=lambda t: t[0])
    for _, name, info in avail:
        sc = info["scenarios"]["stream_export"]
        w, mem, wire = sc["work"], sc["memory"], sc["wire"]
        b1k = sc.get("by_batch_size", {}).get("1000", {})
        peak_1k = fmt_bytes(b1k["memory"]["peak_py_bytes"]) if "memory" in b1k else "n/a"
        lines.append(
            f"| {_lbl(name, info)} | {int(sc['batch_size']):,} | "
            f"{fmt_ms(float(sc.get('first_batch_ms', 0.0)))} | {fmt_instr_cell(w)} | "
            f"{fmt_bytes(mem['peak_py_bytes'])} | {peak_1k} | **{wire['rtts']}** | "
            f"{fmt_ms(w['wall_ms_median'])} |"
        )
    for name, info in unavail:
        lines.append(
            f"| {_lbl(name, info)} | — | — | *not available (no streaming cursor API)* "
            "| — | — | — | — |"
        )
    return "\n".join(lines)


def render_nested_top_n_table(adapters: AdapterList) -> str:
    lines = [
        "| ORM | Instr (Client + PG) | Plan Rows Read | Peak Py | RTTs | Server ms | ms (med) |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    ordered = sorted(
        (a for a in adapters if "nested_top_n" in a[1]["scenarios"]),
        key=lambda kv: instr_key(kv[1]["scenarios"]["nested_top_n"]),
    )
    for name, info in ordered:
        sc = info["scenarios"]["nested_top_n"]
        w, mem, wire = sc["work"], sc["memory"], sc["wire"]
        plan_rows = sc.get("explain_rows_read")
        pr_s = f"{int(plan_rows):,}" if plan_rows is not None else "n/a"
        lines.append(
            f"| {_lbl(name, info)} | {fmt_instr_cell(w)} | {pr_s} | "
            f"{fmt_bytes(mem['peak_py_bytes'])} | **{wire['rtts']}** | "
            f"{fmt_server_ms(w)} | {fmt_ms(w['wall_ms_median'])} |"
        )
    return "\n".join(lines)


def render_contended_booking_table(adapters: AdapterList) -> str:
    lines = [
        "| ORM | 0 ms Throughput | 1 ms Throughput | 1 ms p50 / p95 "
        "| RTTs/op (Lock-held) | Client CPU/op | Measured Ping |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    ordered = sorted(
        (a for a in adapters if "contended_booking" in a[1]["scenarios"]),
        key=lambda kv: float(
            kv[1]["scenarios"]["contended_booking"]["load"]["delay_1ms"]["ops_per_sec"]
        ),
        reverse=True,
    )
    for name, info in ordered:
        ld = info["scenarios"]["contended_booking"]["load"]
        d0, d1 = ld["delay_0ms"], ld["delay_1ms"]
        lock_rtts = int(d1.get("lock_held_rtts", max(1, round(d1["rtts_per_op"]) - 1)))
        cpu_s = (
            fmt_instr(int(d1["client_instr_per_op"]))
            if d1.get("client_instr_per_op") is not None
            else fmt_ms(float(d1["client_cpu_ms_per_op"]))
        )
        lines.append(
            f"| {_lbl(name, info)} | {d0['ops_per_sec']:,.0f} ops/s | "
            f"**{d1['ops_per_sec']:,.0f} ops/s** | "
            f"{d1['p50_ms']:.2f} / {d1['p95_ms']:.2f} ms | "
            f"**{d1['rtts_per_op']:.2f}** ({lock_rtts}) | {cpu_s} | "
            f"{d1['measured_ping_ms']:.2f} ms |"
        )
    return "\n".join(lines)


def render_dashboard_queries_table(adapters: AdapterList) -> str:
    lines = [
        "| ORM | Strategy (Loaded) | 1-Client @ 1 ms | Loaded @ 1 ms "
        "| Loaded p50 / p95 | RTTs/op | Measured Ping |",
        "| :--- | :--- | ---: | ---: | ---: | ---: | ---: |",
    ]
    ordered = sorted(
        (a for a in adapters if "dashboard_queries" in a[1]["scenarios"]),
        key=lambda kv: float(
            kv[1]["scenarios"]["dashboard_queries"]["load"]["loaded_1ms"]["ops_per_sec"]
        ),
        reverse=True,
    )
    for name, info in ordered:
        ld = info["scenarios"]["dashboard_queries"]["load"]
        c1, cl = ld["single_client_1ms"], ld["loaded_1ms"]
        strat = str(cl.get("strategy", "seq"))
        lines.append(
            f"| {_lbl(name, info)} | `{strat}` | {c1['ops_per_sec']:,.0f} ops/s | "
            f"**{cl['ops_per_sec']:,.0f} ops/s** | "
            f"{cl['p50_ms']:.2f} / {cl['p95_ms']:.2f} ms | "
            f"**{cl['rtts_per_op']:.2f}** | {cl['measured_ping_ms']:.2f} ms |"
        )
    return "\n".join(lines)


def _contended_chart(adapters: AdapterList) -> str | None:
    rows: list[DualBarRow] = []
    for name, info in adapters:
        sc = info["scenarios"].get("contended_booking")
        if not sc or "load" not in sc:
            continue
        d0, d1 = sc["load"]["delay_0ms"], sc["load"]["delay_1ms"]
        rows.append(
            DualBarRow(
                label=str(info["label"]),
                left_value=float(d0["ops_per_sec"]),
                left_text=f"{d0['ops_per_sec']:,.0f} ops/s",
                left_tooltip=(
                    f"{info['label']} (0 ms): {d0['ops_per_sec']:,.0f} ops/s · "
                    f"p50 {d0['p50_ms']:.2f} ms · p95 {d0['p95_ms']:.2f} ms · "
                    f"{d0['rtts_per_op']:.2f} RTT/op"
                ),
                right_value=float(d1["ops_per_sec"]),
                right_text=f"{d1['ops_per_sec']:,.0f} ops/s",
                right_tooltip=(
                    f"{info['label']} (1 ms): {d1['ops_per_sec']:,.0f} ops/s · "
                    f"p50 {d1['p50_ms']:.2f} ms · p95 {d1['p95_ms']:.2f} ms · "
                    f"{d1['rtts_per_op']:.2f} RTT/op (ping {d1['measured_ping_ms']:.2f} ms)"
                ),
                tone="fast" if name == "pgdorm" else "peer",
            )
        )
    if not rows:
        return None
    rows.sort(key=lambda r: r.right_value, reverse=True)
    return render_dual_chart(
        ChartSpec(
            aria_label=(
                "Contended row lock throughput (ops/s, higher is better) at 0 ms and 1 ms delay"
            ),
            title="21. Contended Row Lock (FOR UPDATE) — Throughput (ops/s, higher is better)",
            subtitle=(
                "16 clients / 8 pool conns updating the same stock row via separate-process proxy"
            ),
            footer=(
                "Higher ops/s is better · Shorter FOR UPDATE lock hold multiplies "
                "real-latency throughput"
            ),
            id_prefix="bench-contended-booking",
        ),
        rows,
        left_heading="0 ms real proxy (ops/s)",
        right_heading="1 ms real proxy (ops/s)",
    )


def _dashboard_chart(adapters: AdapterList) -> str | None:
    rows: list[DualBarRow] = []
    for name, info in adapters:
        sc = info["scenarios"].get("dashboard_queries")
        if not sc or "load" not in sc:
            continue
        c1, cl = sc["load"]["single_client_1ms"], sc["load"]["loaded_1ms"]
        rows.append(
            DualBarRow(
                label=str(info["label"]),
                left_value=float(c1["ops_per_sec"]),
                left_text=f"{c1['ops_per_sec']:,.0f} ops/s",
                left_tooltip=(
                    f"{info['label']} (1 client @ 1 ms, {c1.get('strategy')}): "
                    f"{c1['ops_per_sec']:,.0f} ops/s · p50 {c1['p50_ms']:.2f} ms · "
                    f"{c1['rtts_per_op']:.2f} RTT/op"
                ),
                right_value=float(cl["ops_per_sec"]),
                right_text=f"{cl['ops_per_sec']:,.0f} ops/s",
                right_tooltip=(
                    f"{info['label']} (loaded @ 1 ms, {cl.get('strategy')}): "
                    f"{cl['ops_per_sec']:,.0f} ops/s · p50 {cl['p50_ms']:.2f} ms · "
                    f"p95 {cl['p95_ms']:.2f} ms · {cl['rtts_per_op']:.2f} RTT/op"
                ),
                tone="fast" if name == "pgdorm" else "peer",
            )
        )
    if not rows:
        return None
    rows.sort(key=lambda r: r.right_value, reverse=True)
    return render_dual_chart(
        ChartSpec(
            aria_label="8-query dashboard throughput (ops/s, higher is better) at 1 ms real delay",
            title="22. 8-Query Dashboard Under Load — Throughput (ops/s, higher is better)",
            subtitle=(
                "1 ms real proxy delay · 1-RTT single-conn pipeline vs sequential & gather peers"
            ),
            footer=(
                "Higher ops/s is better · Best of seq vs gather published per async peer; "
                "Django uses 1 conn/thread"
            ),
            id_prefix="bench-dashboard-queries",
        ),
        rows,
        left_heading="1 client @ 1 ms (ops/s)",
        right_heading="40 clients / 10 conns @ 1 ms (ops/s)",
    )


def render_load_charts(data: dict[str, Any] | None = None) -> dict[Path, str]:
    """Generate native throughput (`ops/s`, higher is better) SVGs for the 2 load workloads."""
    loaded = load_results() if data is None else data
    if loaded is None:
        return {}
    adapters = ordered_adapters(loaded)
    out: dict[Path, str] = {}
    if cb_svg := _contended_chart(adapters):
        out[DIAGRAMS_DIR / "bench-contended-booking.svg"] = cb_svg
    if dq_svg := _dashboard_chart(adapters):
        out[DIAGRAMS_DIR / "bench-dashboard-queries.svg"] = dq_svg
    return out


def render_load_mosaic(src: Path, data: dict[str, Any] | None = None) -> str:
    """Render the dedicated Concurrency & Real-Latency Load tiles on `docs/benchmarks/index.md`."""
    loaded = load_results() if data is None else data
    if loaded is None:
        return "> *No benchmark snapshot found (`bench/results.json`).*"
    pg_sc = loaded["adapters"].get("pgdorm", {}).get("scenarios", {})
    adapter_count = len(ordered_adapters(loaded))
    lines: list[str] = ['<div class="dorm-mosaic" markdown="1">', ""]
    for meta in LOAD_SCENARIOS:
        if meta.key not in pg_sc:
            continue
        detail_href = rel_link(src, DOCS_DIR / "benchmarks" / f"{meta.slug}.md")
        chart_href = rel_link(src, DIAGRAMS_DIR / meta.chart)
        lines.extend(
            [
                '<article class="dorm-tile" markdown="1">',
                f'<div class="dorm-tile__kicker">Workload {meta.number:02d} '
                "· Real-Latency Load</div>\n",
                f"### [{meta.title}]({detail_href}){{ .dorm-tile__link }}\n",
                '<div class="dorm-tile__chart" markdown="1">',
                f"![{meta.title} throughput chart]({chart_href})\n</div>\n",
                f'<p class="dorm-tile__blurb" markdown="span">{meta.blurb}</p>\n',
                '<div class="dorm-tile__cta" aria-hidden="true">'
                f"Open load breakdown &amp; {adapter_count} contender implementations →</div>",
                "</article>\n",
            ]
        )
    lines.append("</div>")
    return "\n".join(lines).rstrip()


def _extract_method_src(path: Path, method_name: str) -> str:
    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src, filename=str(path))
    lines = src.splitlines()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == method_name:
            start = node.lineno - 1
            end = node.end_lineno or node.lineno
            return textwrap.dedent("\n".join(lines[start:end]))
    return ""


def _everyday_table_rows(
    label: str,
    tuned_sc: dict[str, Any],
    ev_sc: dict[str, Any],
    *,
    is_load: bool,
    ev_loc: int,
    docs_link: str,
) -> list[str]:
    if is_load:
        td1, ed1 = tuned_sc["load"]["delay_1ms"], ev_sc["load"]["delay_1ms"]
        return [
            f"| {label} | Tuned (ranked) | **{td1['ops_per_sec']:,.0f} ops/s** | "
            f"{td1['p50_ms']:.2f} / {td1['p95_ms']:.2f} ms | {td1['rtts_per_op']:.2f} | — | — |",
            f"| {label} | Everyday ORM | {ed1['ops_per_sec']:,.0f} ops/s | "
            f"{ed1['p50_ms']:.2f} / {ed1['p95_ms']:.2f} ms | {ed1['rtts_per_op']:.2f} | "
            f"{ev_loc} | {docs_link} |",
        ]
    tw, tm, twire = tuned_sc["work"], tuned_sc["memory"], tuned_sc["wire"]
    ew, em, ewire = ev_sc["work"], ev_sc["memory"], ev_sc["wire"]
    return [
        f"| {label} | Tuned (ranked) | **{twire['rtts']}** | {fmt_instr_cell(tw)} | "
        f"{fmt_bytes(tm['peak_py_bytes'])} | {fmt_ms(tw['wall_ms_median'])} | — | — |",
        f"| {label} | Everyday ORM | {ewire['rtts']} | {fmt_instr_cell(ew)} | "
        f"{fmt_bytes(em['peak_py_bytes'])} | {fmt_ms(ew['wall_ms_median'])} | "
        f"{ev_loc} | {docs_link} |",
    ]


def _render_everyday_details(
    src: Path, ev_file: Path, snippet: str, *, label: str, note: str, docs_link: str, ev_loc: int
) -> str:
    href = rel_link(src, ev_file)
    return "\n".join(
        (
            f'<details class="contender" data-label="{label} (everyday)" markdown="1">',
            f"<summary>{label} — Everyday ORM ({ev_loc} LOC)</summary>",
            "",
            f"{note} · [`{ev_file.name}`]({href}) · {docs_link}",
            "",
            f'```python title="bench/adapters/{ev_file.name}"',
            snippet,
            "```",
            "",
            "</details>",
        )
    )


def _everyday_entry(
    src: Path,
    scenario_key: str,
    name: str,
    info: dict[str, Any],
    tuned_sc: dict[str, Any],
    ev_sc: dict[str, Any],
    *,
    is_load: bool,
) -> tuple[list[str], str | None]:
    ev_fname = "everyday_sa.py" if name == "sqlalchemy" else "everyday_django.py"
    ev_file = BENCH_DIR / "adapters" / ev_fname
    m_name = _EVERYDAY_METHODS.get((name, scenario_key), "")
    snippet = _extract_method_src(ev_file, m_name) if m_name and ev_file.is_file() else ""
    ev_loc = sum(1 for ln in snippet.splitlines() if ln.strip())
    docs_url = str(ev_sc.get("docs_url", ""))
    docs_link = f"[Docs]({docs_url})" if docs_url else "—"
    lbl = str(info["label"])
    rows = _everyday_table_rows(
        lbl, tuned_sc, ev_sc, is_load=is_load, ev_loc=ev_loc, docs_link=docs_link
    )
    details = (
        _render_everyday_details(
            src,
            ev_file,
            snippet,
            label=lbl,
            note=str(ev_sc.get("note", "")),
            docs_link=docs_link,
            ev_loc=ev_loc,
        )
        if snippet
        else None
    )
    return rows, details


def render_everyday_section(
    src: Path, scenario_key: str, data: dict[str, Any] | None = None
) -> str:
    """Render the detail-page Everyday ORM vs Hand-Tuned comparison for SQLAlchemy 2 & Django."""
    loaded = load_results() if data is None else data
    if loaded is None:
        return ""
    entries = [
        (name, info, sc, sc["everyday_variant"])
        for name, info in ordered_adapters(loaded)
        if (sc := info["scenarios"].get(scenario_key)) and "everyday_variant" in sc
    ]
    if not entries:
        return ""

    is_load = entries[0][2].get("kind") == "load"
    hdr = (
        "| Peer | Variant | 1 ms Throughput | p50 / p95 | RTTs/op | Everyday LOC | Official Docs |"
        if is_load
        else "| Peer | Variant | RTTs | Instr (Client + PG) | Peak Py | ms (med) "
        "| Everyday LOC | Official Docs |"
    )
    sep = (
        "| :--- | :--- | ---: | ---: | ---: | ---: | :--- |"
        if is_load
        else "| :--- | :--- | ---: | ---: | ---: | ---: | ---: | :--- |"
    )
    lines: list[str] = [
        "All rankings and charts above use each peer's **hand-tuned** zero-raw-SQL adapter. "
        "Below is how the same workload behaves using the **official-docs everyday ORM path** "
        "(shown for context only; never used in headlines or mosaic scores).",
        "",
        hdr,
        sep,
    ]
    code_blocks: list[str] = []
    for name, info, tuned_sc, ev_sc in entries:
        rows, details = _everyday_entry(
            src, scenario_key, name, info, tuned_sc, ev_sc, is_load=is_load
        )
        lines.extend(rows)
        if details is not None:
            code_blocks.append(details)
    if code_blocks:
        lines.append("")
        lines.extend(code_blocks)
    return "\n".join(lines)
