"""Core workload (1-5) benchmark SVG chart builders and `chart_files` entrypoint."""

from pathlib import Path
from typing import Any

from docsgen.bench_chart_extended import (
    AdapterList,
    chart_arrow_polars,
    chart_nested_json,
    chart_reverse_etl,
    chart_rls_tenant,
    chart_staging_merge,
    first_by_tone,
    json_bar,
    rtt_aria,
)
from docsgen.bench_charts import (
    BarRow,
    ChartSpec,
    DualBarRow,
    render_dual_chart,
    render_single_chart,
)
from docsgen.bench_fmt import MULT, fmt_ms, load_results, metric_parts, ordered_adapters
from docsgen.paths import DIAGRAMS_DIR
lazy from docsgen.bench_stay import maybe_add_deep_join_chart


def _chart_pipeline_tx(loaded: dict[str, Any], adapters: AdapterList) -> str:
    rows: list[BarRow] = []
    for name, info in adapters:
        if (sc := info["scenarios"].get("pipeline_tx")) is None:
            continue
        best = sc.get("prepared_variant", sc) if name == "pgdorm" else sc
        rtts = int(best["wire"]["rtts"])
        _, _, instr_txt = metric_parts(best["work"])
        rows.append(
            BarRow(
                label=info["label"],
                value=float(rtts),
                value_text=f"{rtts} RTT{'s' if rtts != 1 else ''}",
                note=f"{instr_txt}, {fmt_ms(float(best['work']['wall_ms_median']))}",
                tone="fast" if name == "pgdorm" else "peer",
            )
        )
    rows.sort(key=lambda r: (r.value, 0 if r.tone == "fast" else 1, r.label))
    return render_single_chart(
        ChartSpec(
            aria_label=rtt_aria(
                "Multi-statement checkout wire RTTs", loaded, adapters, "pipeline_tx"
            ),
            title="1. Multi-Statement Transaction — Wire Round Trips (lower is better)",
            subtitle="BEGIN + INSERT booking + 3 INSERT charges + COMMIT",
            footer=(
                "Wire RTTs counted as true client/server network turnarounds. "
                f"Add RTTs {MULT} your DB ping for cloud latency."
            ),
            id_prefix="bench-pipeline-tx",
        ),
        rows,
    )


def _chart_bulk_insert(adapters: AdapterList, scale: dict[str, Any]) -> str:
    rows: list[BarRow] = []
    for name, info in adapters:
        if (sc := info["scenarios"].get("bulk_insert")) is None:
            continue
        val, sval, val_txt = metric_parts(sc["work"])
        ph = sc["plan_hygiene"]
        shapes = f"{ph['insert_sql_shapes']}/{ph['in_sql_shapes']} shapes"
        rows.append(
            BarRow(
                label=info["label"],
                value=val,
                server_value=sval,
                value_text=val_txt,
                note=f"{shapes}, {fmt_ms(float(sc['work']['wall_ms_median']))}",
                tone="pgdorm" if name == "pgdorm" else "peer",
            )
        )
    rows.sort(key=lambda r: r.value)
    pg_txt = next((r.value_text for r in rows if r.tone == "pgdorm"), "")
    peer_min = next((r.value_text for r in rows if r.tone != "pgdorm"), "")
    return render_single_chart(
        ChartSpec(
            aria_label=f"Bulk insert total CPU instructions: pgdorm {pg_txt}; best peer {peer_min}",
            title=(
                f"2. Bulk Insert ({scale['oltp_rows']:,} rows) "
                "— Total CPU Instructions: Client + PG Server"
            ),
            subtitle="Retired CPU instructions + distinct SQL shapes (5 batch / 5 IN sizes)",
            footer="pgdorm emits 1 UNNEST shape and 1 = ANY($1) shape regardless of batch size.",
            id_prefix="bench-bulk-insert",
        ),
        rows,
    )


def _chart_oltp_read(adapters: AdapterList, scale: dict[str, Any]) -> str:
    rows: list[DualBarRow] = []
    for name, info in adapters:
        if (sc := info["scenarios"].get("bulk_read_oltp")) is None:
            continue
        val, sval, val_txt = metric_parts(sc["work"])
        bpr = float(sc["memory"].get("retained_bytes_per_row") or 0.0)
        rows.append(
            DualBarRow(
                label=info["label"],
                left_value=val,
                left_server_value=sval,
                left_text=val_txt,
                right_value=bpr,
                right_text=f"{bpr:.0f} B/row",
                tone="pgdorm" if name == "pgdorm" else "peer",
            )
        )
    rows.sort(key=lambda r: r.left_value)
    pg_rd = next((r for r in rows if r.tone == "pgdorm"), None)
    peer = next((r for r in rows if r.tone != "pgdorm"), None)
    aria = (
        f"Bulk OLTP read: pgdorm {pg_rd.left_text} and {pg_rd.right_text}; "
        f"fastest peer {peer.label} {peer.left_text}"
        if pg_rd and peer
        else "Bulk OLTP model hydration CPU instructions and retained memory per row"
    )
    return render_dual_chart(
        ChartSpec(
            aria_label=aria,
            title=(
                f"3. Bulk OLTP Read ({scale['oltp_rows']:,} rows) "
                "— Total CPU & Retained Memory (lower is better)"
            ),
            subtitle="Full typed ORM hydration; CPU and tracemalloc measured in separate passes",
            footer=(
                "pgdorm hydrates Rust binary PG v3 tuples straight into __slots__ (no __dict__)."
            ),
            id_prefix="bench-oltp-read",
        ),
        rows,
        left_heading="Total CPU (Client + PG)",
        right_heading="Retained Python heap (B/row)",
    )


def _chart_api_json(adapters: AdapterList, scale: dict[str, Any]) -> str:
    rows: list[BarRow] = []
    for name, info in adapters:
        if (sc := info["scenarios"].get("api_json")) is None:
            continue
        label = "pgdorm (pool.json)" if name == "pgdorm" else info["label"]
        rows.append(json_bar(label, sc, "fast" if name == "pgdorm" else "peer"))
        if name == "pgdorm" and "server_json_variant" in sc:
            rows.append(json_bar("pgdorm (server JSON)", sc["server_json_variant"], "fast"))
        if name == "pgdorm" and "pydantic_variant" in sc:
            rows.append(json_bar("pgdorm (OLTP+Pyd)", sc["pydantic_variant"], "pgdorm"))
    rows.sort(key=lambda r: r.value)
    pg_js, peer = first_by_tone(rows, "fast"), first_by_tone(rows, "peer")
    aria = (
        f"API JSON endpoint total CPU instructions: pgdorm {pg_js.value_text}; "
        f"best peer {peer.label} {peer.value_text}"
        if pg_js and peer
        else "API JSON serialization total CPU instructions across Python ORMs"
    )
    return render_single_chart(
        ChartSpec(
            aria_label=aria,
            title=(
                f"4. API JSON Endpoint ({scale['json_rows']:,} rows) "
                "— Total CPU Instructions: Client + PG Server"
            ),
            subtitle="Query to UTF-8 JSON bytes: Rust client, PG server JSON, and OLTP+Pydantic",
            footer="Peer ORMs use their fastest idiomatic ORM path (zero raw SQL strings).",
            id_prefix="bench-api-json",
        ),
        rows,
    )


def _chart_split_load(adapters: AdapterList, scale: dict[str, Any]) -> str:
    rows: list[BarRow] = []
    for name, info in adapters:
        if (sc := info["scenarios"].get("split_load")) is None:
            continue
        val, sval, val_txt = metric_parts(sc["work"])
        rtts = int(sc["wire"]["rtts"])
        rows.append(
            BarRow(
                label=info["label"],
                value=val,
                server_value=sval,
                value_text=val_txt,
                note=f"{rtts} RTT, {fmt_ms(float(sc['work']['wall_ms_median']))}",
                tone="pgdorm" if name == "pgdorm" else "peer",
            )
        )
    rows.sort(key=lambda r: r.value)
    n_parents = scale["split_parents"]
    n_children = n_parents * scale["split_children_per_parent"]
    pg_sp, peer = first_by_tone(rows, "pgdorm"), first_by_tone(rows, "peer")
    aria = (
        f"Parent-child graph load: pgdorm {pg_sp.value_text}; "
        f"best peer {peer.label} {peer.value_text}"
        if pg_sp and peer
        else "Parent-child graph loading CPU instructions and wire RTTs across Python ORMs"
    )
    return render_single_chart(
        ChartSpec(
            aria_label=aria,
            title=(
                f"5. Parent + Children ({n_parents} + {n_children:,} rows) "
                "— Total CPU: Client + PG Server"
            ),
            subtitle="pgdorm split_load() (= ANY($1)) vs selectinload / prefetch_related",
            footer="RTT differences come from session BEGIN/ROLLBACK and asyncpg pool RESET ALL.",
            id_prefix="bench-split-load",
        ),
        rows,
    )


def chart_files(data: dict[str, Any] | None = None) -> dict[Path, str]:
    """Build all tailored benchmark SVG charts keyed by destination path."""
    loaded = load_results() if data is None else data
    if loaded is None:
        return {}
    adapters = ordered_adapters(loaded)
    scale = loaded["scale"]
    out: dict[Path, str] = {
        DIAGRAMS_DIR / "bench-pipeline-tx.svg": _chart_pipeline_tx(loaded, adapters),
        DIAGRAMS_DIR / "bench-bulk-insert.svg": _chart_bulk_insert(adapters, scale),
        DIAGRAMS_DIR / "bench-oltp-read.svg": _chart_oltp_read(adapters, scale),
        DIAGRAMS_DIR / "bench-api-json.svg": _chart_api_json(adapters, scale),
        DIAGRAMS_DIR / "bench-split-load.svg": _chart_split_load(adapters, scale),
        DIAGRAMS_DIR / "bench-arrow-polars.svg": chart_arrow_polars(adapters, scale),
        DIAGRAMS_DIR / "bench-staging-merge.svg": chart_staging_merge(adapters, scale),
    }
    if any("rls_tenant_query" in info["scenarios"] for _, info in adapters):
        out[DIAGRAMS_DIR / "bench-rls-tenant.svg"] = chart_rls_tenant(loaded, adapters)
    if any("nested_json_api" in info["scenarios"] for _, info in adapters):
        out[DIAGRAMS_DIR / "bench-nested-json.svg"] = chart_nested_json(adapters, scale)
    if any("reverse_etl_duckdb" in info["scenarios"] for _, info in adapters):
        out[DIAGRAMS_DIR / "bench-reverse-etl.svg"] = chart_reverse_etl(adapters, scale)

    maybe_add_deep_join_chart(out, adapters, scale)
    return out
