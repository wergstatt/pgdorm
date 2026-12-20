"""Workload 9 (deep_join_graph) chart, table, and code-tab helpers for docsgen."""

from pathlib import Path
from typing import Any

from docsgen.bench import (
    BarRow,
    ChartSpec,
    fmt_bytes,
    fmt_instr_cell,
    fmt_ms,
    fmt_server_ms,
    instr_key,
    metric_parts,
    ratio,
    render_single_chart,
)
from docsgen.bench_meta import BenchScenarioMeta
from docsgen.bench_tradeoffs import (
    TRADEOFF_SCENARIOS,
    maybe_add_tradeoff_charts,
    render_tradeoff_table,
    render_tradeoffs_tile,
    tradeoff_pills,
)
from docsgen.bench_workflows import (
    WORKFLOW_SCENARIO_KEYS,
    WORKFLOW_SCENARIOS,
    render_workflow_table,
    workflow_pills,
)
from docsgen.paths import BENCH_DIR, DIAGRAMS_DIR

EXTRA_SCENARIOS: tuple[BenchScenarioMeta, ...] = (
    BenchScenarioMeta(
        key="deep_join_graph",
        slug="deep-join-graph",
        number=9,
        title="Deep Multi-Join Stay Graph",
        short_title="Deep Stay Graph",
        chart="bench-deep-join-graph.svg",
        blurb=(
            "Hydrate 200 active stays across 7 tables (4-hop N:1 chain + 2 parallel 1:N branches): "
            "nested `.into()` + `= ANY($1)` pipeline (2 RTT) vs ORM eager loaders."
        ),
        methods=("load_deep_stay_graph",),
        story_path="story/field_notes_nested_hydration.md",
        story_label="Field Note 3 · Nested Hydration & Graphs",
    ),
    *TRADEOFF_SCENARIOS,
    *WORKFLOW_SCENARIOS,
)


def maybe_add_deep_join_chart(
    out: dict[Path, str],
    adapters: list[tuple[str, dict[str, Any]]],
    scale: dict[str, Any],
) -> None:
    if any("deep_join_graph" in info["scenarios"] for _, info in adapters):
        out[DIAGRAMS_DIR / "bench-deep-join-graph.svg"] = render_deep_join_chart(adapters, scale)
    maybe_add_tradeoff_charts(out, adapters, scale)


def adapter_path_for(scenario_key: str, name: str) -> Path:
    if name == "seaorm":
        if scenario_key in WORKFLOW_SCENARIO_KEYS:
            return BENCH_DIR / "rust_seaorm" / "src" / "scenarios" / "workflow.rs"
        if scenario_key in {"deep_join_graph", "point_lookup", "identity_map_read"}:
            return BENCH_DIR / "rust_seaorm" / "src" / "scenarios" / "stay.rs"
        return BENCH_DIR / "rust_seaorm" / "src" / "scenarios" / "core.rs"
    if scenario_key in WORKFLOW_SCENARIO_KEYS:
        mod = "workflow_sa" if name == "sqlalchemy" else f"workflow_{name}"
        return BENCH_DIR / "adapters" / f"{mod}.py"
    if scenario_key in {"deep_join_graph", "point_lookup", "identity_map_read"}:
        mod = "stay_sa" if name == "sqlalchemy" else f"stay_{name}"
        return BENCH_DIR / "adapters" / f"{mod}.py"
    return BENCH_DIR / "adapters" / f"{name}_adapter.py"


def deep_join_pills(
    pg_sc: dict[str, Any], peers: list[dict[str, Any]], key: str = "deep_join_graph"
) -> list[tuple[str, str]]:
    if key in WORKFLOW_SCENARIO_KEYS:
        return workflow_pills(key, pg_sc, peers)
    if key in {"point_lookup", "identity_map_read"}:
        return tradeoff_pills(key, pg_sc, peers)
    best_cpu = min(instr_key(p) for p in peers)
    pg_cpu = instr_key(pg_sc)
    return [
        (f"{ratio(best_cpu, pg_cpu)} fewer CPU instr", "ok"),
        (f"{int(pg_sc['wire']['rtts'])} RTTs", "primary"),
    ]


def render_deep_join_chart(
    adapters: list[tuple[str, dict[str, Any]]],
    scale: dict[str, Any],
) -> str:
    rows: list[BarRow] = []
    for name, info in adapters:
        sc = info["scenarios"].get("deep_join_graph")
        if sc is None:
            continue
        val, sval, val_txt = metric_parts(sc["work"])
        rtts = int(sc["wire"]["rtts"])
        ms_s = fmt_ms(float(sc["work"]["wall_ms_median"]))
        rows.append(
            BarRow(
                label=info["label"],
                value=val,
                server_value=sval,
                value_text=val_txt,
                note=f"{rtts} RTT, {ms_s}",
                tone="fast" if name == "pgdorm" else "peer",
            )
        )
    rows.sort(key=lambda r: r.value)
    n_bk = scale.get("stay_bookings", 400) // 2
    pg_row = next((r for r in rows if r.tone == "fast"), None)
    best_peer = next((r for r in rows if r.tone != "fast"), None)
    aria = (
        f"Deep 7-table stay graph total CPU instructions: pgdorm {pg_row.value_text}; "
        f"closest peer {best_peer.label} {best_peer.value_text}."
        if pg_row and best_peer
        else "Deep 7-table stay graph total CPU instructions across ORMs."
    )
    return render_single_chart(
        ChartSpec(
            aria_label=aria,
            title=f"9. Deep 7-Table Stay Graph ({n_bk:,} stays) — Total CPU: Client + PG",
            subtitle="pgdorm nested .into() + = ANY($1) (2 RTT) vs ORM eager-load graphs",
            footer="Zero Cartesian blowup; constant = ANY($1) shapes vs variable-length IN (...).",
            id_prefix="bench-deep-join-graph",
        ),
        rows,
    )


def render_extra_scenario_table(section: str, adapters: list[tuple[str, dict[str, Any]]]) -> str:
    if section == "deep_join_graph":
        return render_deep_join_table(adapters)
    if section in WORKFLOW_SCENARIO_KEYS:
        return render_workflow_table(section, adapters)
    if section in {"point_lookup", "identity_map_read"}:
        return render_tradeoff_table(section, adapters)
    raise KeyError(f"Unknown bench region section: {section!r}")


__all__ = (
    "EXTRA_SCENARIOS",
    "adapter_path_for",
    "deep_join_pills",
    "maybe_add_deep_join_chart",
    "render_deep_join_chart",
    "render_deep_join_table",
    "render_extra_scenario_table",
    "render_tradeoffs_tile",
)


def render_deep_join_table(adapters: list[tuple[str, dict[str, Any]]]) -> str:
    lines = [
        "| ORM | Instr (Client + PG) | Retained/stay | RTTs | SQL shapes | Server ms | ms (med) |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    ordered = sorted(adapters, key=lambda kv: instr_key(kv[1]["scenarios"]["deep_join_graph"]))
    for name, info in ordered:
        sc = info["scenarios"]["deep_join_graph"]
        w, mem, wire = sc["work"], sc["memory"], sc["wire"]
        shapes = int(sc.get("plan_hygiene", {}).get("select_sql_shapes", 0))
        bpr = mem.get("retained_bytes_per_row")
        bpr_s = fmt_bytes(bpr) if bpr is not None else "n/a"
        lbl = f"**{info['label']}**" if name == "pgdorm" else info["label"]
        lines.append(
            f"| {lbl} | {fmt_instr_cell(w)} | "
            f"{bpr_s} | {wire['rtts']} | {shapes} | "
            f"{fmt_server_ms(w)} | {fmt_ms(w['wall_ms_median'])} |"
        )
    return "\n".join(lines)
