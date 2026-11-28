"""Render clean-room A-K x 3-model ORM benchmark tables, featured tile, and SVG chart."""

import json
from html import escape
from pathlib import Path
from typing import Any

from docsgen import bench
from docsgen.paths import DIAGRAMS_DIR, DOCS_DIR, ORM_BENCH_RESULTS, rel_link

_OP_LABELS: dict[str, str] = {
    "A_insert_single": "A · Insert single",
    "B_insert_batch": "B · Insert batch (tx)",
    "C_insert_bulk": "C · Insert bulk",
    "D_filter_large": "D · Filter large (200)",
    "E_filter_small": "E · Filter small (20)",
    "F_get_pk": "F · Get by PK",
    "G_filter_dicts": "G · Filter dicts (200)",
    "H_filter_tuples": "H · Filter tuples (200)",
    "I_update_whole": "I · Update whole",
    "J_update_partial": "J · Update partial",
    "K_delete": "K · Delete",
}

_SHORT_HEADERS: dict[str, str] = {
    "asyncpg": "asyncpg",
    "pgdorm_prepared": "pgdorm (prep)",
    "pgdorm": "pgdorm",
    "sqlalchemy": "SA 2",
    "sqlmodel": "SQLModel",
    "django": "Django",
    "tortoise": "Tortoise",
    "piccolo": "Piccolo",
    "peewee": "Peewee",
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


def _fmt_ops(v: float) -> str:
    if v >= 100_000:
        return f"{v / 1_000:.0f}k"
    if v >= 10_000:
        return f"{v / 1_000:.1f}k"
    if v >= 1_000:
        return f"{v:,.0f}"
    return f"{v:.1f}"


def chart_files(data: dict[str, Any] | None = None) -> dict[Path, str]:
    loaded = load_results() if data is None else data
    if loaded is None:
        return {}
    rows: list[bench._BarRow] = []
    for name, info in _contenders(loaded):
        gm = float(info["overall_geomean_ops_per_sec"])
        s_gm = float(info["models"]["simple"]["geomean_ops_per_sec"])
        w_gm = float(info["models"]["wide"]["geomean_ops_per_sec"])
        tone = "fast" if name == "pgdorm_prepared" else "pgdorm" if name == "pgdorm" else "peer"
        rows.append(
            bench._BarRow(
                label=info["label"],
                value=gm,
                value_text=f"{_fmt_ops(gm)}/s",
                note=f"S:{_fmt_ops(s_gm)} · W:{_fmt_ops(w_gm)}",
                tone=tone,
            )
        )
    rows.sort(key=lambda r: -r.value)
    pg_prep = loaded["contenders"].get("pgdorm_prepared", {}).get("overall_geomean_ops_per_sec", 0)
    raw_apg = loaded["contenders"].get("asyncpg", {}).get("overall_geomean_ops_per_sec", 0)
    aria = (
        f"Clean-room A-K x 3-model ORM benchmark geometric mean ops/s: "
        f"pgdorm prepared {_fmt_ops(float(pg_prep))} ops/s; "
        f"raw asyncpg floor {_fmt_ops(float(raw_apg))} ops/s"
    )
    svg = bench._render_single_chart(
        aria_label=aria,
        title="External Spec: 11-Op (A-K) x 3-Model Geometric Mean (higher is better)",
        subtitle=(
            "Clean-room tortoise/orm-benchmarks spec · Simple (4 cols), Relations (FK+M2M), "
            "Wide (36 cols) on PG 18"
        ),
        rows=rows,
        footer=(
            "Geometric mean of ops/sec across all 33 workloads (isolated subprocess per contender, "
            "localhost Docker PG 18)."
        ),
    )
    return {DIAGRAMS_DIR / "bench-orm-benchmarks.svg": svg}


def render_featured_tile(src: Path, data: dict[str, Any] | None = None) -> str:
    loaded = load_results() if data is None else data
    if loaded is None:
        return "> *No A-K x 3-model snapshot found (`bench/orm_benchmarks_results.json`).*"

    contenders = loaded["contenders"]
    pg_prep = float(contenders["pgdorm_prepared"]["overall_geomean_ops_per_sec"])
    pg_adhoc = float(contenders["pgdorm"]["overall_geomean_ops_per_sec"])
    peers = [
        (k, float(v["overall_geomean_ops_per_sec"]))
        for k, v in contenders.items()
        if k not in ("pgdorm", "pgdorm_prepared", "asyncpg")
    ]
    best_peer_name, best_peer_gm = max(peers, key=lambda kv: kv[1])
    best_peer_lbl = contenders[best_peer_name]["label"]
    detail_href = rel_link(src, DOCS_DIR / "benchmarks" / "orm-benchmarks.md")
    chart_href = rel_link(src, DIAGRAMS_DIR / "bench-orm-benchmarks.svg")

    pills = [
        ("11 ops (A-K) x 3 models", "primary"),
        (f"pgdorm prep: {_fmt_ops(pg_prep)} ops/s geomean", "ok"),
        (f"ad-hoc: {_fmt_ops(pg_adhoc)} vs {best_peer_lbl}: {_fmt_ops(best_peer_gm)}", "warn"),
        ("Includes raw asyncpg floor", "muted"),
    ]
    pill_html = "".join(
        f'<span class="dorm-pill dorm-pill--{tone}">{escape(txt)}</span>' for txt, tone in pills
    )

    return "\n".join(
        [
            '<article class="dorm-tile dorm-tile--featured" markdown="1">',
            '<div class="dorm-tile__featured-body" markdown="1">',
            '<div class="dorm-tile__kicker">Featured · Third-Party Spec (Clean-Room)</div>',
            "",
            f"### [Standard 11-Op (A\u2013K) \u00d7 3-Model ORM Benchmark]({detail_href})"
            "{ .dorm-tile__link }",
            "",
            f'<div class="dorm-tile__pills">{pill_html}</div>',
            "",
            '<p class="dorm-tile__blurb" markdown="span">'
            "An independent clean-room run of the `tortoise/orm-benchmarks` workload matrix "
            "(Simple, FK/M2M Relations, and 36-column Wide models across single-row CRUD, "
            "batch/bulk inserts, filtered reads, dicts, tuples, updates, and deletes) across "
            "all 7 ORMs plus a raw `asyncpg` driver floor — showing both where `pgdorm` leads "
            "and where single-row localhost ops still trail."
            "</p>",
            "",
            '<div class="dorm-tile__cta" aria-hidden="true">'
            "Open full 33-workload scoreboard, geometric means &amp; honest trade-offs →"
            "</div>",
            "</div>",
            '<div class="dorm-tile__featured-chart" markdown="1">',
            f"![Standard 11-op x 3-model ORM benchmark geometric mean chart]({chart_href})",
            "</div>",
            "</article>",
        ]
    )


def _render_meta(loaded: dict[str, Any]) -> str:
    env = loaded["environment"]
    cfg = loaded["config"]
    ram = f" · {env['ram_gb']} GiB RAM" if env.get("ram_gb") else ""
    libs = " · ".join(
        f"**{info['label']}** `{info['version']}` ({info['driver']})"
        for _, info in _contenders(loaded)
    )
    return "\n".join(
        [
            f"- **Spec:** {loaded['spec']}",
            f"- **Machine:** {env['cpu']} ({env['cpu_cores']} cores{ram}) · "
            f"{env['os']} ({env['arch']})",
            f"- **Runtime:** Python `{env['python']}` · PostgreSQL `{env['postgresql']}`",
            f"- **Dataset:** {cfg['seed_rows']:,} seeded rows/model · "
            f"batch={cfg['batch_size']} · bulk={cfg['bulk_size']} · "
            "isolated subprocess per contender",
            f"- **Contenders:** {libs}",
            f"- **Snapshot:** `{loaded['generated_at']}` · rev `{env.get('vcs_revision', 'n/a')}`",
        ]
    )


def _render_geomean_table(loaded: dict[str, Any]) -> str:
    items = sorted(
        _contenders(loaded),
        key=lambda kv: -float(kv[1]["overall_geomean_ops_per_sec"]),
    )
    raw_gm = float(loaded["contenders"].get("asyncpg", {}).get("overall_geomean_ops_per_sec", 0.0))
    lines = [
        "| Contender | Driver | Simple (4c) | Relations (FK+M2M) | Wide (36c) "
        "| Overall Geomean | % of `asyncpg` |",
        "| :--- | :--- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name, info in items:
        s = float(info["models"]["simple"]["geomean_ops_per_sec"])
        r = float(info["models"]["relations"]["geomean_ops_per_sec"])
        w = float(info["models"]["wide"]["geomean_ops_per_sec"])
        ov = float(info["overall_geomean_ops_per_sec"])
        pct = f"{(ov / raw_gm) * 100:.0f}%" if raw_gm > 0 else "—"
        lbl = f"**{info['label']}**" if name in ("pgdorm", "pgdorm_prepared") else info["label"]
        lines.append(
            f"| {lbl} | `{info['driver']}` | {_fmt_ops(s)} | {_fmt_ops(r)} | {_fmt_ops(w)} "
            f"| **{_fmt_ops(ov)} ops/s** | {pct} |"
        )
    return "\n".join(lines)


def _render_model_table(loaded: dict[str, Any], model: str) -> str:
    contenders = _contenders(loaded)
    # Put ORM contenders first, raw asyncpg floor as the final reference column.
    orm_list = [(k, v) for k, v in contenders if k != "asyncpg"]
    raw_list = [(k, v) for k, v in contenders if k == "asyncpg"]
    cols = [*orm_list, *raw_list]
    header = (
        "| Op (ops/s, higher is better) | "
        + " | ".join(_SHORT_HEADERS.get(k, k) for k, _ in cols)
        + " |"
    )
    sep = "| :--- | " + " | ".join("---:" for _ in cols) + " |"
    lines = [header, sep]

    for op in loaded["op_order"]:
        orm_vals = [float(v["models"][model]["ops"][op]["ops_per_sec"]) for _, v in orm_list]
        best_orm = max(orm_vals) if orm_vals else 0.0
        cells: list[str] = []
        for k, v in cols:
            val = float(v["models"][model]["ops"][op]["ops_per_sec"])
            txt = _fmt_ops(val)
            if k != "asyncpg" and val >= best_orm - 1e-6:
                txt = f"**{txt}**"
            cells.append(txt)
        lines.append(f"| {_OP_LABELS.get(op, op)} | " + " | ".join(cells) + " |")

    # Geometric mean footer row
    orm_gms = [float(v["models"][model]["geomean_ops_per_sec"]) for _, v in orm_list]
    best_gm = max(orm_gms) if orm_gms else 0.0
    gm_cells = []
    for k, v in cols:
        val = float(v["models"][model]["geomean_ops_per_sec"])
        txt = _fmt_ops(val)
        if k != "asyncpg" and val >= best_gm - 1e-6:
            txt = f"**{txt}**"
        gm_cells.append(txt)
    lines.append("| **Geometric Mean** | " + " | ".join(gm_cells) + " |")
    return "\n".join(lines)


def render_section(section: str, data: dict[str, Any] | None = None) -> str:
    loaded = load_results() if data is None else data
    if loaded is None:
        return (
            "> *No A-K x 3-model snapshot found (`bench/orm_benchmarks_results.json`). "
            "Run `uv run --no-sync python -m bench.orm_benchmarks.run`.*"
        )
    if section == "meta":
        return _render_meta(loaded)
    if section == "geomean":
        return _render_geomean_table(loaded)
    if section in ("simple", "relations", "wide"):
        return _render_model_table(loaded, section)
    raise KeyError(f"Unknown bench-orm section: {section!r}")
