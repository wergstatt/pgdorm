"""Interactive benchmark payload, static Duration@1ms SVG fallback, and MkDocs HTML enhancer."""

import html
import json
import re
from pathlib import Path
from typing import Any

from _compat import frozendict
from docsgen import bench
from docsgen.bench_charts import (
    BarRow,
    ChartSpec,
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
        "bench-bulk-update.svg": "bulk_update",
        "bench-oltp-read.svg": "bulk_read_oltp",
        "bench-point-lookup.svg": "point_lookup",
        "bench-keyset-pagination.svg": "keyset_pagination",
        "bench-deep-join-graph.svg": "deep_join_graph",
        "bench-nested-m2m.svg": "nested_m2m_api",
        "bench-distinct-on.svg": "distinct_on_latest",
        "bench-nested-json.svg": "nested_json_api",
        "bench-copy-ingest.svg": "copy_ingest",
        "bench-staging-merge.svg": "staging_merge",
        "bench-get-or-create.svg": "get_or_create_batch",
        "bench-rls-tenant.svg": "rls_tenant_query",
        "bench-rich-types.svg": "rich_types_codec",
        "bench-work-queue.svg": "work_queue_claim",
        "bench-workflow-checkin.svg": "workflow_checkin",
        "bench-workflow-escalation.svg": "workflow_escalation",
        "bench-stream-export.svg": "stream_export",
        "bench-nested-top-n.svg": "nested_top_n",
    }
)
SCENARIO_TO_CHART_PREFIX: frozendict[str, str] = frozendict(
    {sc: fn.removesuffix(".svg") for fn, sc in CHART_FILE_TO_SCENARIO.items()}
)
_SCENARIO_TITLES: frozendict[str, tuple[str, str]] = frozendict(
    {
        "pipeline_tx": ("1. Multi-Statement Transaction", "1 booking + 3 charges + commit"),
        "bulk_insert": ("2. Bulk Insert & Plan Hygiene", "Insert rows in one batch"),
        "bulk_update": ("3. Bulk Update (UNNEST)", "Update 2,000 rows by PK in 1 statement"),
        "bulk_read_oltp": ("4. Bulk OLTP Read", "Hydrate typed ORM instances in order"),
        "point_lookup": ("5. Single-Row Point Lookup", "1 PK lookup (prepared vs ad-hoc)"),
        "keyset_pagination": (
            "6. Keyset Pagination",
            "10 cursor pages x 50 rows via seek_after",
        ),
        "deep_join_graph": ("7. Deep 7-Table Stay Graph", "200 stays across 7 linked tables"),
        "nested_m2m_api": ("8. M:N Junction & Pydantic DTO", "200 stays + M:N companions -> DTO"),
        "distinct_on_latest": (
            "9. Latest per Group (DISTINCT ON)",
            "1,000 latest tariffs across 20,000 rows",
        ),
        "nested_json_api": ("10. Nested Parent + Children JSON", "200 bookings + 2,000 charges"),
        "copy_ingest": ("11. Native Binary COPY Ingest", "Stream 20,000 rows via binary COPY"),
        "staging_merge": ("12. Nightly Feed Merge", "1,000 updates + 1,000 inserts + deltas"),
        "get_or_create_batch": (
            "13. PG 19 ON CONFLICT DO SELECT",
            "500 SKUs (80% existing) in 1 RTT",
        ),
        "rls_tenant_query": ("14. Multi-Tenant RLS Request", "Tenant context + SELECT + UPDATE"),
        "rich_types_codec": (
            "15. Rich PG Types Codec",
            "1,000 UUID + TEXT[] + Pydantic JSONB rows",
        ),
        "work_queue_claim": ("16. SKIP LOCKED Job Queue Claim", "Claim 10 tasks in 1 writable CTE"),
        "workflow_checkin": ("17. Check-In & Billing Workflow", "3 reads -> billing -> 6 writes"),
        "workflow_escalation": ("18. Sequential Chain Escalation", "5 dependent hops -> write"),
        "stream_export": ("19. Streaming Large Export", "Stream 100,000 rows in bounded memory"),
        "nested_top_n": ("20. 2-Level Nested Top-N", "50 guests x latest 3 bookings x 5 charges"),
    }
)


def _entry(
    label: str,
    tone: str,
    sc_part: dict[str, Any],
    *,
    fallback_mem: dict[str, Any] | None = None,
    has_py_heap: bool = True,
    is_pgdorm: bool = False,
    is_primary: bool = False,
) -> dict[str, Any]:
    work, wire = sc_part["work"], sc_part["wire"]
    mem = sc_part.get("memory") or fallback_mem or {}
    return {
        "label": label,
        "tone": tone,
        "cpu_ms": round(float(work.get("cpu_ms_median", 0.0)), 4),
        "server_ms": round(float(work.get("server_ms_median", 0.0)), 4),
        "rtts": int(wire.get("rtts", 0)),
        "client_instr": int(work.get("instructions_median", 0)),
        "server_instr": int(work.get("server_instructions_median", 0)),
        "peak_py_bytes": int(mem.get("peak_py_bytes", 0)),
        "retained_py_bytes": int(mem.get("retained_py_bytes", 0)),
        "has_py_heap": has_py_heap,
        "is_pgdorm": is_pgdorm,
        "is_primary": is_primary,
    }


def _pgdorm_rows(key: str, sc: dict[str, Any], label: str) -> list[dict[str, Any]]:
    if key in {"pipeline_tx", "point_lookup", "keyset_pagination", "workflow_checkin"}:
        best = sc.get("prepared_variant") or sc
        return [
            _entry(
                label,
                "fast",
                best,
                fallback_mem=sc.get("memory"),
                is_pgdorm=True,
                is_primary=True,
            )
        ]
    return [_entry(label, "fast", sc, is_pgdorm=True, is_primary=True)]


def _single_entries(key: str, adapters: list[tuple[str, dict[str, Any]]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for name, info in adapters:
        sc = info["scenarios"].get(key)
        if sc is None or sc.get("not_available") or sc.get("kind") == "load":
            continue
        if name == "pgdorm":
            rows.extend(_pgdorm_rows(key, sc, str(info["label"])))
        else:
            rows.append(_entry(str(info["label"]), "peer", sc, has_py_heap=True))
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
        exp.append(
            _entry(lbl, tone, sc["export"], has_py_heap=True, is_pgdorm=is_pg, is_primary=is_pg)
        )
        ing.append(
            _entry(lbl, tone, sc["ingest"], has_py_heap=True, is_pgdorm=is_pg, is_primary=is_pg)
        )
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


def _duration_row(e: dict[str, Any], latency_ms: float = 1.0, base: float = 0.0) -> BarRow:
    c, s = float(e["cpu_ms"]), float(e["server_ms"])
    n = int(e["rtts"]) * latency_ms
    tot = c + s + n
    pg_pct = round((s / tot) * 100) if tot > 0 else 0
    net_pct = round((n / tot) * 100) if tot > 0 else 0
    scale = (100.0 / base) if base > 0.0 else 1.0
    disp = tot * scale
    tip = (
        f"{e['label']}: {round(disp):,} ({fmt_duration_ms(tot)} — Client {fmt_duration_ms(c)} + "
        f"PG {fmt_duration_ms(s)} ({pg_pct}%) + "
        f"Net {fmt_duration_ms(n)} ({net_pct}%, {e['rtts']} RTT))"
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


def _duration_base(entries: list[dict[str, Any]], latency_ms: float = 1.0) -> float:
    primary = next((e for e in entries if e["is_primary"]), entries[0])
    return max(
        float(primary["cpu_ms"]) + float(primary["server_ms"]) + int(primary["rtts"]) * latency_ms,
        1e-6,
    )


def render_duration_svg_files(data: dict[str, Any] | None = None) -> dict[Path, str]:
    """Render Normalized Duration @ 1 ms SVG fallbacks (pgdorm = 100) for all benchmark charts."""
    payload = build_bench_payload(data)
    out: dict[Path, str] = {}
    footer = (
        "Dashed blue line = 100 (pgdorm baseline) · % inside hatched / dotted segments = "
        "PG Server / Network share · lower is better"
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
            sub = f"{spec['subtitle']} · Normalized Duration (pgdorm = 100 · 1 ms/RTT)"
            out[path] = render_dual_chart(
                ChartSpec(
                    aria_label=f"{spec['title']} normalized duration at 1 ms/RTT",
                    title=spec["title"],
                    subtitle=sub,
                    footer=footer,
                    id_prefix=prefix,
                    show_values=False,
                    axis_unit="index",
                ),
                drows,
                left_heading=spec["left_heading"],
                right_heading=spec["right_heading"],
            )
        else:
            b = _duration_base(spec["rows"])
            rows = sorted((_duration_row(e, base=b) for e in spec["rows"]), key=lambda r: r.value)
            sub = f"{spec['subtitle']} · Normalized Duration (pgdorm = 100 · 1 ms/RTT)"
            out[path] = render_single_chart(
                ChartSpec(
                    aria_label=f"{spec['title']} normalized duration at 1 ms/RTT",
                    title=spec["title"],
                    subtitle=sub,
                    footer=footer,
                    id_prefix=prefix,
                    show_values=False,
                    axis_unit="index",
                ),
                rows,
            )
    return out


_SVG_BLOCK_RE = re.compile(r'<svg class="dorm-diagram"[^>]*>.*?</svg>', re.DOTALL)
_PREFIX_RE = re.compile(r'id="(bench-[a-z0-9-]+)-(?:hatch|dots|clip)-')
_TOOLBAR_HTML = toolbar_html()


def inject_bench_ui(page_html: str, page_url: str) -> str:
    """Wrap interactive benchmark SVGs and inject sticky controls + JSON payload on MkDocs pages."""
    if not page_url.startswith("benchmarks/"):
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
    payload_json = html.escape(json.dumps(page_data, separators=(",", ":")), quote=False)
    data_tag = (
        f'<template id="dorm-bench-data">{payload_json}</template>'
        '<div id="dorm-btip" class="dorm-btip" role="tooltip" hidden></div>'
    )
    return upgraded + "\n" + data_tag
