"""Render upstream tortoise/orm-benchmarks SVG charts, featured tile, and dive-deeper tables."""

import json
from html import escape
from pathlib import Path
from typing import Any

from docsgen import bench
from docsgen.paths import DIAGRAMS_DIR, DOCS_DIR, ORM_BENCH_RESULTS, rel_link

_OP_NAMES: dict[str, str] = {
    "A": "A · Insert single",
    "B": "B · Insert batch (tx)",
    "C": "C · Insert bulk",
    "D": "D · Filter large",
    "E": "E · Filter small (20)",
    "F": "F · Get by PK",
    "G": "G · Filter dicts",
    "H": "H · Filter tuples",
    "I": "I · Update whole",
    "J": "J · Update partial",
    "K": "K · Delete",
}

_SHORT_HEADERS: dict[str, str] = {
    "pgdorm": "pgdorm",
    "pgdorm_prepared": "pgdorm (pipe)",
    "tortoise": "Tortoise",
    "piccolo": "Piccolo",
    "django": "Django",
    "peewee": "Peewee",
    "sqlalchemy_async": "SA 2",
    "sqlmodel": "SQLModel",
}


def load_results(path: Path = ORM_BENCH_RESULTS) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    data: Any = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return None
    return data


def _contenders(loaded: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    order: list[str] = loaded.get("contender_order", list(loaded.get("contenders", {})))
    raw: dict[str, dict[str, Any]] = loaded["contenders"]
    return [(k, raw[k]) for k in order if k in raw]


def _fmt_rate(v: float) -> str:
    if v >= 1_000_000:
        return f"{v / 1_000_000:.2f}M"
    if v >= 100_000:
        return f"{v / 1_000:.0f}k"
    if v >= 10_000:
        return f"{v / 1_000:.1f}k"
    if v >= 1_000:
        return f"{v:,.0f}"
    return f"{v:.0f}"


def _tone(name: str) -> str:
    if name == "pgdorm_prepared":
        return "fast"
    if name == "pgdorm":
        return "pgdorm"
    return "peer"


def _short_label(name: str, info: dict[str, Any]) -> str:
    if name == "pgdorm_prepared":
        return "pgdorm (prep+pipe)"
    if name == "sqlalchemy_async":
        return "SQLAlchemy 2"
    return str(info["label"])


def chart_files(data: dict[str, Any] | None = None) -> dict[Path, str]:
    loaded = load_results() if data is None else data
    if loaded is None:
        return {}
    contenders = _contenders(loaded)
    cfg = loaded["config"]
    commit = loaded.get("upstream_commit", "")
    footer_base = (
        f"Metric: rows/sec (higher is better) · upstream tortoise/orm-benchmarks ({commit}) · "
        f"ITERATIONS={cfg['iterations']}, CONCURRENTS={cfg['concurrents']}, PG 18"
    )
    out: dict[Path, str] = {}

    # 1. Hero chart: Overall Geometric Mean across all 33 workloads (Test 1 + Test 2 + Test 3)
    rows_overall: list[bench._BarRow] = []
    for name, info in contenders:
        gm = float(info["overall_geomean_rows_per_sec"])
        t1 = float(info["tests"]["test_1"]["geomean_rows_per_sec"])
        t3 = float(info["tests"]["test_3"]["geomean_rows_per_sec"])
        rows_overall.append(
            bench._BarRow(
                label=_short_label(name, info),
                value=gm,
                value_text=f"{_fmt_rate(gm)} rows/s",
                note=f"T1:{_fmt_rate(t1)} · T3:{_fmt_rate(t3)}",
                tone=_tone(name),
            )
        )
    rows_overall.sort(key=lambda r: -r.value)
    pg_p = float(loaded["contenders"]["pgdorm_prepared"]["overall_geomean_rows_per_sec"])
    pg_s = float(loaded["contenders"]["pgdorm"]["overall_geomean_rows_per_sec"])
    out[DIAGRAMS_DIR / "bench-orm-benchmarks.svg"] = bench._render_single_chart(
        aria_label=(
            f"tortoise/orm-benchmarks overall geometric mean rows/sec (higher is better): "
            f"pgdorm prepared+pipe {_fmt_rate(pg_p)}, pgdorm standard {_fmt_rate(pg_s)}"
        ),
        title="Overall Geometric Mean — 33 Workloads (rows/sec, higher is better)",
        subtitle=(
            "Upstream tortoise/orm-benchmarks (Tests 1-3 x Ops A-K) executed verbatim on PG 18"
        ),
        rows=rows_overall,
        footer=footer_base,
    )

    # 2. Dual chart: Test 1 Simple (4 cols) vs Test 3 Wide (35 cols)
    rows_models: list[bench._DualBarRow] = []
    for name, info in contenders:
        t1 = float(info["tests"]["test_1"]["geomean_rows_per_sec"])
        t3 = float(info["tests"]["test_3"]["geomean_rows_per_sec"])
        rows_models.append(
            bench._DualBarRow(
                label=_short_label(name, info),
                left_value=t1,
                left_text=f"{_fmt_rate(t1)}/s",
                right_value=t3,
                right_text=f"{_fmt_rate(t3)}/s",
                tone=_tone(name),
            )
        )
    rows_models.sort(key=lambda r: -r.left_value)
    out[DIAGRAMS_DIR / "bench-orm-models.svg"] = bench._render_dual_chart(
        aria_label=(
            "Geometric mean rows/sec by model width: Test 1 Simple (4 columns) vs "
            "Test 3 Wide (35 columns with JSONB and Numeric), higher is better"
        ),
        title="By Model Width — Simple 4-Col vs. Wide 35-Col (rows/sec, higher is better)",
        subtitle="Geometric mean across all 11 operations (A-K) per model complexity",
        left_heading="Test 1: Simple (4 cols)",
        right_heading="Test 3: Wide (35 cols + JSONB)",
        rows=rows_models,
        footer=footer_base,
    )

    # 3. Dual chart: Writes (A-C) vs Reads (D-F)
    rows_wr: list[bench._DualBarRow] = []
    for name, info in contenders:
        fam = info["family_geomean_rows_per_sec"]
        wr = float(fam["writes"])
        rd = float(fam["reads"])
        rows_wr.append(
            bench._DualBarRow(
                label=_short_label(name, info),
                left_value=wr,
                left_text=f"{_fmt_rate(wr)}/s",
                right_value=rd,
                right_text=f"{_fmt_rate(rd)}/s",
                tone=_tone(name),
            )
        )
    rows_wr.sort(key=lambda r: -r.right_value)
    out[DIAGRAMS_DIR / "bench-orm-writes-reads.svg"] = bench._render_dual_chart(
        aria_label=(
            "Geometric mean rows/sec for Writes (ops A-C) and Reads (ops D-F), higher is better"
        ),
        title="Operation Families — Writes (A-C) vs. Reads (D-F) (rows/sec, higher is better)",
        subtitle="Geometric mean across all 3 models (Test 1 + Test 2 + Test 3)",
        left_heading="Writes (A single, B tx, C bulk)",
        right_heading="Reads (D large, E small, F PK)",
        rows=rows_wr,
        footer=footer_base,
    )

    # 4. Dual chart: Raw Projections (G-H) vs In-Tx Mutations (I-K)
    rows_pm: list[bench._DualBarRow] = []
    for name, info in contenders:
        fam = info["family_geomean_rows_per_sec"]
        pr = float(fam["projections"])
        mu = float(fam["mutations"])
        rows_pm.append(
            bench._DualBarRow(
                label=_short_label(name, info),
                left_value=pr,
                left_text=f"{_fmt_rate(pr)}/s",
                right_value=mu,
                right_text=f"{_fmt_rate(mu)}/s",
                tone=_tone(name),
            )
        )
    rows_pm.sort(key=lambda r: -r.right_value)
    out[DIAGRAMS_DIR / "bench-orm-proj-mut.svg"] = bench._render_dual_chart(
        aria_label=(
            "Geometric mean rows/sec for Projections (ops G-H) and Mutations (ops I-K), "
            "higher is better"
        ),
        title=(
            "Operation Families — Projections (G-H) vs. Mutations (I-K) "
            "(rows/sec, higher is better)"
        ),
        subtitle=(
            "Sequential in-tx loops (pgdorm) vs 1-RTT pipelining (pgdorm prep+pipe) vs peers"
        ),
        left_heading="Projections (G dicts, H tuples)",
        right_heading="Mutations (I whole, J part, K del)",
        rows=rows_pm,
        footer=footer_base,
    )

    return out


def render_featured_tile(src: Path, data: dict[str, Any] | None = None) -> str:
    loaded = load_results() if data is None else data
    if loaded is None:
        return (
            "> *No upstream orm-benchmarks snapshot found (`bench/orm_benchmarks_results.json`).*"
        )

    contenders = loaded["contenders"]
    pg_prep = float(contenders["pgdorm_prepared"]["overall_geomean_rows_per_sec"])
    pg_std = float(contenders["pgdorm"]["overall_geomean_rows_per_sec"])
    peers = [
        (k, float(v["overall_geomean_rows_per_sec"]))
        for k, v in contenders.items()
        if k not in ("pgdorm", "pgdorm_prepared")
    ]
    best_peer_key, best_peer_gm = max(peers, key=lambda kv: kv[1])
    best_peer_lbl = contenders[best_peer_key]["label"]
    detail_href = rel_link(src, DOCS_DIR / "benchmarks" / "orm-benchmarks.md")
    chart_href = rel_link(src, DIAGRAMS_DIR / "bench-orm-benchmarks.svg")

    pills = [
        ("Higher rows/s is better", "primary"),
        (f"pgdorm: {_fmt_rate(pg_std)} / {_fmt_rate(pg_prep)} (pipe)", "ok"),
        (f"Best peer ({best_peer_lbl}): {_fmt_rate(best_peer_gm)}", "muted"),
        ("Upstream peer code verbatim", "warn"),
    ]
    pill_html = "".join(
        f'<span class="dorm-pill dorm-pill--{tone}">{escape(txt)}</span>' for txt, tone in pills
    )

    return "\n".join(
        [
            '<article class="dorm-tile dorm-tile--featured" markdown="1">',
            '<div class="dorm-tile__featured-body" markdown="1">',
            '<div class="dorm-tile__kicker">'
            "Featured · Third-Party Suite (tortoise/orm-benchmarks)</div>",
            "",
            f"### [External ORM Benchmarks (11 Ops \u00d7 3 Models)]({detail_href})"
            "{ .dorm-tile__link }",
            "",
            f'<div class="dorm-tile__pills">{pill_html}</div>',
            "",
            '<p class="dorm-tile__blurb" markdown="span">'
            "Runs the **verbatim upstream peer suites** from `tortoise/orm-benchmarks` "
            "(Tortoise, Piccolo, SQLAlchemy 2, SQLModel, Peewee, Django) alongside `pgdorm` on "
            "PostgreSQL 18 at 10 concurrent coroutines — measuring **throughput in rows/sec "
            "(higher is better)** across 33 CRUD workloads, from single inserts to wide 35-column "
            "JSONB scans."
            "</p>",
            "",
            '<div class="dorm-tile__cta" aria-hidden="true">'
            "Explore all 4 breakdown charts &amp; honest trade-offs →"
            "</div>",
            "</div>",
            '<div class="dorm-tile__featured-chart" markdown="1">',
            f"![tortoise/orm-benchmarks overall geometric mean rows/sec chart]({chart_href})",
            "</div>",
            "</article>",
        ]
    )


def _render_meta(loaded: dict[str, Any]) -> str:
    env = loaded["environment"]
    cfg = loaded["config"]
    ram = f" · {env['ram_gb']} GiB RAM" if env.get("ram_gb") else ""
    upstream_url = loaded.get("upstream_repo", "https://github.com/tortoise/orm-benchmarks")
    commit = loaded.get("upstream_commit", "n/a")
    libs = " · ".join(
        f"**{info['label']}** `{info['version']}` ({info['driver']})"
        for _, info in _contenders(loaded)
    )
    return "\n".join(
        [
            f"- **Upstream suite:** [`tortoise/orm-benchmarks`]({upstream_url}) @ `{commit}` "
            "(peer ORMs executed verbatim; `pgdorm` via `bench/orm_benchmarks/pgdorm_bench.py`)",
            "- **Metric:** Throughput in **rows/sec** (**higher is better**), summarized via "
            "geometric mean across all 11 operations (A\u2013K) \u00d7 3 model schemas",
            f"- **Parameters:** `ITERATIONS={cfg['iterations']}` · "
            f"`CONCURRENTS={cfg['concurrents']}` (async ORMs run 10 concurrent coroutines; "
            "sync Django/Peewee run sequentially as configured upstream)",
            f"- **Machine:** {env['cpu']} ({env['cpu_cores']} cores{ram}) · "
            f"{env['os']} ({env['arch']})",
            f"- **Runtime:** Python `{env['python']}` · PostgreSQL `{env['postgresql']}`",
            f"- **Libraries:** {libs}",
            f"- **Snapshot:** `{loaded['generated_at']}` · rev `{env.get('vcs_revision', 'n/a')}`",
        ]
    )


def _render_raw_test_table(loaded: dict[str, Any], test_key: str) -> str:
    cols = _contenders(loaded)
    header = (
        "| Op (rows/s, higher is better) | "
        + " | ".join(_SHORT_HEADERS.get(k, k) for k, _ in cols)
        + " |"
    )
    sep = "| :--- | " + " | ".join("---:" for _ in cols) + " |"
    lines = [header, sep]

    for op in loaded["op_order"]:
        best = max(float(v["tests"][test_key]["ops"][op]) for _, v in cols)
        cells = []
        for _, v in cols:
            val = float(v["tests"][test_key]["ops"][op])
            txt = _fmt_rate(val)
            cells.append(f"**{txt}**" if val >= best - 1e-6 else txt)
        lines.append(f"| {_OP_NAMES.get(op, op)} | " + " | ".join(cells) + " |")

    best_gm = max(float(v["tests"][test_key]["geomean_rows_per_sec"]) for _, v in cols)
    gm_cells = []
    for _, v in cols:
        val = float(v["tests"][test_key]["geomean_rows_per_sec"])
        txt = _fmt_rate(val)
        gm_cells.append(f"**{txt}**" if val >= best_gm - 1e-6 else txt)
    lines.append("| **Geometric Mean** | " + " | ".join(gm_cells) + " |")
    return "\n".join(lines)


def _render_raw_drawers(loaded: dict[str, Any]) -> str:
    titles = (
        ("test_1", "Test 1 · Simple model (4 columns) — raw rows/sec per operation (A\u2013K)"),
        (
            "test_2",
            "Test 2 · Relations model (self-FK + M2M) — raw rows/sec per operation (A\u2013K)",
        ),
        (
            "test_3",
            "Test 3 · Wide model (35 columns + JSONB/Numeric) — raw rows/sec (A\u2013K)",
        ),
    )
    parts: list[str] = []
    for tk, summary in titles:
        parts.append(
            "\n".join(
                (
                    '<details class="wire" markdown="1">',
                    f"<summary>{summary}</summary>",
                    "",
                    _render_raw_test_table(loaded, tk),
                    "",
                    "</details>",
                )
            )
        )
    return "\n\n".join(parts)


def render_section(section: str, data: dict[str, Any] | None = None) -> str:
    loaded = load_results() if data is None else data
    if loaded is None:
        return (
            "> *No upstream orm-benchmarks snapshot found (`bench/orm_benchmarks_results.json`). "
            "Run `uv run --no-sync python -m bench.orm_benchmarks.run`.*"
        )
    if section == "meta":
        return _render_meta(loaded)
    if section == "raw-drawers":
        return _render_raw_drawers(loaded)
    raise KeyError(f"Unknown bench-orm section: {section!r}")
