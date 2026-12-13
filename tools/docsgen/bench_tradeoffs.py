"""Workloads 12 & 13 (honest everyday trade-offs) charts, tables, and mosaic tile helpers."""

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
from docsgen.paths import DIAGRAMS_DIR, DOCS_DIR, rel_link

TRADEOFF_SCENARIOS: tuple[BenchScenarioMeta, ...] = (
    BenchScenarioMeta(
        key="point_lookup",
        slug="point-lookup",
        number=12,
        title="Single-Row Ad-Hoc Point Lookup",
        short_title="Point Lookup",
        chart="bench-point-lookup.svg",
        blurb=(
            "1 single-row PK lookup with a fresh ad-hoc query (no `pg.prepare()`): "
            "measures per-call AST compilation cost vs lightweight peers."
        ),
        methods=("point_lookup_guests",),
        pgdorm_extra_methods=("point_lookup_guests_prepared",),
        pgdorm_helpers=("_PREP_STAY_GUEST",),
        story_path="story/10_pipelining_prepared_stream.md",
        story_label="Chapter 10 · Harbour Wi-Fi",
    ),
    BenchScenarioMeta(
        key="identity_map_read",
        slug="identity-map-read",
        number=13,
        title="Repeated-PK Service Lookups",
        short_title="Identity Map Reads",
        chart="bench-identity-map.svg",
        blurb=(
            "3 layered service helpers fetching the same 30 PKs in one transaction: "
            "stateless `pgdorm` (90 DB reads) vs Identity Map ORMs (30 DB reads + RAM cache)."
        ),
        methods=("repeated_pk_service_reads",),
        story_path="story/field_notes_uow_and_identity_map.md",
        story_label="Field Note 1 · Unit of Work & Identity Map",
    ),
)


def tradeoff_pills(
    key: str, pg_sc: dict[str, Any], peers: list[dict[str, Any]]
) -> list[tuple[str, str]]:
    best_cpu = min(instr_key(p) for p in peers)
    pg_cpu = instr_key(pg_sc)
    pg_rtt = int(pg_sc["wire"]["rtts"])
    if key == "point_lookup":
        pills: list[tuple[str, str]] = []
        if pg_cpu > best_cpu:
            pills.append((f"Best peer {ratio(pg_cpu, best_cpu)} less CPU (ad-hoc)", "warn"))
        else:
            pills.append((f"{ratio(best_cpu, pg_cpu)} fewer CPU instr", "ok"))
        prep = pg_sc.get("prepared_variant")
        if prep:
            prep_cpu = instr_key(prep)
            pills.append((f"pg.prepare(): {ratio(pg_cpu, prep_cpu)} less CPU", "primary"))
        return pills

    best_rtt = min(int(p["wire"]["rtts"]) for p in peers)
    pills = [(f"Identity Map: {best_rtt} vs {pg_rtt} RTTs", "warn")]
    if pg_cpu > best_cpu:
        pills.append((f"Best peer {ratio(pg_cpu, best_cpu)} less CPU", "warn"))
    else:
        pills.append((f"{ratio(best_cpu, pg_cpu)} fewer CPU instr", "ok"))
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
                    label="pgdorm (pg.prepare())",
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
            title=f"12. Single-Row Ad-Hoc Point Lookups ({n} PKs) — Total CPU: Client + PG",
            subtitle=(
                "Fresh un-prepared query per row: per-call AST compilation vs lightweight peers"
            ),
            footer=(
                "Honest trade-off: ad-hoc pgdorm compiles AST each call; pg.prepare() removes it."
            ),
            id_prefix="bench-point-lookup",
        ),
        rows,
    )


def render_identity_map_chart(
    adapters: list[tuple[str, dict[str, Any]]],
    scale: dict[str, Any],
) -> str:
    rows: list[BarRow] = []
    for name, info in adapters:
        sc = info["scenarios"].get("identity_map_read")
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
                tone="pgdorm" if name == "pgdorm" else "peer",
            )
        )
    rows.sort(key=lambda r: r.value)
    n = int(scale.get("identity_map_ids", 30))
    return render_single_chart(
        ChartSpec(
            aria_label="Repeated-PK service lookups total CPU instructions across ORMs.",
            title=f"13. Repeated-PK Service Lookups (3x {n} PKs) — Total CPU: Client + PG",
            subtitle=(
                "Identity Map ORMs cache passes 2-3 in RAM; stateless ORMs re-query PostgreSQL"
            ),
            footer=(
                "Honest trade-off: pgdorm has no Identity Map; "
                "pass loaded rows or batch with in_any."
            ),
            id_prefix="bench-identity-map",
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
    if any("identity_map_read" in info["scenarios"] for _, info in adapters):
        out[DIAGRAMS_DIR / "bench-identity-map.svg"] = render_identity_map_chart(adapters, scale)


def render_tradeoffs_tile(src: Path) -> str:
    detail_href = rel_link(src, DOCS_DIR / "benchmarks" / "trade-offs.md")
    return "\n".join(
        [
            '<article class="dorm-tile dorm-tile--warn dorm-tile--summary" markdown="1">',
            '<div class="dorm-tile__kicker">Honest Trade-Offs · Architecture Summary</div>',
            "",
            f"### [Where pgdorm Does Not Win]({detail_href}){{ .dorm-tile__link }}",
            "",
            '<div class="dorm-tile__pills">'
            '<span class="dorm-pill dorm-pill--warn">4 deliberate trade-offs</span>'
            "</div>",
            "",
            '<ul class="dorm-tile__list">',
            "<li><strong>No Identity Map:</strong> repeated PK reads in one tx hit PG; "
            "pass loaded rows or batch with <code>in_any()</code>.</li>",
            "<li><strong>Ad-hoc single-row AST cost:</strong> fresh single-row builders pay "
            "compilation overhead; use <code>pg.prepare()</code> on hot paths.</li>",
            "<li><strong>Native Rust / Arrow buffers:</strong> zero-copy buffers live outside "
            "Python <code>tracemalloc</code> heap metrics.</li>",
            "<li><strong>Server-side JSONB work:</strong> <code>Select.include()</code> lateral "
            "aggregation moves nested JSON assembly onto PostgreSQL.</li>",
            "</ul>",
            "",
            '<div class="dorm-tile__cta" aria-hidden="true">'
            "Read all honest trade-offs &amp; remedies →"
            "</div>",
            "</article>",
        ]
    )
