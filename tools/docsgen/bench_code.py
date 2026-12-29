"""Benchmark mosaic tiles and AST-extracted contender code explorers."""

import ast
import textwrap
from pathlib import Path
from typing import Any

from docsgen import bench, bench_interactive
from docsgen.bench_meta import BenchScenarioMeta
from docsgen.bench_stay import (
    EXTRA_SCENARIOS,
    adapter_path_for,
)
from docsgen.bench_workflows import BENCH_GROUPS
from docsgen.paths import DIAGRAMS_DIR, DOCS_DIR, rel_link

BENCH_SCENARIOS: tuple[BenchScenarioMeta, ...] = (
    BenchScenarioMeta(
        key="pipeline_tx",
        slug="pipeline-tx",
        number=1,
        title="Multi-Statement Transaction",
        short_title="Multi-Stmt Tx",
        chart="bench-pipeline-tx.svg",
        blurb=(
            "Insert 1 booking + 3 charges + commit: 1-RTT `tx.pipeline()` vs "
            "1-RTT SA Core writable CTEs and 4\u20136 RTT ORM peers."
        ),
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
        number=4,
        title="Bulk OLTP Read & Slotted Memory",
        short_title="OLTP Read",
        chart="bench-oltp-read.svg",
        blurb="Hydrate 5,000 typed ORM instances in order: binary decode CPU and heap/model.",
        methods=("bulk_read_events",),
        story_path="story/01_hello_dorm.md",
        story_label="Chapter 1 · First Check-In",
    ),
    BenchScenarioMeta(
        key="staging_merge",
        slug="staging-merge",
        number=12,
        title="Nightly Feed Merge",
        short_title="Nightly Merge",
        chart="bench-staging-merge.svg",
        blurb=(
            "Sync 1,000 updates + 1,000 new SKUs and return `(action, sku, old_rate, new_rate)` "
            "deltas in 1 fused temp-stage + `MERGE … RETURNING OLD/NEW` round trip."
        ),
        methods=("merge_feed_items",),
        pgdorm_helpers=("_PREP_MERGE_FEED",),
        story_path="story/13_staging_and_merge_import.md",
        story_label="Chapter 13 · The Nightly Feed",
    ),
    BenchScenarioMeta(
        key="rls_tenant_query",
        slug="rls-tenant-query",
        number=14,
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
        number=10,
        title="Nested Parent + Children JSON API",
        short_title="Nested JSON API",
        chart="bench-nested-json.svg",
        blurb=(
            "Return 200 bookings with 2,000 nested charges as UTF-8 JSON bytes — "
            "1-RTT decorrelated CTE `Select.include().into()` + `pool.json()` (`JsonMode.SERVER`) "
            "vs SA Core/Django `json_agg` and multi-RTT prefetch peers."
        ),
        methods=("nested_json_bookings",),
        pgdorm_helpers=(
            "_ChargeJsonOut",
            "_BookingNestedOut",
            "_BOOKINGS_WITH_CHARGES_STMT",
            "_PREP_NESTED_JSON_BOOKINGS",
        ),
        story_path="story/09_keyset_pagination_plans.md",
        story_label="Chapter 9 · The Endless Guest List",
    ),
    *EXTRA_SCENARIOS,
)

SCENARIO_BY_KEY: dict[str, BenchScenarioMeta] = {s.key: s for s in BENCH_SCENARIOS}


def _adapter_methods(tree: ast.Module) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    classes = [n for n in tree.body if isinstance(n, ast.ClassDef)]
    adapters = [c for c in classes if c.name.endswith("Adapter")]
    nodes = [item for cls in (adapters or classes) for item in cls.body] + list(tree.body)
    return {n.name: n for n in nodes if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def _assigned_names(node: ast.stmt) -> set[str]:
    if isinstance(node, ast.Assign):
        return {t.id for t in node.targets if isinstance(t, ast.Name)}
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        return {node.target.id}
    return set()


def _extract_helpers(tree: ast.Module, lines: list[str], wanted: set[str]) -> list[str]:
    out: list[str] = []
    for node in tree.body:
        if (_assigned_names(node) & wanted) or (
            isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name in wanted
        ):
            start = node.lineno - 1
            if (
                isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                and node.decorator_list
            ):
                start = min(start, *(d.lineno - 1 for d in node.decorator_list))
            end = node.end_lineno or node.lineno
            out.append("\n".join(lines[start:end]))
    return out


_SA_FAMILY_STEMS: frozenset[str] = frozenset({"sqlalchemy_adapter", "sqlmodel_adapter"})
_SA_FAMILY_SUFFIXES: tuple[str, ...] = ("_sa", "_sqlmodel")


def _fallback_base_paths(adapter_path: Path) -> tuple[Path, ...]:
    stem = adapter_path.stem
    if stem in _SA_FAMILY_STEMS or stem.endswith(_SA_FAMILY_SUFFIXES):
        sa_base = adapter_path.parent / "_sa_base.py"
        if sa_base.is_file():
            return (sa_base,)
    return ()


def _format_method_snippet(fn: ast.FunctionDef | ast.AsyncFunctionDef, lines: list[str]) -> str:
    start = fn.lineno - 1
    if fn.decorator_list:
        start = min(start, *(d.lineno - 1 for d in fn.decorator_list))
    end = fn.end_lineno or fn.lineno
    return textwrap.dedent("\n".join(lines[start:end]))


def _extract_methods(
    tree: ast.Module,
    lines: list[str],
    method_names: tuple[str, ...],
    adapter_path: Path,
) -> list[str]:
    sources: list[tuple[dict[str, ast.FunctionDef | ast.AsyncFunctionDef], list[str]]] = [
        (_adapter_methods(tree), lines)
    ]
    for base_path in _fallback_base_paths(adapter_path):
        base_src = base_path.read_text(encoding="utf-8")
        base_tree = ast.parse(base_src, filename=str(base_path))
        sources.append((_adapter_methods(base_tree), base_src.splitlines()))
    out: list[str] = []
    for m_name in method_names:
        snippet: str | None = None
        for methods_by_name, src_lines in sources:
            fn = methods_by_name.get(m_name)
            if fn is not None:
                snippet = _format_method_snippet(fn, src_lines)
                break
        if snippet is None:
            raise KeyError(f"Method {m_name!r} not found in {adapter_path.name}")
        out.append(snippet)
    return out


def _extract_adapter_snippets(
    adapter_path: Path,
    *,
    helper_names: tuple[str, ...],
    method_names: tuple[str, ...],
) -> str:
    """AST-extract module-level helper assignments/functions and OrmAdapter methods."""
    source = adapter_path.read_text(encoding="utf-8")
    lines = source.splitlines()
    tree = ast.parse(source, filename=str(adapter_path))

    parts: list[str] = []
    if helper_names:
        parts.extend(_extract_helpers(tree, lines, set(helper_names)))
    if method_names:
        parts.extend(_extract_methods(tree, lines, method_names, adapter_path))
    return "\n\n\n".join(parts)


def _render_scenario_tile(src: Path, meta: BenchScenarioMeta, *, adapter_count: int) -> list[str]:
    detail_href = rel_link(src, DOCS_DIR / "benchmarks" / f"{meta.slug}.md")
    chart_href = rel_link(src, DIAGRAMS_DIR / meta.chart)
    return [
        '<article class="dorm-tile" markdown="1">',
        f'<div class="dorm-tile__kicker">Workload {meta.number:02d}</div>\n',
        f"### [{meta.title}]({detail_href}){{ .dorm-tile__link }}\n",
        '<div class="dorm-tile__chart" markdown="1">',
        f"![{meta.title} benchmark chart]({chart_href})\n</div>\n",
        f'<p class="dorm-tile__blurb" markdown="span">{meta.blurb}</p>\n',
        '<div class="dorm-tile__cta" aria-hidden="true">'
        f"Open breakdown &amp; {adapter_count} contender implementations →</div>",
        "</article>\n",
    ]


def render_mosaic(src: Path, data: dict[str, Any] | None = None) -> str:
    """Render all benchmark workloads as a single homogenous mosaic from `bench/results.json`."""
    loaded = bench.load_results() if data is None else data
    if loaded is None:
        return "> *No benchmark snapshot found (`bench/results.json`).*"
    payload = bench_interactive.build_bench_payload(loaded)
    adapter_count = len(bench.ordered_adapters(loaded))
    lines: list[str] = ['<div class="dorm-mosaic" markdown="1">', ""]
    for group in BENCH_GROUPS:
        for key in group.keys:
            meta = SCENARIO_BY_KEY.get(key)
            if meta is None or key not in payload:
                continue
            lines.extend(_render_scenario_tile(src, meta, adapter_count=adapter_count))
    lines.append("</div>")
    return "\n".join(lines).rstrip()


def _contender_stats_line(
    name: str,
    info: dict[str, Any],
    key: str,
    adapter_path: Path,
    adapter_href: str,
) -> str:
    sc = info["scenarios"][key]
    head = f"**{info['label']}** `{info['version']}` ({info['driver']})"
    if sc.get("not_available"):
        return f"{head} · *not available ({sc.get('reason', 'no streaming API')})*"
    if sc.get("kind") == "load":
        load = sc["load"]
        primary = load.get("delay_1ms") or load.get("loaded_1ms") or next(iter(load.values()))
        stats = (
            f"**{primary['ops_per_sec']:,.0f} ops/s** @ 1 ms · "
            f"p50 {primary['p50_ms']:.2f} ms · **{primary['rtts_per_op']:.2f} RTT/op**"
        )
        return f"{head} · {stats} · [`{adapter_path.name}`]({adapter_href})"
    if (
        key in {"pipeline_tx", "keyset_pagination", "point_lookup", "workflow_checkin"}
        and name == "pgdorm"
        and "prepared_variant" in sc
    ):
        pv = sc["prepared_variant"]
        rtt_lbl = "RTT" if pv["wire"]["rtts"] == 1 else "RTTs"
        stats = (
            f"**{pv['wire']['rtts']} {rtt_lbl}** · "
            f"**{bench.fmt_instr(pv['work']['instructions_median'])}** instr (`pgd.prepare()`) / "
            f"**{bench.fmt_instr(sc['work']['instructions_median'])}** instr (ad-hoc)"
        )
    else:
        rtts = sc["wire"]["rtts"]
        instr = bench.fmt_instr(sc["work"]["instructions_median"])
        wall = bench.fmt_ms(float(sc["work"]["wall_ms_median"]))
        rtt_lbl = "RTT" if rtts == 1 else "RTTs"
        stats = f"**{rtts} {rtt_lbl}** · **{instr}** instr · {wall}"
    return f"{head} · {stats} · [`{adapter_path.name}`]({adapter_href})"


def _methods_for(meta: BenchScenarioMeta, scenario_key: str, name: str) -> tuple[str, ...]:
    if scenario_key == "copy_ingest" and name != "pgdorm":
        return ("bulk_insert_events",)
    if scenario_key == "contended_booking" and name == "django":
        return ("contended_book_one_sync",)
    if scenario_key == "dashboard_queries" and name == "django":
        return ("dashboard_queries_seq_sync",)
    if scenario_key == "dashboard_queries" and name not in {"pgdorm", "django"}:
        return ("dashboard_queries_seq", "dashboard_queries_gather")
    return (*meta.methods, *meta.pgdorm_extra_methods) if name == "pgdorm" else meta.methods


def render_contender_code(
    src: Path,
    scenario_key: str,
    data: dict[str, Any] | None = None,
) -> str:
    """Render all contenders' extracted code as `<details class="contender">` blocks."""
    meta = SCENARIO_BY_KEY[scenario_key]
    loaded = bench.load_results() if data is None else data
    if loaded is None:
        return "> *No benchmark snapshot found (`bench/results.json`).*"

    blocks: list[str] = []
    for name, info in bench.ordered_adapters(loaded):
        if scenario_key not in info["scenarios"]:
            continue
        sc = info["scenarios"][scenario_key]
        adapter_path = adapter_path_for(scenario_key, name)
        adapter_href = rel_link(src, adapter_path)
        label = info["label"]
        stats_line = _contender_stats_line(name, info, scenario_key, adapter_path, adapter_href)
        if sc.get("not_available"):
            blocks.append(
                "\n".join(
                    (
                        f'<details class="contender" data-label="{label}" markdown="1">',
                        f"<summary>{label} (not available)</summary>",
                        "",
                        stats_line,
                        "",
                        "</details>",
                    )
                )
            )
            continue
        methods = _methods_for(meta, scenario_key, name)
        helpers = meta.pgdorm_helpers if name == "pgdorm" else ()
        code = _extract_adapter_snippets(
            adapter_path,
            helper_names=helpers,
            method_names=methods,
        )
        fence_title = f"bench/adapters/{adapter_path.name}"
        blocks.append(
            "\n".join(
                (
                    f'<details class="contender" data-label="{label}" markdown="1">',
                    f"<summary>{label}</summary>",
                    "",
                    stats_line,
                    "",
                    f'```python title="{fence_title}"',
                    code,
                    "```",
                    "",
                    "</details>",
                )
            )
        )
    return "\n\n".join(blocks)
