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
        "bulk_update",
        "keyset_pagination",
        "copy_ingest",
        "get_or_create_batch",
        "rich_types_codec",
        "work_queue_claim",
        "nested_m2m_api",
        "distinct_on_latest",
    }
)

PG_NATIVE_SCENARIOS: tuple[BenchScenarioMeta, ...] = (
    BenchScenarioMeta(
        key="bulk_update",
        slug="bulk-update",
        number=3,
        title="Bulk Update (UNNEST)",
        short_title="Bulk Update",
        chart="bench-bulk-update.svg",
        blurb=(
            "Update 2,000 existing rows by PK in 1 constant-shape "
            "`UPDATE … FROM UNNEST` statement (`pgd.update_many`) vs SA Core `UNNEST` "
            "and 3\u20136 RTT executemany/bulk_update peers."
        ),
        methods=("bulk_update_feed_items",),
        story_path="story/03_bulk_insert_and_upsert.md",
        story_label="Chapter 3 · The 01:00 Herd",
    ),
    BenchScenarioMeta(
        key="keyset_pagination",
        slug="keyset-pagination",
        number=6,
        title="Keyset Pagination",
        short_title="Keyset Pagination",
        chart="bench-keyset-pagination.svg",
        blurb=(
            "Walk 10 pages of 50 rows with composite `(recorded_at DESC, door_event_id DESC)` "
            "keyset cursors (`Select.seek_after` + `pgd.prepare()`) vs peer tuple/OR filters."
        ),
        methods=("keyset_paginate_events",),
        pgdorm_extra_methods=("keyset_paginate_events_prepared",),
        pgdorm_helpers=("_prep_keyset_pair",),
        story_path="story/09_keyset_pagination_plans.md",
        story_label="Chapter 9 · The Endless Guest List",
    ),
    BenchScenarioMeta(
        key="nested_m2m_api",
        slug="nested-m2m-api",
        number=8,
        title="M:N Junction & Nested Pydantic DTO",
        short_title="M:N Pydantic DTO",
        chart="bench-nested-m2m.svg",
        blurb=(
            "Hydrate 200 confirmed bookings across 6 tables including an M:N `through=` "
            "companion junction straight into nested Pydantic v2 DTOs in 1 RTT."
        ),
        methods=("load_nested_m2m_bookings",),
        pgdorm_helpers=("BookingM2mDetail", "LeadGuest", "_PREP_NESTED_M2M"),
        story_path="story/05_joins_and_folios.md",
        story_label="Chapter 5 · Group Bookings & Folios",
    ),
    BenchScenarioMeta(
        key="distinct_on_latest",
        slug="distinct-on-latest",
        number=9,
        title="Latest per Group (DISTINCT ON)",
        short_title="DISTINCT ON Latest",
        chart="bench-distinct-on.svg",
        blurb=(
            "Hydrate the latest tariff quote for each of 1,000 sites across 20,000 rows: "
            "4-line `Select.distinct()` (1 RTT) vs peer `DISTINCT ON` hydration."
        ),
        methods=("query_latest_tariffs",),
        pgdorm_helpers=("_PREP_LATEST_TARIFF",),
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
            "COPY — cutting total CPU 1.5\u00d7 and wall time ~1.8\u00d7 even vs 1-RTT `UNNEST` "
            "INSERT peers."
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
            "3-line PG 19 `on_conflict_do_select()` (1 RTT) vs 1-RTT `DO NOTHING` CTEs "
            "and 4\u20135 RTT insert+select peers."
        ),
        methods=("get_or_create_feed_items",),
        story_path="story/03_bulk_insert_and_upsert.md",
        story_label="Chapter 3 · The 01:00 Herd",
    ),
    BenchScenarioMeta(
        key="rich_types_codec",
        slug="rich-types-codec",
        number=15,
        title="Rich PostgreSQL Types Codec",
        short_title="Rich Types Codec",
        chart="bench-rich-types.svg",
        blurb=(
            "Round-trip 1,000 rows of `UUID`, `TEXT[]` arrays, `TIMESTAMPTZ`, and typed "
            "Pydantic `JSONB` payloads via binary COPY + slotted binary decoding."
        ),
        methods=("rich_types_roundtrip",),
        pgdorm_helpers=("AuditEnvelope",),
        story_path="story/04_column_types_and_ddl.md",
        story_label="Chapter 4 · A Mammoth at the Kiosk",
    ),
    BenchScenarioMeta(
        key="work_queue_claim",
        slug="work-queue-claim",
        number=16,
        title="SKIP LOCKED Job Queue Claim",
        short_title="Job Queue Claim",
        chart="bench-work-queue.svg",
        blurb=(
            "Atomically claim 10 pending tasks via `WITH … FOR UPDATE SKIP LOCKED` + "
            "`UPDATE … RETURNING` in 1 single RTT vs 1-RTT SA Core CTEs and 4\u20135 RTT "
            "transaction loops."
        ),
        methods=("claim_job_batch",),
        story_path="story/08_transactions_locks_queue.md",
        story_label="Chapter 8 · Transactions, Locks & Queue",
    ),
)

_CHART_META: dict[str, tuple[str, str, str, str]] = {
    "bulk_update": (
        "bench-bulk-update",
        "3. Bulk Update (2,000 rows) — Total CPU: Client + PG",
        (
            "1-RTT UPDATE ... FROM UNNEST (pgd.update_many) vs SA Core UNNEST "
            "and executemany/bulk_update"
        ),
        "Constant O(1) UNNEST UPDATE shape with zero per-row statement framing.",
    ),
    "keyset_pagination": (
        "bench-keyset-pagination",
        "6. Keyset Pagination (10 pages x 50 rows) — Total CPU: Client + PG",
        "Composite (recorded_at DESC, door_event_id DESC) cursor seek_after + pgd.prepare()",
        "Row-value index seek (recorded_at, door_event_id) < ($1, $2) with 1 RTT per page.",
    ),
    "nested_m2m_api": (
        "bench-nested-m2m",
        "8. M:N Junction & Nested Pydantic DTO — Total CPU: Client + PG",
        "Binary array_agg (1 RTT) vs SA Core json_agg CTEs (1 RTT) and ORM eager loaders",
        (
            "pgdorm hydrates nested Pydantic v2 DTOs including M:N junctions via binary "
            "array_agg in 1 RTT."
        ),
    ),
    "distinct_on_latest": (
        "bench-distinct-on",
        "9. Latest per Group (DISTINCT ON, 1k of 20k) — Total CPU: Client + PG",
        "PostgreSQL SELECT DISTINCT ON (site_num) across all 7 Python ORMs (100% apples-to-apples)",
        "All 7 Python ORMs run native DISTINCT ON; pgdorm hydrates 1,000 slotted rows in 1 RTT.",
    ),
    "copy_ingest": (
        "bench-copy-ingest",
        "11. Native Binary COPY Ingest (20,000 rows) — Total CPU: Client + PG",
        "pool.copy_in() binary COPY vs 1-RTT UNNEST INSERT and chunked multi-row INSERT",
        "Binary COPY bypasses SQL parsing and UNNEST projection on PostgreSQL (~1.5x less CPU).",
    ),
    "get_or_create_batch": (
        "bench-get-or-create",
        "13. PG 19 ON CONFLICT DO SELECT (500 rows, 80% overlap) — Total CPU",
        "PG 19 ON CONFLICT DO SELECT (1 RTT) vs 1-RTT DO NOTHING CTEs and 4\u20135 RTT loops",
        (
            "Zero dead-tuple bloat and concurrency-safe under READ COMMITTED in 1 RTT "
            "on PostgreSQL 19."
        ),
    ),
    "rich_types_codec": (
        "bench-rich-types",
        "15. Rich PG Types Codec (1,000 UUID + TEXT[] + JSONB) — Total CPU",
        "Binary COPY + slotted binary decoding + Pydantic JSONB validation",
        "Exercises native UUID, TEXT[] array, TIMESTAMPTZ, and Pydantic JSONB codecs end-to-end.",
    ),
    "work_queue_claim": (
        "bench-work-queue",
        "16. SKIP LOCKED Job Queue Claim (batch 10) — Total CPU: Client + PG",
        (
            "Writable CTE WITH … FOR UPDATE SKIP LOCKED + UPDATE RETURNING (1 RTT) "
            "vs 1\u20135 RTT peers"
        ),
        "Single-statement atomic claim with no client-side lock hold across round trips.",
    ),
}


def _select_sc(key: str, name: str, sc: dict[str, Any]) -> dict[str, Any]:
    if key == "keyset_pagination" and name == "pgdorm" and "prepared_variant" in sc:
        pv = dict(sc["prepared_variant"])
        pv.setdefault("memory", sc.get("memory", {}))
        return pv
    return sc


def render_pg_native_table(key: str, adapters: list[tuple[str, dict[str, Any]]]) -> str:
    lines = [
        "| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    rows = [(name, info, _select_sc(key, name, info["scenarios"][key])) for name, info in adapters]
    rows.sort(key=lambda r: (int(r[2]["wire"]["rtts"]), instr_key(r[2])))
    for name, info, sc in rows:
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
            raw_sc = info["scenarios"].get(key)
            if raw_sc is None:
                continue
            sc = _select_sc(key, name, raw_sc)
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
