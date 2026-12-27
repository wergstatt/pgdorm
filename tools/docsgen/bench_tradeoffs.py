"""Workload 4 (point_lookup trade-off) chart, table, and pill helpers."""

from pathlib import Path
from typing import Any

from docsgen.bench import (
    BarRow,
    ChartSpec,
    fmt_instr_cell,
    fmt_ms,
    fmt_server_ms,
    instr_key,
    metric_parts,
    ratio,
    render_single_chart,
)
from docsgen.bench_meta import BenchScenarioMeta
from docsgen.paths import DIAGRAMS_DIR

TRADEOFF_SCENARIOS: tuple[BenchScenarioMeta, ...] = (
    BenchScenarioMeta(
        key="point_lookup",
        slug="point-lookup",
        number=4,
        title="Single-Row Point Lookup",
        short_title="Point Lookup",
        chart="bench-point-lookup.svg",
        blurb=(
            "1 single-row PK lookup: compares `pgd.prepare()` (1 RTT, ahead of Rust `SeaORM`, "
            "`Oxyde`, `SQLAlchemy 2`, and `SQLModel` at 1 ms/RTT) and fresh ad-hoc AST "
            "compilation against lightweight peers."
        ),
        methods=("point_lookup_guests",),
        pgdorm_extra_methods=("point_lookup_guests_prepared",),
        pgdorm_helpers=("_PREP_GUEST",),
        story_path="story/10_pipelining_prepared_stream.md",
        story_label="Chapter 10 · Harbour Wi-Fi",
    ),
)


def tradeoff_pills(
    key: str, pg_sc: dict[str, Any], peers: list[dict[str, Any]]
) -> list[tuple[str, str]]:
    del key
    best_cpu = min(instr_key(p) for p in peers)
    pg_cpu = instr_key(pg_sc)
    pills: list[tuple[str, str]] = []
    if pg_cpu > best_cpu:
        pills.append((f"Best peer {ratio(pg_cpu, best_cpu)} less CPU (ad-hoc)", "warn"))
    else:
        pills.append((f"{ratio(best_cpu, pg_cpu)} fewer CPU instr", "ok"))
    prep = pg_sc.get("prepared_variant")
    if prep:
        prep_cpu = instr_key(prep)
        pills.append((f"pgd.prepare(): {ratio(pg_cpu, prep_cpu)} less CPU", "primary"))
    return pills


def render_point_lookup_chart(
    adapters: list[tuple[str, dict[str, Any]]],
    scale: dict[str, Any],
) -> str:
    rows: list[BarRow] = []
    for name, info in adapters:
        sc = info["scenarios"].get("point_lookup")
        if sc is None:
            continue
        val, sval, val_txt = metric_parts(sc["work"])
        rtts = int(sc["wire"]["rtts"])
        ms_s = fmt_ms(float(sc["work"]["wall_ms_median"]))
        rows.append(
            BarRow(
                label=f"{info['label']} (ad-hoc)" if name == "pgdorm" else info["label"],
                value=val,
                server_value=sval,
                value_text=val_txt,
                note=f"{rtts} RTT, {ms_s}",
                tone="pgdorm" if name == "pgdorm" else "peer",
            )
        )
        prep = sc.get("prepared_variant")
        if name == "pgdorm" and prep:
            pval, psval, ptxt = metric_parts(prep["work"])
            prtts = int(prep["wire"]["rtts"])
            pms = fmt_ms(float(prep["work"]["wall_ms_median"]))
            rows.append(
                BarRow(
                    label="pgdorm (pgd.prepare())",
                    value=pval,
                    server_value=psval,
                    value_text=ptxt,
                    note=f"{prtts} RTT, {pms}",
                    tone="fast",
                )
            )
    rows.sort(key=lambda r: r.value)
    n = int(scale.get("point_lookup_count", 50))
    return render_single_chart(
        ChartSpec(
            aria_label="Single-row ad-hoc point lookups total CPU instructions across ORMs.",
            title=f"10. Single-Row Ad-Hoc Point Lookups ({n} PKs) — Total CPU: Client + PG",
            subtitle=(
                "Fresh un-prepared query per row: per-call AST compilation vs lightweight peers"
            ),
            footer=(
                "Honest trade-off: ad-hoc pgdorm compiles AST each call; pgd.prepare() removes it."
            ),
            id_prefix="bench-point-lookup",
        ),
        rows,
    )


def render_tradeoff_table(key: str, adapters: list[tuple[str, dict[str, Any]]]) -> str:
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
        best = sc.get("prepared_variant", sc) if key == "point_lookup" and name == "pgdorm" else sc
        rows.append((instr_key(best), lbl, best["work"], best["wire"]))
    rows.sort(key=lambda r: r[0])
    for _, lbl, w, wire in rows:
        lines.append(
            f"| {lbl} | {fmt_instr_cell(w)} | {wire['rtts']} | "
            f"{fmt_server_ms(w)} | {fmt_ms(w['wall_ms_median'])} |"
        )
    return "\n".join(lines)


def maybe_add_tradeoff_charts(
    out: dict[Path, str],
    adapters: list[tuple[str, dict[str, Any]]],
    scale: dict[str, Any],
) -> None:
    if any("point_lookup" in info["scenarios"] for _, info in adapters):
        out[DIAGRAMS_DIR / "bench-point-lookup.svg"] = render_point_lookup_chart(adapters, scale)
