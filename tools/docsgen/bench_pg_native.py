"""PostgreSQL-native expansion workloads (copy_ingest, get_or_create_batch, work_queue_claim,
nested_m2m_api, distinct_on_latest) metadata, tables, and chart helpers for docsgen.
"""

from pathlib import Path
from typing import Any

from docsgen.bench_charts import BarRow, ChartSpec, render_single_chart
from docsgen.bench_fmt import (
    fmt_bytes,
    fmt_instr_cell,
    fmt_ms,
    fmt_server_ms,
    instr_key,
    metric_parts,
)
from docsgen.bench_meta import BenchScenarioMeta
from docsgen.paths import DIAGRAMS_DIR

PG_NATIVE_SCENARIO_KEYS: frozenset[str] = frozenset(
    {
        "copy_ingest",
        "get_or_create_batch",
        "work_queue_claim",
        "nested_m2m_api",
        "distinct_on_latest",
    }
)

PG_NATIVE_SCENARIOS: tuple[BenchScenarioMeta, ...] = (
    BenchScenarioMeta(
        key="nested_m2m_api",
        slug="nested-m2m-api",
        number=7,
        title="M:N Junction & Nested Pydantic DTO",
        short_title="M:N Pydantic DTO",
        chart="bench-nested-m2m.svg",
        blurb=(
            "Hydrate 200 confirmed bookings across 6 tables including an M:N `through=` "
            "companion junction straight into nested Pydantic v2 DTOs in 1 RTT."
        ),
        methods=("load_nested_m2m_bookings",),
        pgdorm_helpers=("BookingM2mDetail", "LeadGuest", "_NESTED_M2M_STMT"),
        story_path="story/05_joins_and_folios.md",
        story_label="Chapter 5 · Group Bookings & Folios",
    ),
    BenchScenarioMeta(
        key="distinct_on_latest",
        slug="distinct-on-latest",
        number=8,
        title="Latest per Group (DISTINCT ON)",
        short_title="DISTINCT ON Latest",
        chart="bench-distinct-on.svg",
        blurb=(
            "Hydrate the latest tariff quote for each of 1,000 sites across 20,000 rows: "
            "4-line `Select.distinct()` (1 RTT) vs peer `DISTINCT ON` hydration."
        ),
        methods=("query_latest_tariffs",),
        pgdorm_helpers=("_LATEST_TARIFF_STMT",),
        story_path="story/05_joins_and_folios.md",
        story_label="Chapter 5 · Group Bookings & Folios",
    ),
    BenchScenarioMeta(
        key="copy_ingest",
        slug="copy-ingest",
        number=11,
        title="Native Binary COPY Ingest",
        short_title="Binary COPY",
        chart="bench-copy-ingest.svg",
        blurb=(
            "Stream 20,000 rows straight into PostgreSQL via 1-line `pool.copy_in()` binary "
            "COPY — beating Rust `SeaORM` and slashing server CPU 2.2\u00d7\u20134.4\u00d7."
        ),
        methods=("copy_ingest_events",),
        story_path="story/03_bulk_insert_and_upsert.md",
        story_label="Chapter 3 · The 01:00 Herd",
    ),
    BenchScenarioMeta(
        key="get_or_create_batch",
        slug="get-or-create-batch",
        number=13,
        title="PG 19 ON CONFLICT DO SELECT",
        short_title="ON CONFLICT DO SELECT",
        chart="bench-get-or-create.svg",
        blurb=(
            "Idempotently insert-or-fetch 500 SKUs (80% existing) with zero dead-tuple bloat: "
            "3-line PG 19 `on_conflict_do_select()` (1 RTT) vs insert + select (4\u20136 RTT)."
        ),
        methods=("get_or_create_feed_items",),
        story_path="story/03_bulk_insert_and_upsert.md",
        story_label="Chapter 3 · The 01:00 Herd",
    ),
    BenchScenarioMeta(
        key="work_queue_claim",
        slug="work-queue-claim",
        number=15,
        title="SKIP LOCKED Job Queue Claim",
        short_title="Job Queue Claim",
        chart="bench-work-queue.svg",
        blurb=(
            "Atomically claim 10 pending tasks via `WITH … FOR UPDATE SKIP LOCKED` + "
            "`UPDATE … RETURNING` in 1 single RTT vs 4\u20136 RTT transaction loops."
        ),
        methods=("claim_job_batch",),
        story_path="story/08_transactions_locks_queue.md",
        story_label="Chapter 8 · Transactions, Locks & Queue",
    ),
)

_CHART_META: dict[str, tuple[str, str, str, str]] = {
    "nested_m2m_api": (
        "bench-nested-m2m",
        "7. M:N Junction & Nested Pydantic DTO — Total CPU: Client + PG",
        "Select.include(..., through=).into(PydanticDTO) (1 RTT) vs ORM eager-load + Pydantic",
        "pgdorm hydrates nested Pydantic v2 DTOs including M:N junctions in 1 single RTT.",
    ),
    "distinct_on_latest": (
        "bench-distinct-on",
        "8. Latest per Group (DISTINCT ON, 1k of 20k) — Total CPU: Client + PG",
        "PostgreSQL SELECT DISTINCT ON (site_num) across all 7 ORMs (100% apples-to-apples)",
        "All 7 ORMs run native DISTINCT ON; pgdorm hydrates 1,000 slotted rows in 1 RTT.",
    ),
    "copy_ingest": (
        "bench-copy-ingest",
        "11. Native Binary COPY Ingest (20,000 rows) — Total CPU: Client + PG",
        "pool.copy_in() binary COPY protocol vs chunked multi-row INSERT",
        "Binary COPY bypasses SQL parsing on PostgreSQL and cuts Python peak heap 2.3x-6.2x.",
    ),
    "get_or_create_batch": (
        "bench-get-or-create",
        "13. PG 19 ON CONFLICT DO SELECT (500 rows, 80% overlap) — Total CPU",
        "PG 19 ON CONFLICT DO SELECT RETURNING (1 RTT) vs DO NOTHING + SELECT (4\u20136 RTT)",
        "Zero dead-tuple bloat (no dummy UPDATE) and 1 round trip on PostgreSQL 19.",
    ),
    "work_queue_claim": (
        "bench-work-queue",
        "15. SKIP LOCKED Job Queue Claim (batch 10) — Total CPU: Client + PG",
        "Writable CTE WITH … FOR UPDATE SKIP LOCKED + UPDATE RETURNING (1 RTT) vs 4\u20136 RTT",
        "Single-statement atomic claim with no client-side lock hold across round trips.",
    ),
}


def render_pg_native_table(key: str, adapters: list[tuple[str, dict[str, Any]]]) -> str:
    lines = [
        "| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    ordered = sorted(
        adapters,
        key=lambda kv: (
            int(kv[1]["scenarios"][key]["wire"]["rtts"]),
            instr_key(kv[1]["scenarios"][key]),
        ),
    )
    for name, info in ordered:
        sc = info["scenarios"][key]
        w, mem, wire = sc["work"], sc["memory"], sc["wire"]
        lbl = f"**{info['label']}**" if name == "pgdorm" else str(info["label"])
        wire_io = f"{fmt_bytes(wire['bytes_tx'])} / {fmt_bytes(wire['bytes_rx'])}"
        lines.append(
            f"| {lbl} | **{wire['rtts']}** | {fmt_instr_cell(w)} | "
            f"{fmt_bytes(mem['peak_py_bytes'])} | {fmt_server_ms(w)} | "
            f"{wire_io} | {fmt_ms(w['wall_ms_median'])} |"
        )
    return "\n".join(lines)


def maybe_add_pg_native_charts(
    out: dict[Path, str],
    adapters: list[tuple[str, dict[str, Any]]],
) -> None:
    for key, (prefix, title, subtitle, footer) in _CHART_META.items():
        if not any(key in info["scenarios"] for _, info in adapters):
            continue
        rows: list[BarRow] = []
        for name, info in adapters:
            sc = info["scenarios"].get(key)
            if sc is None:
                continue
            val, sval, val_txt = metric_parts(sc["work"])
            rtts = int(sc["wire"]["rtts"])
            ms_s = fmt_ms(float(sc["work"]["wall_ms_median"]))
            rows.append(
                BarRow(
                    label=str(info["label"]),
                    value=val,
                    server_value=sval,
                    value_text=val_txt,
                    note=f"{rtts} RTT, {ms_s}",
                    tone="fast" if name == "pgdorm" else "peer",
                )
            )
        rows.sort(key=lambda r: r.value)
        out[DIAGRAMS_DIR / f"{prefix}.svg"] = render_single_chart(
            ChartSpec(
                aria_label=f"{title} across {len(rows)} ORMs",
                title=title,
                subtitle=subtitle,
                footer=footer,
                id_prefix=prefix,
            ),
            rows,
        )
