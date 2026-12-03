"""Benchmark mosaic tiles and AST-extracted contender code explorers."""

import ast
import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from docsgen import bench, bench_interactive
from docsgen.bench_stay import (
    EXTRA_META_KWARGS,
    adapter_path_for,
    render_tradeoffs_tile,
)
from docsgen.paths import DIAGRAMS_DIR, DOCS_DIR, rel_link

BENCH_GROUPS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "Everyday OLTP & CRUD",
        "Transactions, bulk writes, and slotted row hydration.",
        ("pipeline_tx", "bulk_insert", "bulk_read_oltp"),
    ),
    (
        "Graphs & APIs",
        "Relational graphs, nested JSON endpoints, and zero-hydration wire encoding.",
        ("split_load", "deep_join_graph", "api_json", "nested_json_api"),
    ),
    (
        "PG Native & Data Pipelines",
        "Temp-staged MERGE, multi-tenant RLS, and Arrow COPY bridges to Polars & DuckDB.",
        ("staging_merge", "rls_tenant_query", "arrow_polars", "reverse_etl_duckdb"),
    ),
    (
        "Honest Trade-Offs",
        "Everyday cases where stateless architecture or ad-hoc AST compilation costs more.",
        ("point_lookup", "identity_map_read"),
    ),
)


@dataclass(frozen=True, kw_only=True, slots=True)
class BenchScenarioMeta:
    key: str
    slug: str
    number: int
    title: str
    short_title: str
    chart: str
    blurb: str
    methods: tuple[str, ...]
    pgdorm_extra_methods: tuple[str, ...] = ()
    pgdorm_helpers: tuple[str, ...] = ()
    story_path: str | None = None
    story_label: str | None = None


BENCH_SCENARIOS: tuple[BenchScenarioMeta, ...] = (
    BenchScenarioMeta(
        key="pipeline_tx",
        slug="pipeline-tx",
        number=1,
        title="Multi-Statement Transaction",
        short_title="Multi-Stmt Tx",
        chart="bench-pipeline-tx.svg",
        blurb="Insert 1 booking + 3 charges + commit: 1-RTT pipeline vs 4\u20135 RTT peers.",
        methods=("tx_checkout",),
        pgdorm_extra_methods=("tx_checkout_prepared",),
        pgdorm_helpers=("_PREP_BOOKING", "_PREP_CHARGE"),
        story_path="story/10_pipelining_prepared_stream.md",
        story_label="Chapter 10 · Harbour Wi-Fi",
    ),
    BenchScenarioMeta(
        key="bulk_insert",
        slug="bulk-insert",
        number=2,
        title="Bulk Insert & Plan Hygiene",
        short_title="Bulk Insert",
        chart="bench-bulk-insert.svg",
        blurb="Insert 5,000 rows and audit SQL shapes across 5 batch sizes and 5 IN/ANY lengths.",
        methods=("bulk_insert_events", "in_lookup_events"),
        story_path="story/03_bulk_insert_and_upsert.md",
        story_label="Chapter 3 · The 01:00 Herd",
    ),
    BenchScenarioMeta(
        key="bulk_read_oltp",
        slug="bulk-read-oltp",
        number=3,
        title="Bulk OLTP Read & Slotted Memory",
        short_title="OLTP Read",
        chart="bench-oltp-read.svg",
        blurb="Hydrate 5,000 typed ORM instances in order: binary decode CPU and heap/model.",
        methods=("bulk_read_events",),
        story_path="story/01_hello_dorm.md",
        story_label="Chapter 1 · First Check-In",
    ),
    BenchScenarioMeta(
        key="api_json",
        slug="api-json",
        number=4,
        title="API JSON Endpoint",
        short_title="API JSON",
        chart="bench-api-json.svg",
        blurb=(
            "Query 2,000 rows and emit verified UTF-8 JSON bytes ready for HTTP — "
            "comparing Rust wire-encoded `pool.json()` and OLTP+Pydantic."
        ),
        methods=("api_json_events",),
        pgdorm_extra_methods=("api_json_server", "api_json_events_pydantic"),
        pgdorm_helpers=("_TA_EVENTS",),
        story_path="story/18_web_api_and_telemetry.md",
        story_label="Chapter 18 · The Booking Desk API",
    ),
    BenchScenarioMeta(
        key="split_load",
        slug="split-load",
        number=5,
        title="Parent + Children Graph Load",
        short_title="Split Load",
        chart="bench-split-load.svg",
        blurb=(
            "Load 200 bookings + 2,000 charges with zero N+1 queries and zero Cartesian blowup: "
            "`split_load()` vs `selectinload()` / `prefetch_related()`."
        ),
        methods=("load_bookings_with_charges",),
        pgdorm_helpers=("_CHARGES_REL",),
        story_path="story/05_joins_and_folios.md",
        story_label="Chapter 5 · Group Bookings & Folios",
    ),
    BenchScenarioMeta(
        key="arrow_polars",
        slug="arrow-polars",
        number=6,
        title="PostgreSQL ↔ Polars Bridge",
        short_title="PG ↔ Polars",
        chart="bench-arrow-polars.svg",
        blurb=(
            "Export 20,000 rows into Polars and ingest 20,000 rows back into PostgreSQL — "
            "Rust `COPY BINARY` + Arrow C Stream vs row/dict loops."
        ),
        methods=("export_events_to_polars", "ingest_events_from_polars"),
        story_path="story/16_arrow_polars_analytics.md",
        story_label="Chapter 16 · The Polar Bears Arrive",
    ),
    BenchScenarioMeta(
        key="staging_merge",
        slug="staging-merge",
        number=7,
        title="Nightly Feed Merge",
        short_title="Nightly Merge",
        chart="bench-staging-merge.svg",
        blurb=(
            "Sync 1,000 updates + 1,000 new SKUs and return `(action, sku, old_rate, new_rate)` "
            "deltas in 1 fused temp-stage + `MERGE … RETURNING OLD/NEW` round trip."
        ),
        methods=("merge_feed_items",),
        pgdorm_helpers=("_MERGE_FEED_STMT",),
        story_path="story/13_staging_and_merge_import.md",
        story_label="Chapter 13 · The Nightly Feed",
    ),
    BenchScenarioMeta(
        key="rls_tenant_query",
        slug="rls-tenant-query",
        number=8,
        title="Multi-Tenant RLS Request",
        short_title="Multi-Tenant RLS",
        chart="bench-rls-tenant.svg",
        blurb=(
            "Switch role + `app.tenant_id` via transaction-local settings, run an RLS-enforced "
            "SELECT + UPDATE RETURNING, and commit in 1 PgBouncer-safe RTT."
        ),
        methods=("rls_tenant_request",),
        story_path="story/14_multitenancy_rls.md",
        story_label="Chapter 14 · Lisbon Can't See Porto",
    ),
    BenchScenarioMeta(
        key="nested_json_api",
        slug="nested-json-api",
        number=9,
        title="Nested Parent + Children JSON API",
        short_title="Nested JSON API",
        chart="bench-nested-json.svg",
        blurb=(
            "Return 200 bookings with 2,000 nested charges as UTF-8 JSON bytes — "
            "`pg.lateral_jsonb()` + `pool.json()` in 1 RTT vs prefetch + Python encode."
        ),
        methods=("nested_json_bookings",),
        pgdorm_helpers=("_NESTED_BOOKINGS_STMT",),
        story_path="story/09_keyset_pagination_plans.md",
        story_label="Chapter 9 · The Endless Guest List",
    ),
    BenchScenarioMeta(
        key="reverse_etl_duckdb",
        slug="reverse-etl-duckdb",
        number=10,
        title="Reverse ETL via DuckDB",
        short_title="Reverse ETL DuckDB",
        chart="bench-reverse-etl.svg",
        blurb=(
            "Extract 10,000 events into in-process DuckDB, aggregate 200 summary buckets, "
            "and merge curated results back into PostgreSQL via Arrow + `COPY BINARY`."
        ),
        methods=("reverse_etl_duckdb",),
        pgdorm_helpers=("_MERGE_SUMMARY_STMT",),
        story_path="story/17_arrow_duckdb_lakehouse.md",
        story_label="Chapter 17 · ETL, Lakehouse & Reverse ETL",
    ),
    *(BenchScenarioMeta(**kw) for kw in EXTRA_META_KWARGS),
)

SCENARIO_BY_KEY: dict[str, BenchScenarioMeta] = {s.key: s for s in BENCH_SCENARIOS}


def _adapter_methods(tree: ast.Module) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    classes = [n for n in tree.body if isinstance(n, ast.ClassDef)]
    adapters = [c for c in classes if c.name.endswith("Adapter")]
    nodes = [item for cls in (adapters or classes) for item in cls.body] + list(tree.body)
    return {n.name: n for n in nodes if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def _extract_adapter_snippets(
    adapter_path: Path,
    *,
    helper_names: tuple[str, ...],
    method_names: tuple[str, ...],
) -> str:
    """AST-extract module-level helper assignments and OrmAdapter methods from an adapter file."""
    source = adapter_path.read_text(encoding="utf-8")
    lines = source.splitlines()
    tree = ast.parse(source, filename=str(adapter_path))

    parts: list[str] = []

    if helper_names:
        wanted_helpers = set(helper_names)
        for node in tree.body:
            if isinstance(node, ast.Assign):
                names = {t.id for t in node.targets if isinstance(t, ast.Name)}
                if names & wanted_helpers:
                    end = node.end_lineno or node.lineno
                    parts.append("\n".join(lines[node.lineno - 1 : end]))
            elif (
                isinstance(node, ast.AnnAssign)
                and isinstance(node.target, ast.Name)
                and node.target.id in wanted_helpers
            ):
                end = node.end_lineno or node.lineno
                parts.append("\n".join(lines[node.lineno - 1 : end]))

    if method_names:
        methods_by_name = _adapter_methods(tree)
        for m_name in method_names:
            fn = methods_by_name.get(m_name)
            if fn is None:
                raise KeyError(f"Method {m_name!r} not found in {adapter_path.name}")
            start = fn.lineno - 1
            if fn.decorator_list:
                start = min(start, *(d.lineno - 1 for d in fn.decorator_list))
            end = fn.end_lineno or fn.lineno
            snippet = textwrap.dedent("\n".join(lines[start:end]))
            parts.append(snippet)

    return "\n\n\n".join(parts)


def _render_scenario_tile(src: Path, meta: BenchScenarioMeta, spec: dict[str, Any]) -> list[str]:
    detail_href = rel_link(src, DOCS_DIR / "benchmarks" / f"{meta.slug}.md")
    chart_href = rel_link(src, DIAGRAMS_DIR / meta.chart)
    pill_txt, pill_tone = bench_interactive.duration_headline_pill(spec)
    pill_html = (
        f'<span class="dorm-pill dorm-pill--{pill_tone}" '
        f'data-bench-pill="{meta.key}">{pill_txt}</span>'
    )
    return [
        '<article class="dorm-tile" markdown="1">',
        f'<div class="dorm-tile__kicker">Workload {meta.number:02d}</div>\n',
        f"### [{meta.title}]({detail_href}){{ .dorm-tile__link }}\n",
        f'<div class="dorm-tile__pills">{pill_html}</div>\n',
        '<div class="dorm-tile__chart" markdown="1">',
        f"![{meta.title} benchmark chart]({chart_href})\n</div>\n",
        f'<p class="dorm-tile__blurb" markdown="span">{meta.blurb}</p>\n',
        '<div class="dorm-tile__cta" aria-hidden="true">'
        "Open breakdown &amp; 7 contender implementations →</div>",
        "</article>\n",
    ]


def render_mosaic(src: Path, data: dict[str, Any] | None = None) -> str:
    """Render the 4 thematic benchmark groups from `bench/results.json`."""
    loaded = bench.load_results() if data is None else data
    if loaded is None:
        return "> *No benchmark snapshot found (`bench/results.json`).*"
    payload = bench_interactive.build_bench_payload(loaded)
    lines: list[str] = []
    for title, blurb, keys in BENCH_GROUPS:
        lines.extend([f"## {title}", "", f'<p class="dorm-bgroup__blurb">{blurb}</p>', ""])
        lines.extend(['<div class="dorm-mosaic" markdown="1">', ""])
        for key in keys:
            meta = SCENARIO_BY_KEY.get(key)
            spec = payload.get(key)
            if meta is None or spec is None:
                continue
            lines.extend(_render_scenario_tile(src, meta, spec))
        if title == "Honest Trade-Offs":
            lines.extend([render_tradeoffs_tile(src), ""])
        lines.extend(["</div>", ""])
    return "\n".join(lines).rstrip()


def _contender_stats_line(
    name: str,
    info: dict[str, Any],
    key: str,
    adapter_href: str,
) -> str:
    sc = info["scenarios"][key]
    head = f"**{info['label']}** `{info['version']}` ({info['driver']})"
    if key == "arrow_polars":
        ex_i = bench.fmt_instr(sc["export"]["work"]["instructions_median"])
        in_i = bench.fmt_instr(sc["ingest"]["work"]["instructions_median"])
        ex_r = sc["export"]["wire"]["rtts"]
        in_r = sc["ingest"]["wire"]["rtts"]
        stats = f"Export **{ex_i}** ({ex_r} RTT) · Ingest **{in_i}** ({in_r} RTTs)"
    elif key == "pipeline_tx" and name == "pgdorm" and "prepared_variant" in sc:
        pv = sc["prepared_variant"]
        stats = (
            f"**{pv['wire']['rtts']} RTT** · "
            f"**{bench.fmt_instr(pv['work']['instructions_median'])}** instr (`pg.prepare()`) / "
            f"**{bench.fmt_instr(sc['work']['instructions_median'])}** instr (ad-hoc)"
        )
    elif key == "api_json" and name == "pgdorm" and "pydantic_variant" in sc:
        pv = sc["pydantic_variant"]
        stats = (
            f"**{sc['wire']['rtts']} RTT** · "
            f"**{bench.fmt_instr(sc['work']['instructions_median'])}** instr (`pool.json()`) / "
            f"**{bench.fmt_instr(pv['work']['instructions_median'])}** instr (OLTP+Pydantic)"
        )
    else:
        rtts = sc["wire"]["rtts"]
        instr = bench.fmt_instr(sc["work"]["instructions_median"])
        wall = bench.fmt_ms(float(sc["work"]["wall_ms_median"]))
        rtt_lbl = "RTT" if rtts == 1 else "RTTs"
        stats = f"**{rtts} {rtt_lbl}** · **{instr}** instr · {wall}"
    return f"{head} · {stats} · [`{name}_adapter.py`]({adapter_href})"


def render_contender_code(
    src: Path,
    scenario_key: str,
    data: dict[str, Any] | None = None,
) -> str:
    """Render all 7 contenders' AST-extracted code as `<details class="contender">` blocks."""
    meta = SCENARIO_BY_KEY[scenario_key]
    loaded = bench.load_results() if data is None else data
    if loaded is None:
        return "> *No benchmark snapshot found (`bench/results.json`).*"

    blocks: list[str] = []
    for name, info in bench.ordered_adapters(loaded):
        if scenario_key not in info["scenarios"]:
            continue
        adapter_path = adapter_path_for(scenario_key, name)
        adapter_href = rel_link(src, adapter_path)
        methods = (*meta.methods, *meta.pgdorm_extra_methods) if name == "pgdorm" else meta.methods
        helpers = meta.pgdorm_helpers if name == "pgdorm" else ()
        code = _extract_adapter_snippets(
            adapter_path,
            helper_names=helpers,
            method_names=methods,
        )
        label = info["label"]
        stats_line = _contender_stats_line(name, info, scenario_key, adapter_href)
        blocks.append(
            "\n".join(
                (
                    f'<details class="contender" data-label="{label}" markdown="1">',
                    f"<summary>{label}</summary>",
                    "",
                    stats_line,
                    "",
                    f'```python title="bench/adapters/{adapter_path.name}"',
                    code,
                    "```",
                    "",
                    "</details>",
                )
            )
        )
    return "\n\n".join(blocks)
