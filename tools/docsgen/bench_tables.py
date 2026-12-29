"""Render benchmark Markdown metadata, summary, and scenario tables."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

from _compat import frozendict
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
        f"{scale['oltp_rows']:,} OLTP/bulk · "
        f"{scale.get('bulk_update_rows', 2_000):,} bulk update · "
        f"{scale.get('copy_rows', 20_000):,} COPY · "
        f"{scale['split_parents']}{MULT}{scale['split_children_per_parent']} nested JSON · "
        f"{scale.get('keyset_pages', 10)}{MULT}{scale.get('keyset_page_size', 50)} keyset · "
        f"{scale['merge_updates']:,}u+{scale['merge_inserts']:,}i merge · "
        f"{scale.get('get_or_create_batch', 500):,} DO SELECT · "
        f"{scale.get('rich_rows', 2_000):,} rich types · "
        f"{scale.get('distinct_sites', 1000):,} DISTINCT ON sites · "
        f"{scale.get('stream_rows', 100_000):,} stream export · "
        f"{scale.get('top_n_guests', 50)}{MULT}"
        f"{scale.get('top_n_bookings_per_guest', 200)} top-N · "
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
        (info["label"], extract_sc(info["scenarios"]))
        for k, info in adapters
        if k != "pgdorm" and not extract_sc(info["scenarios"]).get("not_available")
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
        "1. Multi-Stmt Tx (`pgd.prepare()`)",
        "pipeline-tx",
        lambda s: s["pipeline_tx"].get("prepared_variant", s["pipeline_tx"]),
    ),
    ("bulk_insert", "2. Bulk Insert (5k)", "bulk-insert", _sc("bulk_insert")),
    ("bulk_update", "3. Bulk Update (2k)", "bulk-update", _sc("bulk_update")),
    ("bulk_read_oltp", "4. OLTP Read (5k)", "bulk-read-oltp", _sc("bulk_read_oltp")),
    (
        "point_lookup",
        "5. Point Lookup (`pgd.prepare()`)",
        "point-lookup",
        lambda s: s["point_lookup"].get("prepared_variant", s["point_lookup"]),
    ),
    (
        "keyset_pagination",
        "6. Keyset Pagination (`pgd.prepare()`)",
        "keyset-pagination",
        lambda s: s["keyset_pagination"].get("prepared_variant", s["keyset_pagination"]),
    ),
    ("deep_join_graph", "7. Deep 7-Table Stay Graph", "deep-join-graph", _sc("deep_join_graph")),
    ("nested_m2m_api", "8. M:N Pydantic DTO (6 tables)", "nested-m2m-api", _sc("nested_m2m_api")),
    (
        "distinct_on_latest",
        "9. Latest per Group (DISTINCT ON)",
        "distinct-on-latest",
        _sc("distinct_on_latest"),
    ),
    ("nested_json_api", "10. Nested JSON API (200+2k)", "nested-json-api", _sc("nested_json_api")),
    ("copy_ingest", "11. Binary COPY Ingest (20k)", "copy-ingest", _sc("copy_ingest")),
    ("staging_merge", "12. Nightly Merge (2k)", "staging-merge", _sc("staging_merge")),
    (
        "get_or_create_batch",
        "13. PG 19 ON CONFLICT DO SELECT",
        "get-or-create-batch",
        _sc("get_or_create_batch"),
    ),
    ("rls_tenant_query", "14. Multi-Tenant RLS", "rls-tenant-query", _sc("rls_tenant_query")),
    ("rich_types_codec", "15. Rich PG Types (1k)", "rich-types-codec", _sc("rich_types_codec")),
    ("work_queue_claim", "16. SKIP LOCKED Job Queue", "work-queue-claim", _sc("work_queue_claim")),
    (
        "workflow_checkin",
        "17. Check-In Workflow (`pgd.prepare()`)",
        "workflow-checkin",
        lambda s: s["workflow_checkin"].get("prepared_variant", s["workflow_checkin"]),
    ),
    (
        "workflow_escalation",
        "18. Sequential Escalation",
        "workflow-escalation",
        _sc("workflow_escalation"),
    ),
    ("stream_export", "19. Streaming Export (100k)", "stream-export", _sc("stream_export")),
    ("nested_top_n", "20. Nested Top-N (50x3x5)", "nested-top-n", _sc("nested_top_n")),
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
        "staging_merge": _table_staging_merge,
        "rls_tenant_query": _table_rls_tenant,
        "nested_json_api": _table_std_peak_rtt("nested_json_api", bold_rtt=True),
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
    from docsgen.bench_stay import render_extra_scenario_table  # noqa: PLC0415

    return render_extra_scenario_table(section, adapters)
