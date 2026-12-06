"""Render benchmark Markdown metadata, summary, and scenario tables."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

from docsgen.bench_fmt import (
    MULT,
    fmt_bytes,
    fmt_instr,
    fmt_instr_cell,
    fmt_ms,
    fmt_server_ms,
    instr_key,
    load_results,
    ordered_adapters,
    ratio,
)
from docsgen.paths import DOCS_DIR, rel_link
lazy from docsgen.bench_stay import render_extra_scenario_table

type _AdapterList = list[tuple[str, dict[str, Any]]]
type _TableFn = Callable[[_AdapterList], str]


def _render_meta(loaded: dict[str, Any], adapters: _AdapterList) -> str:
    env = loaded["environment"]
    scale = loaded["scale"]
    ram = f" · {env['ram_gb']} GiB RAM" if env.get("ram_gb") else ""
    hw = (
        "macOS `proc_pid_rusage` (`ri_instructions` / `ri_cycles` / `ri_phys_footprint`)"
        if env.get("hw_counters")
        else "OS `process_time_ns`"
    )
    if env.get("server_hw_counters"):
        hw += " (client + PostgreSQL server)"
    versions = " · ".join(
        f"**{info['label']}** `{info['version']}` ({info['driver']})" for _, info in adapters
    )
    scale_desc = (
        f"{scale['oltp_rows']:,} OLTP/bulk · {scale['json_rows']:,} JSON · "
        f"{scale['split_parents']}{MULT}{scale['split_children_per_parent']} split/nested · "
        f"{scale['arrow_rows']:,} Polars · "
        f"{scale['merge_updates']:,}u+{scale['merge_inserts']:,}i merge · "
        f"{scale.get('rls_tenants', 20)}{MULT}{scale.get('rls_rows_per_tenant', 25)} RLS · "
        f"{scale.get('reverse_etl_events', 20_000):,} DuckDB Reverse ETL · "
        f"warmup={scale['warmup']}, repeats={scale['repeats']} (medians)"
    )
    return "\n".join(
        [
            f"- **Machine:** {env['cpu']} ({env['cpu_cores']} cores{ram}) · "
            f"{env['os']} ({env['arch']})",
            f"- **Runtime:** Python `{env['python']}` · PostgreSQL `{env['postgresql']}` · "
            f"Hardware counters: {hw}",
            f"- **Scale (`{scale['name']}`):** {scale_desc}",
            f"- **Libraries:** {versions}",
            f"- **Snapshot:** `{loaded['generated_at']}` · rev `{env.get('vcs_revision', 'n/a')}`",
        ]
    )


def _summary_row(
    title: str,
    slug: str,
    extract_sc: Callable[[dict[str, Any]], dict[str, Any]],
    pg_sc: dict[str, Any],
    adapters: _AdapterList,
    src: Path | None,
) -> str:
    pg_item = extract_sc(pg_sc)
    pg_rtt = int(pg_item["wire"]["rtts"])
    pg_instr = instr_key(pg_item)
    peer_items = [
        (info["label"], extract_sc(info["scenarios"])) for k, info in adapters if k != "pgdorm"
    ]
    best_rtt_peer = min(peer_items, key=lambda p: int(p[1]["wire"]["rtts"]))
    best_cpu_peer = min(peer_items, key=lambda p: instr_key(p[1]))
    b_rtt = int(best_rtt_peer[1]["wire"]["rtts"])
    b_cpu = instr_key(best_cpu_peer[1])
    cell = (
        f"[{title}]({rel_link(src, DOCS_DIR / 'benchmarks' / f'{slug}.md')})"
        if src is not None
        else title
    )
    pg_cell = fmt_instr_cell(pg_item["work"])
    if not pg_cell.startswith("**"):
        pg_cell = f"**{pg_cell}**"
    return (
        f"| {cell} | **{pg_rtt}** vs {b_rtt} | {pg_cell} | "
        f"{fmt_instr(int(b_cpu))} ({best_cpu_peer[0]}) | {ratio(b_cpu, pg_instr)} |"
    )


def _sc(key: str, sub: str | None = None) -> Callable[[dict[str, Any]], dict[str, Any]]:
    if sub is None:
        return lambda s: s[key]
    return lambda s: s[key][sub]


_SUMMARY_SPECS: tuple[tuple[str, str, str, Callable[[dict[str, Any]], dict[str, Any]]], ...] = (
    (
        "pipeline_tx",
        "1. Multi-Stmt Tx (`pg.prepare()`)",
        "pipeline-tx",
        lambda s: s["pipeline_tx"].get("prepared_variant", s["pipeline_tx"]),
    ),
    ("bulk_insert", "2. Bulk Insert (10k)", "bulk-insert", _sc("bulk_insert")),
    ("bulk_read_oltp", "3. OLTP Read (10k)", "bulk-read-oltp", _sc("bulk_read_oltp")),
    ("api_json", "4. API JSON (2k)", "api-json", _sc("api_json")),
    ("split_load", "5. Split Load (200+2k)", "split-load", _sc("split_load")),
    ("arrow_polars", "6a. PG \u2192 Polars (50k)", "arrow-polars", _sc("arrow_polars", "export")),
    ("arrow_polars", "6b. Polars \u2192 PG (50k)", "arrow-polars", _sc("arrow_polars", "ingest")),
    ("staging_merge", "7. Nightly Merge (2k)", "staging-merge", _sc("staging_merge")),
    ("rls_tenant_query", "8. Multi-Tenant RLS", "rls-tenant-query", _sc("rls_tenant_query")),
    ("nested_json_api", "9. Nested JSON API (200+2k)", "nested-json-api", _sc("nested_json_api")),
    (
        "reverse_etl_duckdb",
        "10. Reverse ETL DuckDB (20k)",
        "reverse-etl-duckdb",
        _sc("reverse_etl_duckdb"),
    ),
    ("deep_join_graph", "11. Deep 7-Table Stay Graph", "deep-join-graph", _sc("deep_join_graph")),
)


def _render_summary(
    loaded: dict[str, Any], adapters: _AdapterList, *, src: Path | None = None
) -> str:
    pg_sc = loaded["adapters"].get("pgdorm", {}).get("scenarios", {})
    rows = [
        "| Scenario | RTTs (`pgdorm` vs Best Peer) | `pgdorm` Instr (Client + PG) "
        "| Best Peer Instr | CPU Ratio |",
        "| :--- | ---: | ---: | ---: | ---: |",
    ]
    for req_key, title, slug, extract in _SUMMARY_SPECS:
        if req_key in pg_sc:
            rows.append(_summary_row(title, slug, extract, pg_sc, adapters, src))
    return "\n".join(rows)


def _lbl(name: str, info: dict[str, Any]) -> str:
    return f"**{info['label']}**" if name == "pgdorm" else info["label"]


def _table_pipeline_tx(adapters: _AdapterList) -> str:
    entries = [
        (
            info["label"],
            name == "pgdorm",
            info["scenarios"]["pipeline_tx"].get(
                "prepared_variant", info["scenarios"]["pipeline_tx"]
            )
            if name == "pgdorm"
            else info["scenarios"]["pipeline_tx"],
        )
        for name, info in adapters
    ]
    entries.sort(key=lambda e: (e[2]["wire"]["rtts"], instr_key(e[2])))
    lines = [
        "| ORM / Path | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (IQR) |",
        "| :--- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for label, is_pg, sc in entries:
        w, wire = sc["work"], sc["wire"]
        lbl = f"**{label}**" if is_pg else label
        wire_io = f"{fmt_bytes(wire['bytes_tx'])} / {fmt_bytes(wire['bytes_rx'])}"
        ms = f"{fmt_ms(w['wall_ms_median'])} (IQR {w['wall_ms_iqr']:.2f})"
        lines.append(
            f"| {lbl} | **{wire['rtts']}** | {fmt_instr_cell(w)} | "
            f"{fmt_server_ms(w)} | {wire_io} | {ms} |"
        )
    return "\n".join(lines)


def _table_bulk_insert(adapters: _AdapterList) -> str:
    lines = [
        "| ORM | Instr (Client + PG) | RTTs | Server ms | Sent | Ins / IN Shapes | ms (med) |",
        "| :--- | ---: | ---: | ---: | ---: | :---: | ---: |",
    ]
    for name, info in sorted(adapters, key=lambda kv: instr_key(kv[1]["scenarios"]["bulk_insert"])):
        sc = info["scenarios"]["bulk_insert"]
        w, wire, ph = sc["work"], sc["wire"], sc["plan_hygiene"]
        shapes = f"{ph['insert_sql_shapes']} / {ph['in_sql_shapes']}"
        lines.append(
            f"| {_lbl(name, info)} | {fmt_instr_cell(w)} | {wire['rtts']} | "
            f"{fmt_server_ms(w)} | {fmt_bytes(wire['bytes_tx'])} | {shapes} | "
            f"{fmt_ms(w['wall_ms_median'])} |"
        )
    return "\n".join(lines)


def _table_bulk_read_oltp(adapters: _AdapterList) -> str:
    lines = [
        "| ORM | Instr (Client + PG) | Heap/row | Peak Py | RTTs | Server ms | ms (med) |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name, info in sorted(
        adapters, key=lambda kv: instr_key(kv[1]["scenarios"]["bulk_read_oltp"])
    ):
        sc = info["scenarios"]["bulk_read_oltp"]
        w, mem, wire = sc["work"], sc["memory"], sc["wire"]
        bpr_val = mem["retained_bytes_per_row"]
        bpr = f"{bpr_val:.0f} B" if bpr_val is not None else "n/a"
        lines.append(
            f"| {_lbl(name, info)} | {fmt_instr_cell(w)} | {bpr} | "
            f"{fmt_bytes(mem['peak_py_bytes'])} | {wire['rtts']} | "
            f"{fmt_server_ms(w)} | {fmt_ms(w['wall_ms_median'])} |"
        )
    return "\n".join(lines)


def _table_std_peak_rtt(
    scenario: str, *, header_orm: str = "ORM", bold_rtt: bool = False, rtt_first: bool = False
) -> _TableFn:
    def _render(adapters: _AdapterList) -> str:
        hdr = (
            f"| {header_orm} | Instr (Client + PG) | RTTs | Peak Py | Server ms | ms (med) |"
            if rtt_first
            else f"| {header_orm} | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |"
        )
        lines = [hdr, "| :--- | ---: | ---: | ---: | ---: | ---: |"]
        for name, info in sorted(adapters, key=lambda kv: instr_key(kv[1]["scenarios"][scenario])):
            sc = info["scenarios"][scenario]
            w, mem, wire = sc["work"], sc["memory"], sc["wire"]
            rtt_s = f"**{wire['rtts']}**" if bold_rtt else str(wire["rtts"])
            peak_s = fmt_bytes(mem["peak_py_bytes"])
            mid = f"{rtt_s} | {peak_s}" if rtt_first else f"{peak_s} | {rtt_s}"
            lines.append(
                f"| {_lbl(name, info)} | {fmt_instr_cell(w)} | {mid} | "
                f"{fmt_server_ms(w)} | {fmt_ms(w['wall_ms_median'])} |"
            )
        return "\n".join(lines)

    return _render


def _table_arrow_polars(adapters: _AdapterList) -> str:
    lines = [
        "| ORM | Exp Instr (C + PG) | Exp Peak Py | Exp RTTs "
        "| Ing Instr (C + PG) | Ing Peak Py | Ing RTTs |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    ordered = sorted(
        adapters, key=lambda kv: instr_key(kv[1]["scenarios"]["arrow_polars"]["export"])
    )
    for name, info in ordered:
        sc = info["scenarios"]["arrow_polars"]
        ex, ing = sc["export"], sc["ingest"]
        lines.append(
            f"| {_lbl(name, info)} | {fmt_instr_cell(ex['work'])} | "
            f"{fmt_bytes(ex['memory']['peak_py_bytes'])} | {ex['wire']['rtts']} | "
            f"{fmt_instr_cell(ing['work'])} | "
            f"{fmt_bytes(ing['memory']['peak_py_bytes'])} | {ing['wire']['rtts']} |"
        )
    return "\n".join(lines)


def _table_staging_merge(adapters: _AdapterList) -> str:
    lines = [
        "| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name, info in sorted(
        adapters, key=lambda kv: instr_key(kv[1]["scenarios"]["staging_merge"])
    ):
        sc = info["scenarios"]["staging_merge"]
        w, mem, wire = sc["work"], sc["memory"], sc["wire"]
        wire_io = f"{fmt_bytes(wire['bytes_tx'])} / {fmt_bytes(wire['bytes_rx'])}"
        lines.append(
            f"| {_lbl(name, info)} | **{wire['rtts']}** | {fmt_instr_cell(w)} | "
            f"{fmt_bytes(mem['peak_py_bytes'])} | {fmt_server_ms(w)} | "
            f"{wire_io} | {fmt_ms(w['wall_ms_median'])} |"
        )
    return "\n".join(lines)


def _table_rls_tenant(adapters: _AdapterList) -> str:
    lines = [
        "| ORM | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (med) |",
        "| :--- | ---: | ---: | ---: | ---: | ---: |",
    ]
    ordered = sorted(
        adapters,
        key=lambda kv: (
            kv[1]["scenarios"]["rls_tenant_query"]["wire"]["rtts"],
            instr_key(kv[1]["scenarios"]["rls_tenant_query"]),
        ),
    )
    for name, info in ordered:
        sc = info["scenarios"]["rls_tenant_query"]
        w, wire = sc["work"], sc["wire"]
        wire_io = f"{fmt_bytes(wire['bytes_tx'])} / {fmt_bytes(wire['bytes_rx'])}"
        lines.append(
            f"| {_lbl(name, info)} | **{wire['rtts']}** | {fmt_instr_cell(w)} | "
            f"{fmt_server_ms(w)} | {wire_io} | {fmt_ms(w['wall_ms_median'])} |"
        )
    return "\n".join(lines)


_SCENARIO_TABLES: frozendict[str, _TableFn] = frozendict(
    {
        "pipeline_tx": _table_pipeline_tx,
        "bulk_insert": _table_bulk_insert,
        "bulk_read_oltp": _table_bulk_read_oltp,
        "api_json": _table_std_peak_rtt("api_json", header_orm="ORM / Path"),
        "split_load": _table_std_peak_rtt("split_load", rtt_first=True),
        "arrow_polars": _table_arrow_polars,
        "staging_merge": _table_staging_merge,
        "rls_tenant_query": _table_rls_tenant,
        "nested_json_api": _table_std_peak_rtt("nested_json_api", bold_rtt=True),
        "reverse_etl_duckdb": _table_std_peak_rtt("reverse_etl_duckdb"),
    }
)


def render_section(
    section: str, data: dict[str, Any] | None = None, *, src: Path | None = None
) -> str:
    """Render a Markdown table or metadata block for `<!-- dorm:bench <section> -->`."""
    loaded = load_results() if data is None else data
    if loaded is None:
        return (
            "> *No benchmark snapshot found (`bench/results.json`). "
            "Run `uv run --no-sync python -m bench.run`.*"
        )
    adapters = ordered_adapters(loaded)
    if section == "meta":
        return _render_meta(loaded, adapters)
    if section == "summary":
        return _render_summary(loaded, adapters, src=src)
    if renderer := _SCENARIO_TABLES.get(section):
        return renderer(adapters)
    return render_extra_scenario_table(section, adapters)
