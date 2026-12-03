"""Workloads 14 & 15 (The Multi-Step Workflow) table, pill, and metadata helpers for docsgen."""

from typing import Any

from docsgen.bench import (
    fmt_instr_cell,
    fmt_ms,
    fmt_server_ms,
    instr_key,
    ratio,
)

WORKFLOW_SCENARIO_KEYS: frozenset[str] = frozenset({"workflow_checkin", "workflow_escalation"})

BENCH_GROUPS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "Everyday OLTP & CRUD",
        "Transactions, bulk writes, and slotted row hydration.",
        ("pipeline_tx", "bulk_insert", "bulk_read_oltp"),
    ),
    (
        "Graphs & APIs",
        "Relational graphs, nested JSON endpoints, and zero-hydration wire encoding.",
        ("split_load", "deep_join_graph", "api_json", "nested_json_api"),
    ),
    (
        "PG Native & Data Pipelines",
        "Temp-staged MERGE, multi-tenant RLS, and Arrow COPY bridges to Polars & DuckDB.",
        ("staging_merge", "rls_tenant_query", "arrow_polars", "reverse_etl_duckdb"),
    ),
    (
        "The Multi-Step Workflow",
        "Network-dominant workflows: pipelineable 2-wave vs strictly serial 6-hop chains.",
        ("workflow_checkin", "workflow_escalation"),
    ),
    (
        "Honest Trade-Offs",
        "Everyday cases where stateless architecture or ad-hoc AST compilation costs more.",
        ("point_lookup", "identity_map_read"),
    ),
)

WORKFLOW_META_KWARGS: tuple[dict[str, Any], ...] = (
    {
        "key": "workflow_checkin",
        "slug": "workflow-checkin",
        "number": 14,
        "title": "Check-In & Billing Workflow",
        "short_title": "Check-In Workflow",
        "chart": "bench-workflow-checkin.svg",
        "blurb": (
            "3 independent reads \u2192 Python billing rules \u2192 6 writes + commit: "
            "2-RTT pipelined waves vs 9\u201310 RTT sequential peers."
        ),
        "methods": ("workflow_checkin",),
        "pgdorm_extra_methods": ("workflow_checkin_prepared",),
        "pgdorm_helpers": (
            "_PREP_WF_GUEST",
            "_PREP_WF_ROOM",
            "_PREP_WF_PRIOR",
            "_PREP_WF_BOOKING",
            "_PREP_WF_CHARGE",
            "_PREP_WF_PAYMENT",
            "_PREP_WF_TIER",
        ),
        "story_path": "story/10_pipelining_prepared_stream.md",
        "story_label": "Chapter 10 · Harbour Wi-Fi",
    },
    {
        "key": "workflow_escalation",
        "slug": "workflow-escalation",
        "number": 15,
        "title": "Sequential Chain Escalation",
        "short_title": "Escalation Chain",
        "chart": "bench-workflow-escalation.svg",
        "blurb": (
            "5 strictly data-dependent lookup hops \u2192 Python policy \u2192 write + commit: "
            "6 RTTs (pipelined final write) vs 8\u201310 RTTs \u2014 showing the network floor."
        ),
        "methods": ("workflow_escalation",),
        "story_path": "story/field_notes_nested_hydration.md",
        "story_label": "Field Note 3 · Nested Hydration & Graphs",
    },
)


def workflow_pills(
    key: str, pg_sc: dict[str, Any], peers: list[dict[str, Any]]
) -> list[tuple[str, str]]:
    pg_rtt = int(pg_sc["wire"]["rtts"])
    best_peer_rtt = min(int(p["wire"]["rtts"]) for p in peers)
    pg_cpu = instr_key(pg_sc)
    best_cpu = min(instr_key(p) for p in peers)
    max_peer_rtt = max(int(p["wire"]["rtts"]) for p in peers)
    pills = [(f"{pg_rtt} vs {best_peer_rtt}\u2013{max_peer_rtt} RTTs", "ok")]
    if key == "workflow_checkin":
        prep = pg_sc.get("prepared_variant")
        if prep:
            pills.append((f"pg.prepare(): {ratio(pg_cpu, instr_key(prep))} less CPU", "primary"))
    elif pg_cpu > best_cpu:
        pills.append((f"Best peer {ratio(pg_cpu, best_cpu)} less CPU (0 ms)", "warn"))
    return pills


def render_workflow_table(key: str, adapters: list[tuple[str, dict[str, Any]]]) -> str:
    lines = [
        "| ORM | Instr (Client + PG) | RTTs | Server ms | ms (med) |",
        "| :--- | ---: | ---: | ---: | ---: |",
    ]
    rows: list[tuple[float, str, dict[str, Any], dict[str, Any]]] = []
    for name, info in adapters:
        sc = info["scenarios"].get(key)
        if sc is None:
            continue
        lbl = f"**{info['label']}**" if name == "pgdorm" else str(info["label"])
        if key == "workflow_checkin" and name == "pgdorm":
            lbl = "**pgdorm (ad-hoc)**"
        rows.append((instr_key(sc), lbl, sc["work"], sc["wire"]))
        if key == "workflow_checkin" and name == "pgdorm" and "prepared_variant" in sc:
            pv = sc["prepared_variant"]
            rows.append((instr_key(pv), "**pgdorm (`pg.prepare()`)**", pv["work"], pv["wire"]))
    rows.sort(key=lambda r: r[0])
    for _, lbl, w, wire in rows:
        lines.append(
            f"| {lbl} | {fmt_instr_cell(w)} | {wire['rtts']} | "
            f"{fmt_server_ms(w)} | {fmt_ms(w['wall_ms_median'])} |"
        )
    return "\n".join(lines)
