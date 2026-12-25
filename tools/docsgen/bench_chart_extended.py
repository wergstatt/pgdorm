"""Extended workload (6-10) benchmark SVG chart builders."""

from typing import Any

from docsgen.bench_charts import (
    BarRow,
    ChartSpec,
    DualBarRow,
    render_dual_chart,
    render_single_chart,
)
from docsgen.bench_fmt import fmt_bytes, fmt_ms, metric_parts, peer_range

type AdapterList = list[tuple[str, dict[str, Any]]]


def first_by_tone(rows: list[BarRow], tone: str) -> BarRow | None:
    return next((r for r in rows if r.tone == tone), None)


def rtt_aria(prefix: str, loaded: dict[str, Any], adapters: AdapterList, scenario: str) -> str:
    pg_r = int(loaded["adapters"]["pgdorm"]["scenarios"][scenario]["wire"]["rtts"])
    peer_rs = [
        int(info["scenarios"][scenario]["wire"]["rtts"])
        for k, info in adapters
        if k != "pgdorm" and scenario in info["scenarios"]
    ]
    if peer_rs:
        return f"{prefix}: pgdorm {pg_r} RTT; peers {peer_range(peer_rs)} RTTs"
    return f"{prefix}: pgdorm {pg_r} RTT"


def json_bar(label: str, sc: dict[str, Any], tone: str) -> BarRow:
    val, sval, val_txt = metric_parts(sc["work"])
    peak_s = fmt_bytes(sc["memory"]["peak_py_bytes"])
    ms_s = fmt_ms(float(sc["work"]["wall_ms_median"]))
    return BarRow(
        label=label,
        value=val,
        server_value=sval,
        value_text=val_txt,
        note=f"{peak_s}, {ms_s}",
        tone=tone,
    )


def chart_arrow_polars(adapters: AdapterList, scale: dict[str, Any]) -> str:
    rows: list[DualBarRow] = []
    for name, info in adapters:
        if (sc := info["scenarios"].get("arrow_polars")) is None:
            continue
        ev, esv, etxt = metric_parts(sc["export"]["work"])
        iv, isv, itxt = metric_parts(sc["ingest"]["work"])
        rows.append(
            DualBarRow(
                label=info["label"],
                left_value=ev,
                left_server_value=esv,
                left_text=etxt,
                right_value=iv,
                right_server_value=isv,
                right_text=itxt,
                tone="fast" if name == "pgdorm" else "peer",
            )
        )
    rows.sort(key=lambda r: r.left_value)
    pg_ar = next((r for r in rows if r.tone == "fast"), None)
    peer = next((r for r in rows if r.tone != "fast"), None)
    aria = (
        f"PostgreSQL and Polars bridge: pgdorm export {pg_ar.left_text} / "
        f"ingest {pg_ar.right_text}; fastest export peer {peer.label} {peer.left_text}"
        if pg_ar and peer
        else "PostgreSQL to Polars export and ingest CPU instructions across Python ORMs"
    )
    return render_dual_chart(
        ChartSpec(
            aria_label=aria,
            title=(
                f"6. PostgreSQL \u2194 Polars ({scale['arrow_rows']:,} rows) "
                "— Total CPU: Client + PG Server"
            ),
            subtitle="pgdorm Rust COPY BINARY + Arrow C Stream vs ORM row/dict bridges",
            footer="pgdorm decodes/encodes binary COPY in Rust with zero Python row objects.",
            id_prefix="bench-arrow-polars",
        ),
        rows,
        left_heading="PG \u2192 Polars export",
        right_heading="Polars \u2192 PG ingest",
    )


def chart_staging_merge(adapters: AdapterList, scale: dict[str, Any]) -> str:
    rows: list[BarRow] = []
    for name, info in adapters:
        if (sc := info["scenarios"].get("staging_merge")) is None:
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
                tone="fast" if name == "pgdorm" else "peer",
            )
        )
    rows.sort(key=lambda r: r.value)
    n_feed = scale["merge_updates"] + scale["merge_inserts"]
    pg_mg, peer = first_by_tone(rows, "fast"), first_by_tone(rows, "peer")
    aria = (
        f"Nightly feed merge: pgdorm {pg_mg.value_text} ({pg_mg.note}); "
        f"best peer {peer.label} {peer.value_text}"
        if pg_mg and peer
        else "Nightly feed sync and delta reporting CPU instructions and wire RTTs"
    )
    return render_single_chart(
        ChartSpec(
            aria_label=aria,
            title=f"6. Nightly Feed Merge ({n_feed:,} rows) — Total CPU: Client + PG Server",
            subtitle="Sync updates + inserts and return (action, sku, old, new) audit deltas",
            footer=(
                "pgdorm fuses temp staging + UNNEST + INDEX + MERGE ... RETURNING OLD/NEW in 1 RTT."
            ),
            id_prefix="bench-staging-merge",
        ),
        rows,
    )


def chart_rls_tenant(loaded: dict[str, Any], adapters: AdapterList) -> str:
    rows: list[BarRow] = []
    for name, info in adapters:
        if (sc := info["scenarios"].get("rls_tenant_query")) is None:
            continue
        rtts = int(sc["wire"]["rtts"])
        _, _, instr_txt = metric_parts(sc["work"])
        rows.append(
            BarRow(
                label=info["label"],
                value=float(rtts),
                value_text=f"{rtts} RTT{'s' if rtts != 1 else ''}",
                note=f"{instr_txt}, {fmt_ms(float(sc['work']['wall_ms_median']))}",
                tone="fast" if name == "pgdorm" else "peer",
            )
        )
    rows.sort(key=lambda r: (r.value, r.label))
    return render_single_chart(
        ChartSpec(
            aria_label=rtt_aria(
                "Multi-tenant RLS request wire RTTs", loaded, adapters, "rls_tenant_query"
            ),
            title="7. Multi-Tenant RLS Request — Wire Round Trips (lower is better)",
            subtitle="BEGIN + set_config(role, tenant) + RLS SELECT + UPDATE RETURNING + COMMIT",
            footer="pgdorm fuses transaction-scoped local_settings + pipeline + COMMIT into 1 RTT.",
            id_prefix="bench-rls-tenant",
        ),
        rows,
    )


def chart_nested_json(adapters: AdapterList, scale: dict[str, Any]) -> str:
    rows: list[BarRow] = []
    for name, info in adapters:
        if (sc := info["scenarios"].get("nested_json_api")) is None:
            continue
        val, sval, val_txt = metric_parts(sc["work"])
        rows.append(
            BarRow(
                label=info["label"],
                value=val,
                server_value=sval,
                value_text=val_txt,
                note=f"{int(sc['wire']['rtts'])} RTT, {fmt_bytes(sc['memory']['peak_py_bytes'])}",
                tone="fast" if name == "pgdorm" else "peer",
            )
        )
    rows.sort(key=lambda r: r.value)
    n_parents = scale["split_parents"]
    n_children = n_parents * scale["split_children_per_parent"]
    pg_nj, peer = first_by_tone(rows, "fast"), first_by_tone(rows, "peer")
    aria = (
        f"Nested parent-child JSON API total CPU instructions: pgdorm {pg_nj.value_text}; "
        f"best peer {peer.label} {peer.value_text}"
        if pg_nj and peer
        else "Nested parent-child JSON API CPU instructions across Python ORMs"
    )
    return render_single_chart(
        ChartSpec(
            aria_label=aria,
            title=(
                f"8. Nested JSON API ({n_parents} + {n_children:,} rows) "
                "— Total CPU: Client + PG Server"
            ),
            subtitle=(
                "pgdorm columnar Select.include().into() + pool.json() (1 RTT) "
                "vs ORM prefetch + JSON"
            ),
            footer=(
                "pgdorm fetches columnar binary arrays in 1 RTT and streams nested JSON from Rust."
            ),
            id_prefix="bench-nested-json",
        ),
        rows,
    )


def chart_reverse_etl(adapters: AdapterList, scale: dict[str, Any]) -> str:
    rows: list[BarRow] = []
    for name, info in adapters:
        if (sc := info["scenarios"].get("reverse_etl_duckdb")) is None:
            continue
        rows.append(json_bar(info["label"], sc, "fast" if name == "pgdorm" else "peer"))
    rows.sort(key=lambda r: r.value)
    n_ev = scale.get("reverse_etl_events", 20_000)
    n_bk = scale.get("reverse_etl_buckets_per_cat", 25) * 8
    pg_re, peer = first_by_tone(rows, "fast"), first_by_tone(rows, "peer")
    aria = (
        f"DuckDB Reverse ETL total CPU instructions: pgdorm {pg_re.value_text}; "
        f"best peer {peer.label} {peer.value_text}"
        if pg_re and peer
        else "PostgreSQL to DuckDB analytics and Reverse ETL write-back CPU instructions"
    )
    return render_single_chart(
        ChartSpec(
            aria_label=aria,
            title=(
                f"10. Reverse ETL via DuckDB ({n_ev:,} \u2192 {n_bk} rows) — Total CPU: Client + PG"
            ),
            subtitle="Extract PG \u2192 DuckDB GROUP BY \u2192 upsert curated table back to PG",
            footer="pgdorm bridges PG <-> DuckDB over Arrow C Stream + COPY BINARY + MERGE.",
            id_prefix="bench-reverse-etl",
        ),
        rows,
    )
