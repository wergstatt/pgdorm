"""Interactive benchmark payload, static Duration@1ms SVG fallback, and MkDocs HTML enhancer."""

import json
import re
from pathlib import Path
from typing import Any

from docsgen import bench
from docsgen.bench_charts import (
    BarRow,
    DualBarRow,
    fmt_duration_ms,
    render_dual_chart,
    render_single_chart,
)
from docsgen.bench_grid import toolbar_html
from docsgen.paths import DIAGRAMS_DIR

CHART_FILE_TO_SCENARIO: frozendict[str, str] = frozendict(
    {
        "bench-pipeline-tx.svg": "pipeline_tx",
        "bench-bulk-insert.svg": "bulk_insert",
        "bench-oltp-read.svg": "bulk_read_oltp",
        "bench-api-json.svg": "api_json",
        "bench-split-load.svg": "split_load",
        "bench-arrow-polars.svg": "arrow_polars",
        "bench-staging-merge.svg": "staging_merge",
        "bench-rls-tenant.svg": "rls_tenant_query",
        "bench-nested-json.svg": "nested_json_api",
        "bench-reverse-etl.svg": "reverse_etl_duckdb",
        "bench-deep-join-graph.svg": "deep_join_graph",
        "bench-point-lookup.svg": "point_lookup",
        "bench-identity-map.svg": "identity_map_read",
        "bench-workflow-checkin.svg": "workflow_checkin",
        "bench-workflow-escalation.svg": "workflow_escalation",
    }
)
SCENARIO_TO_CHART_PREFIX: frozendict[str, str] = frozendict(
    {sc: fn.removesuffix(".svg") for fn, sc in CHART_FILE_TO_SCENARIO.items()}
)
_SCENARIO_TITLES: frozendict[str, tuple[str, str]] = frozendict(
    {
        "pipeline_tx": ("1. Multi-Statement Transaction", "1 booking + 3 charges + commit"),
        "bulk_insert": ("2. Bulk Insert & Plan Hygiene", "Insert rows in one batch"),
        "bulk_read_oltp": ("3. Bulk OLTP Read", "Hydrate typed ORM instances in order"),
        "api_json": ("4. API JSON Endpoint", "Query 2,000 rows -> UTF-8 JSON bytes"),
        "split_load": ("5. Parent + Children Graph Load", "200 bookings + 2,000 charges"),
        "arrow_polars": ("6. PostgreSQL <-> Polars Bridge", "Export & Ingest 20,000 rows"),
        "staging_merge": ("7. Nightly Feed Merge", "1,000 updates + 1,000 inserts + deltas"),
        "rls_tenant_query": ("8. Multi-Tenant RLS Request", "Tenant context + SELECT + UPDATE"),
        "nested_json_api": ("9. Nested Parent + Children JSON", "200 bookings + 2,000 charges"),
        "reverse_etl_duckdb": ("10. Reverse ETL via DuckDB", "10,000 events -> DuckDB -> PG merge"),
        "deep_join_graph": ("11. Deep 7-Table Stay Graph", "200 stays across 7 linked tables"),
        "point_lookup": ("12. Single-Row Ad-Hoc Point Lookup", "1 PK lookup (no batching)"),
        "identity_map_read": ("13. Repeated-PK Service Lookups", "3 layers x 30 PKs in 1 tx"),
        "workflow_checkin": ("14. Check-In & Billing Workflow", "3 reads -> billing -> 6 writes"),
        "workflow_escalation": ("15. Sequential Chain Escalation", "5 dependent hops -> write"),
    }
)


def _entry(
    label: str,
    tone: str,
    sc_part: dict[str, Any],
    *,
    is_pgdorm: bool = False,
    is_primary: bool = False,
) -> dict[str, Any]:
    work, wire = sc_part["work"], sc_part["wire"]
    return {
        "label": label,
        "tone": tone,
        "cpu_ms": round(float(work.get("cpu_ms_median", 0.0)), 4),
        "server_ms": round(float(work.get("server_ms_median", 0.0)), 4),
        "rtts": int(wire.get("rtts", 0)),
        "client_instr": int(work.get("instructions_median", 0)),
        "server_instr": int(work.get("server_instructions_median", 0)),
        "is_pgdorm": is_pgdorm,
        "is_primary": is_primary,
    }


def _pgdorm_rows(key: str, sc: dict[str, Any], label: str) -> list[dict[str, Any]]:
    if key in {"pipeline_tx", "point_lookup", "workflow_checkin"}:
        out = [_entry("pgdorm (ad-hoc)", "pgdorm", sc, is_pgdorm=True, is_primary=True)]
        if pv := sc.get("prepared_variant"):
            out.append(_entry("pgdorm (pg.prepare())", "fast", pv, is_pgdorm=True))
        return out
    if key == "api_json":
        out = [_entry("pgdorm (wire json)", "fast", sc, is_pgdorm=True, is_primary=True)]
        for vkey, vlbl in (
            ("server_json_variant", "pgdorm (server json)"),
            ("pydantic_variant", "pgdorm (OLTP+Pydantic)"),
        ):
            if v := sc.get(vkey):
                out.append(_entry(vlbl, "pgdorm", v, is_pgdorm=True))
        return out
    tone = "pgdorm" if key == "identity_map_read" else "fast"
    return [_entry(label, tone, sc, is_pgdorm=True, is_primary=True)]


def _single_entries(key: str, adapters: list[tuple[str, dict[str, Any]]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for name, info in adapters:
        sc = info["scenarios"].get(key)
        if sc is None:
            continue
        if name == "pgdorm":
            rows.extend(_pgdorm_rows(key, sc, str(info["label"])))
        else:
            rows.append(_entry(str(info["label"]), "peer", sc))
    return rows


def _dual_entries(adapters: list[tuple[str, dict[str, Any]]]) -> dict[str, list[dict[str, Any]]]:
    exp: list[dict[str, Any]] = []
    ing: list[dict[str, Any]] = []
    for name, info in adapters:
        sc = info["scenarios"].get("arrow_polars")
        if sc is None:
            continue
        is_pg = name == "pgdorm"
        tone = "fast" if is_pg else "peer"
        lbl = str(info["label"])
        exp.append(_entry(lbl, tone, sc["export"], is_pgdorm=is_pg, is_primary=is_pg))
        ing.append(_entry(lbl, tone, sc["ingest"], is_pgdorm=is_pg, is_primary=is_pg))
    return {"export": exp, "ingest": ing}


def build_bench_payload(data: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    loaded = bench.load_results() if data is None else data
    if loaded is None:
        return {}
    order = loaded.get("adapter_order", list(loaded["adapters"]))
    adapters = [(k, loaded["adapters"][k]) for k in order if k in loaded["adapters"]]
    payload: dict[str, dict[str, Any]] = {}
    for key, (title, subtitle) in _SCENARIO_TITLES.items():
        if key not in loaded["adapters"]["pgdorm"]["scenarios"]:
            continue
        base = {"id_prefix": SCENARIO_TO_CHART_PREFIX[key], "title": title, "subtitle": subtitle}
        if key == "arrow_polars":
            dual = _dual_entries(adapters)
            payload[key] = {
                **base,
                "kind": "dual",
                "left_heading": "Export (PG -> Polars)",
                "right_heading": "Ingest (Polars -> PG)",
                "left": dual["export"],
                "right": dual["ingest"],
            }
        else:
            payload[key] = {**base, "kind": "single", "rows": _single_entries(key, adapters)}
    return payload


def _fmt_ratio(a: float, b: float) -> str:
    if b <= 0.0:
        return "1.0\u00d7"
    r = a / b
    return f"{r:.0f}\u00d7" if r >= 10.0 else f"{r:.1f}\u00d7"


def duration_headline_pill(spec: dict[str, Any], *, latency_ms: float = 1.0) -> tuple[str, str]:
    """Compute the default Duration @ 1 ms headline pill `(text, tone)` matching bench_charts.js."""
    if spec["kind"] == "dual":
        lm = {e["label"]: _duration_row(e, latency_ms).value for e in spec["left"]}
        rm = {e["label"]: _duration_row(e, latency_ms).value for e in spec["right"]}
        totals = [(e, lm[e["label"]] + rm[e["label"]]) for e in spec["left"]]
    else:
        totals = [(e, _duration_row(e, latency_ms).value) for e in spec["rows"]]
    pg = next((t for t in totals if t[0]["is_primary"]), None)
    peers = [t for t in totals if not t[0]["is_pgdorm"]]
    if pg is None or not peers:
        return ("", "muted")
    best_peer = min(peers, key=lambda t: t[1])
    pg_val = fmt_duration_ms(pg[1])
    if pg[1] <= best_peer[1]:
        if pg[1] == best_peer[1]:
            return (f"Tie · {pg_val}", "ok")
        return (f"pgdorm {_fmt_ratio(best_peer[1], pg[1])} faster · {pg_val}", "ok")
    return (
        f"{best_peer[0]['label']} {_fmt_ratio(pg[1], best_peer[1])} faster · pgdorm {pg_val}",
        "warn",
    )


def _duration_row(e: dict[str, Any], latency_ms: float = 1.0, base: float = 0.0) -> BarRow:
    c, s = float(e["cpu_ms"]), float(e["server_ms"])
    n = int(e["rtts"]) * latency_ms
    tot = c + s + n
    pg_pct = round((s / tot) * 100) if tot > 0 else 0
    scale = (100.0 / base) if base > 0.0 else 1.0
    disp = tot * scale
    tip = (
        f"{e['label']}: {round(disp):,} ({fmt_duration_ms(tot)} — Client {fmt_duration_ms(c)} + "
        f"PG {fmt_duration_ms(s)} ({pg_pct}%) + Net {fmt_duration_ms(n)}, {e['rtts']} RTT)"
    )
    return BarRow(
        label=str(e["label"]),
        value=disp,
        server_value=s * scale,
        network_value=n * scale,
        value_text=f"{round(disp):,}" if base > 0.0 else fmt_duration_ms(tot),
        tone=str(e["tone"]),
        tooltip=tip,
    )


def _duration_base(entries: list[dict[str, Any]]) -> float:
    primary = next((e for e in entries if e["is_primary"]), entries[0])
    return max(float(primary["cpu_ms"]) + float(primary["server_ms"]), 1e-6)


def render_duration_svg_files(data: dict[str, Any] | None = None) -> dict[Path, str]:
    """Render Normalized Duration @ 1 ms SVG fallbacks (pgdorm py+PG = 100) for all 15 charts."""
    payload = build_bench_payload(data)
    out: dict[Path, str] = {}
    footer = (
        "Dashed blue line = 100 (pgdorm py+PG baseline) · % inside hatched segment = PG Server "
        "share · lower is better"
    )
    for spec in payload.values():
        prefix = spec["id_prefix"]
        path = DIAGRAMS_DIR / f"{prefix}.svg"
        if spec["kind"] == "dual":
            bl, br = _duration_base(spec["left"]), _duration_base(spec["right"])
            lm = {e["label"]: _duration_row(e, base=bl) for e in spec["left"]}
            rm = {e["label"]: _duration_row(e, base=br) for e in spec["right"]}
            drows = [
                DualBarRow(
                    label=lbl,
                    left_value=lm[lbl].value,
                    left_server_value=lm[lbl].server_value,
                    left_network_value=lm[lbl].network_value,
                    left_text=lm[lbl].value_text,
                    left_tooltip=lm[lbl].tooltip,
                    right_value=rm[lbl].value,
                    right_server_value=rm[lbl].server_value,
                    right_network_value=rm[lbl].network_value,
                    right_text=rm[lbl].value_text,
                    right_tooltip=rm[lbl].tooltip,
                    tone=lm[lbl].tone,
                )
                for lbl in sorted(lm, key=lambda k: lm[k].value + rm[k].value)
            ]
            sub = f"{spec['subtitle']} · Normalized Duration (pgdorm py+PG = 100 · 1 ms/RTT)"
            out[path] = render_dual_chart(
                aria_label=f"{spec['title']} normalized duration at 1 ms/RTT",
                title=spec["title"],
                subtitle=sub,
                left_heading=spec["left_heading"],
                right_heading=spec["right_heading"],
                rows=drows,
                footer=footer,
                id_prefix=prefix,
                show_values=False,
                axis_unit="index",
            )
        else:
            b = _duration_base(spec["rows"])
            rows = sorted((_duration_row(e, base=b) for e in spec["rows"]), key=lambda r: r.value)
            sub = f"{spec['subtitle']} · Normalized Duration (pgdorm py+PG = 100 · 1 ms/RTT)"
            out[path] = render_single_chart(
                aria_label=f"{spec['title']} normalized duration at 1 ms/RTT",
                title=spec["title"],
                subtitle=sub,
                rows=rows,
                footer=footer,
                id_prefix=prefix,
                show_values=False,
                axis_unit="index",
            )
    return out


_SVG_BLOCK_RE = re.compile(r'<svg class="dorm-diagram"[^>]*>.*?</svg>', re.DOTALL)
_PREFIX_RE = re.compile(r'id="(bench-[a-z0-9-]+)-(?:hatch|dots|clip)-')
_TOOLBAR_HTML = toolbar_html()


def inject_bench_ui(page_html: str, page_url: str) -> str:
    """Wrap interactive benchmark SVGs and inject sticky controls + JSON payload on MkDocs pages."""
    if not page_url.startswith("benchmarks/") or "orm-benchmarks" in page_url:
        return page_html
    found: list[str] = []

    def _wrap(m: re.Match[str]) -> str:
        svg = m.group(0)
        pm = _PREFIX_RE.search(svg)
        sc = CHART_FILE_TO_SCENARIO.get(f"{pm.group(1)}.svg") if pm else None
        if sc is None:
            return svg
        if sc not in found:
            found.append(sc)
        return f'<div class="dorm-bchart" data-bench-scenario="{sc}">{svg}</div>'

    upgraded = _SVG_BLOCK_RE.sub(_wrap, page_html)
    if not found:
        return page_html
    full_payload = build_bench_payload()
    page_data = {k: full_payload[k] for k in found if k in full_payload}
    slot = '<div class="dorm-bbar-slot"></div>'
    if slot in upgraded:
        upgraded = upgraded.replace(slot, _TOOLBAR_HTML, 1)
    else:
        upgraded = upgraded.replace(
            '<div class="dorm-bchart"', f'{_TOOLBAR_HTML}\n<div class="dorm-bchart"', 1
        )
    data_tag = (
        f'<script type="application/json" id="dorm-bench-data">'
        f"{json.dumps(page_data, separators=(',', ':'))}</script>"
        '<div id="dorm-btip" class="dorm-btip" role="tooltip" hidden></div>'
    )
    return upgraded + "\n" + data_tag
