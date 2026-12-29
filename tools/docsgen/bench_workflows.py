"""Workloads 16 & 17 (The Multi-Step Workflow) table, pill, and metadata helpers for docsgen."""

from typing import Any

from docsgen.bench import (
    fmt_instr_cell,
    fmt_ms,
    fmt_server_ms,
    instr_key,
    ratio,
)
from docsgen.bench_meta import BenchGroup, BenchScenarioMeta

WORKFLOW_SCENARIO_KEYS: frozenset[str] = frozenset({"workflow_checkin", "workflow_escalation"})

BENCH_GROUPS: tuple[BenchGroup, ...] = (
    BenchGroup(
        title="Everyday OLTP & CRUD",
        blurb=(
            "Transactions, bulk writes and updates, slotted hydration, prepared lookups, "
            "and keyset pagination."
        ),
        keys=(
            "pipeline_tx",
            "bulk_insert",
            "bulk_update",
            "bulk_read_oltp",
            "point_lookup",
            "keyset_pagination",
        ),
    ),
    BenchGroup(
        title="Graphs, Joins & APIs",
        blurb=(
            "Deep 7-table graphs, M:N Pydantic DTOs, DISTINCT ON latest-per-group, "
            "and decorrelated server-aggregated JSON."
        ),
        keys=(
            "deep_join_graph",
            "nested_m2m_api",
            "distinct_on_latest",
            "nested_json_api",
        ),
    ),
    BenchGroup(
        title="PG Native & Data Pipelines",
        blurb=(
            "Binary COPY ingest, staged MERGE, PG 19 ON CONFLICT DO SELECT, "
            "transaction-safe RLS, and rich PG types."
        ),
        keys=(
            "copy_ingest",
            "staging_merge",
            "get_or_create_batch",
            "rls_tenant_query",
            "rich_types_codec",
        ),
    ),
    BenchGroup(
        title="Queues & Multi-Step Workflows",
        blurb=(
            "Atomic SKIP LOCKED job queues, 2-wave pipelined workflows, serial floors, and "
            "architectural trade-offs."
        ),
        keys=("work_queue_claim", "workflow_checkin", "workflow_escalation"),
    ),
)

WORKFLOW_SCENARIOS: tuple[BenchScenarioMeta, ...] = (
    BenchScenarioMeta(
        key="workflow_checkin",
        slug="workflow-checkin",
        number=17,
        title="Check-In & Billing Workflow",
        short_title="Check-In Workflow",
        chart="bench-workflow-checkin.svg",
        blurb=(
            "3 independent reads \u2192 Python billing rules \u2192 6 writes + commit inside one "
            "transaction: 2-RTT pipelined waves vs 4\u201312 RTT peers."
        ),
        methods=("workflow_checkin",),
        pgdorm_extra_methods=("workflow_checkin_prepared",),
        pgdorm_helpers=(
            "_PREP_WF_GUEST",
            "_PREP_WF_ROOM",
            "_PREP_WF_PRIOR",
            "_PREP_WF_BOOKING",
            "_PREP_WF_CHARGE",
            "_PREP_WF_PAYMENT",
            "_PREP_WF_TIER",
        ),
        story_path="story/10_pipelining_prepared_stream.md",
        story_label="Chapter 10 · Harbour Wi-Fi",
    ),
    BenchScenarioMeta(
        key="workflow_escalation",
        slug="workflow-escalation",
        number=18,
        title="Sequential Chain Escalation",
        short_title="Escalation Chain",
        chart="bench-workflow-escalation.svg",
        blurb=(
            "5 strictly data-dependent lookup hops \u2192 Python policy \u2192 write + commit: "
            "6 RTTs (pipelined final write) vs 8\u201311 RTTs \u2014 showing the network floor."
        ),
        methods=("workflow_escalation",),
        story_path="story/field_notes_nested_hydration.md",
        story_label="Field Note 3 · Nested Hydration & Graphs",
    ),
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
            pills.append((f"pgd.prepare(): {ratio(pg_cpu, instr_key(prep))} less CPU", "primary"))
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
        best = (
            sc.get("prepared_variant", sc) if key == "workflow_checkin" and name == "pgdorm" else sc
        )
        rows.append((instr_key(best), lbl, best["work"], best["wire"]))
    rows.sort(key=lambda r: r[0])
    for _, lbl, w, wire in rows:
        lines.append(
            f"| {lbl} | {fmt_instr_cell(w)} | {wire['rtts']} | "
            f"{fmt_server_ms(w)} | {fmt_ms(w['wall_ms_median'])} |"
        )
    return "\n".join(lines)
