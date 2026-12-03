"""Render Package & Wheel Footprint SVG charts, tile card, and breakdown tables."""

import json
from html import escape
from pathlib import Path
from typing import Any

from docsgen import bench
from docsgen.bench_charts import BarRow, render_single_chart
from docsgen.paths import DIAGRAMS_DIR, DOCS_DIR, FOOTPRINT_RESULTS, rel_link

_MIB = 1024 * 1024


def load_results(path: Path = FOOTPRINT_RESULTS) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    data: Any = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else None


def _contenders(loaded: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    order: list[str] = loaded.get("contender_order", list(loaded.get("contenders", {})))
    raw: dict[str, dict[str, Any]] = loaded["contenders"]
    return [(k, raw[k]) for k in order if k in raw]


def _mib(n_bytes: int) -> float:
    return n_bytes / _MIB


def _fmt_mib(n_bytes: int) -> str:
    return f"{_mib(n_bytes):.2f} MiB"


def _fmt_pkgs(count: int) -> str:
    return f"{count} package" if count == 1 else f"{count} packages"


def _breakdown(info: dict[str, Any], kind: str) -> str:
    parts = (("ORM", "orm"), ("Driver", "driver"), ("Deps", "deps"))
    return " + ".join(f"{name} {_fmt_mib(int(info[f'{key}_{kind}_bytes']))}" for name, key in parts)


def _build_rows(contenders: list[tuple[str, dict[str, Any]]], *, kind: str) -> list[BarRow]:
    rows: list[BarRow] = []
    for key, info in contenders:
        orm = int(info[f"orm_{kind}_bytes"])
        driver = int(info[f"driver_{kind}_bytes"])
        deps = int(info[f"deps_{kind}_bytes"])
        total = int(info[f"total_{kind}_bytes"])
        label, pkgs = str(info["label"]), int(info["package_count"])
        rows.append(
            BarRow(
                label=label,
                value=_mib(orm),
                server_value=_mib(driver),
                network_value=_mib(deps),
                value_text=_fmt_mib(total),
                note=f"{info['driver']} · {_fmt_pkgs(pkgs)}",
                tone="pgdorm" if key == "pgdorm" else "peer",
                tooltip=(
                    f"{label} ({info['driver']}): {_fmt_mib(total)} — "
                    f"{_breakdown(info, kind)} ({_fmt_pkgs(pkgs)})"
                ),
            )
        )
    rows.sort(key=lambda r: r.value + r.server_value + r.network_value)
    return rows


def chart_files(data: dict[str, Any] | None = None) -> dict[Path, str]:
    loaded = load_results() if data is None else data
    if loaded is None:
        return {}
    contenders = _contenders(loaded)
    env = loaded["environment"]
    footer = (
        f"Metric: MiB (lower is better) · uv.lock wheels + stripped pgdorm release wheel · "
        f"Python {env['python']} ({env['arch']})"
    )
    pg = loaded["contenders"]["pgdorm"]
    return {
        DIAGRAMS_DIR / "bench-footprint-wheel.svg": render_single_chart(
            aria_label=(
                "Compressed wheel download footprint across 8 Python ORMs (MiB, lower is better): "
                f"pgdorm {_fmt_mib(pg['total_wheel_bytes'])} required install "
                "(ORM with built-in driver)"
            ),
            title="Compressed Wheel Footprint — Required Install (MiB, lower is better)",
            subtitle="ORM + PG driver + required deps (pgdorm's driver is built into its wheel)",
            rows=_build_rows(contenders, kind="wheel"),
            id_prefix="bench-footprint-wheel",
            legend_labels=("ORM", "PG Driver", "Deps"),
            footer=footer,
        ),
        DIAGRAMS_DIR / "bench-footprint-unpacked.svg": render_single_chart(
            aria_label=(
                "Unpacked on-disk install footprint across 8 Python ORMs (MiB, lower is better): "
                f"pgdorm {_fmt_mib(pg['total_unpacked_bytes'])} total"
            ),
            title="Unpacked On-Disk Install Footprint — Required Install (MiB, lower is better)",
            subtitle="Installed site-packages bytes without .pyc",
            rows=_build_rows(contenders, kind="unpacked"),
            id_prefix="bench-footprint-unpacked",
            legend_labels=("ORM", "PG Driver", "Deps"),
            footer=footer,
        ),
    }


def render_tile(src: Path) -> str:
    loaded = load_results()
    if loaded is None:
        return ""
    pg = loaded["contenders"]["pgdorm"]
    smallest = min(
        loaded["contenders"].values(),
        key=lambda c: int(c["total_wheel_bytes"]),
    )
    detail_href = rel_link(src, DOCS_DIR / "benchmarks" / "package-footprint.md")
    chart_href = rel_link(src, DIAGRAMS_DIR / "bench-footprint-wheel.svg")
    pills = [
        ("Lower MiB is better", "primary"),
        (
            f"pgdorm: {_fmt_mib(pg['total_wheel_bytes'])} wheel · "
            f"{_fmt_mib(pg['total_unpacked_bytes'])} unpacked",
            "ok",
        ),
        (
            f"Smallest wheel: {smallest['label']} ({_fmt_mib(smallest['total_wheel_bytes'])})",
            "muted",
        ),
    ]
    pill_html = "".join(
        f'<span class="dorm-pill dorm-pill--{tone}">{escape(txt)}</span>' for txt, tone in pills
    )
    return "\n".join(
        [
            '<article class="dorm-tile" markdown="1">',
            '<div class="dorm-tile__kicker">External Suite · Dependency Hygiene</div>',
            "",
            f"### [Package & Wheel Footprint (8 ORMs)]({detail_href}){{ .dorm-tile__link }}",
            "",
            f'<div class="dorm-tile__pills">{pill_html}</div>',
            "",
            '<div class="dorm-tile__chart" markdown="1">',
            f"![Package and wheel download footprint across 8 Python ORMs]({chart_href})",
            "</div>",
            "",
            '<p class="dorm-tile__blurb" markdown="span">'
            "Compares compressed `.whl` downloads, unpacked site-packages bytes, and transitive "
            "package counts for the required PostgreSQL install across all 8 ORMs + drivers."
            "</p>",
            "",
            '<div class="dorm-tile__cta" aria-hidden="true">'
            "Open wheel &amp; disk breakdown + full package lists →"
            "</div>",
            "</article>",
        ]
    )


def _render_meta(loaded: dict[str, Any]) -> str:
    env = loaded["environment"]
    return "\n".join(
        [
            "- **Method:** Compressed wheel sizes come from `uv.lock` (matching active platform "
            "tags and PEP 508 markers) plus a freshly built stripped release wheel "
            "(`maturin build --release --strip`) for `pgdorm`; unpacked sizes sum installed "
            "package files excluding `__pycache__`/`.pyc`.",
            f"- **Environment:** {env['os']} ({env['arch']}) · Python `{env['python']}` · "
            f"wheel tag `{env['wheel_tag']}`",
            f"- **Snapshot:** `{loaded['generated_at']}` · rev `{env.get('vcs_revision', 'n/a')}`",
        ]
    )


def _render_summary(loaded: dict[str, Any]) -> str:
    rows = sorted(
        _contenders(loaded),
        key=lambda kv: int(kv[1]["total_wheel_bytes"]),
    )
    lines = [
        "| ORM | PG Driver | ORM Wheel | Driver Wheel | Transitive Deps "
        "| **Total Wheel** | **Total Unpacked** | Packages |",
        "| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for key, info in rows:
        lbl = f"**{info['label']}**" if key == "pgdorm" else str(info["label"])
        name = f"{lbl} `{info['version']}`"
        lines.append(
            f"| {name} | {info['driver']} "
            f"| {_fmt_mib(info['orm_wheel_bytes'])} "
            f"| {_fmt_mib(info['driver_wheel_bytes'])} "
            f"| {_fmt_mib(info['deps_wheel_bytes'])} "
            f"| **{_fmt_mib(info['total_wheel_bytes'])}** "
            f"| {_fmt_mib(info['total_unpacked_bytes'])} "
            f"| {info['package_count']} |"
        )
    return "\n".join(lines)


def _render_packages(loaded: dict[str, Any]) -> str:
    blocks: list[str] = []
    for _, info in sorted(_contenders(loaded), key=lambda kv: int(kv[1]["total_wheel_bytes"])):
        blocks.append(
            f"### {info['label']} `{info['version']}` ({info['driver']}) — "
            f"{_fmt_mib(info['total_wheel_bytes'])} wheel · "
            f"{_fmt_mib(info['total_unpacked_bytes'])} unpacked · "
            f"{_fmt_pkgs(int(info['package_count']))}"
        )
        blocks.append("")
        blocks.append("| Role | Package | Version | Wheel | Unpacked |")
        blocks.append("| :--- | :--- | :--- | ---: | ---: |")
        for pkg in info["packages"]:
            blocks.append(
                f"| `{pkg['bucket']}` | `{pkg['name']}` | `{pkg['version']}` "
                f"| {bench.fmt_bytes(pkg['wheel_bytes'])} "
                f"| {bench.fmt_bytes(pkg['unpacked_bytes'])} |"
            )
        blocks.append("")
    return "\n".join(blocks).rstrip()


def render_section(kind: str, data: dict[str, Any] | None = None) -> str:
    loaded = load_results() if data is None else data
    if loaded is None:
        return "> *Run `uv run --no-sync python -m bench.footprint` to populate footprint tables.*"
    if kind == "meta":
        return _render_meta(loaded)
    if kind == "summary":
        return _render_summary(loaded)
    if kind == "packages":
        return _render_packages(loaded)
    raise ValueError(f"Unknown bench-footprint section {kind!r}")
