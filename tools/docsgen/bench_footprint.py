"""Render Package & Wheel Footprint SVG charts, tile card, and breakdown tables."""

import json
from html import escape
from pathlib import Path
from typing import Any

from docsgen import bench
from docsgen.bench_charts import DualBarRow, render_dual_chart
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


def extras_text(info: dict[str, Any], *, kind: str = "wheel") -> str:
    """`+2.56 MiB [pydantic]` for opt-in extras, which never count toward the required install."""
    extra_b = int(info.get(f"extras_{kind}_bytes", 0))
    return f"+{_fmt_mib(extra_b)} [{info['extras_label']}]" if extra_b else ""


def _breakdown(info: dict[str, Any], kind: str) -> str:
    parts = (("ORM", "orm"), ("Driver", "driver"), ("Deps", "deps"))
    return " + ".join(f"{name} {_fmt_mib(int(info[f'{key}_{kind}_bytes']))}" for name, key in parts)


def _fmt_pkgs(count: int) -> str:
    return f"{count} package" if count == 1 else f"{count} packages"


def _build_rows(contenders: list[tuple[str, dict[str, Any]]], *, kind: str) -> list[DualBarRow]:
    rows: list[DualBarRow] = []
    for key, info in contenders:
        base = int(info[f"total_{kind}_bytes"])
        extended = base + int(info.get(f"extras_{kind}_bytes", 0))
        label, pkgs = str(info["label"]), int(info["package_count"])
        extra = extras_text(info, kind=kind)
        total_pkgs = pkgs + int(info.get("extras_package_count", 0))
        rows.append(
            DualBarRow(
                label=label,
                left_value=_mib(base),
                left_text=_fmt_mib(base),
                right_value=_mib(extended),
                right_text=_fmt_mib(extended),
                tone="pgdorm" if key == "pgdorm" else "peer",
                left_tooltip=(
                    f"{label} ({info['driver']}) base: {_fmt_mib(base)} — "
                    f"{_breakdown(info, kind)} ({_fmt_pkgs(pkgs)})"
                ),
                right_tooltip=(
                    f"{label} extended: {_fmt_mib(extended)} — base {extra}"
                    f" ({_fmt_pkgs(total_pkgs)})"
                    if extra
                    else f"{label} extended: {_fmt_mib(extended)} — no opt-in runtime extras"
                ),
            )
        )
    rows.sort(key=lambda r: r.left_value)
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
    left, right = "Base: ORM + PG driver + required deps", "Extended: + opt-in runtime extras"
    return {
        DIAGRAMS_DIR / "bench-footprint-wheel.svg": render_dual_chart(
            aria_label=(
                "Compressed wheel download footprint across 8 Python ORMs, base and extended "
                f"(MiB, lower is better): pgdorm {_fmt_mib(pg['total_wheel_bytes'])} base "
                f"(ORM with built-in driver), {extras_text(pg)} extended"
            ),
            title="Compressed Wheel Footprint — Base vs Extended (MiB, lower is better)",
            subtitle="pgdorm's PG driver is built into its wheel; each panel has its own scale",
            rows=_build_rows(contenders, kind="wheel"),
            id_prefix="bench-footprint-wheel",
            left_heading=left,
            right_heading=right,
            footer=footer,
        ),
        DIAGRAMS_DIR / "bench-footprint-unpacked.svg": render_dual_chart(
            aria_label=(
                "Unpacked on-disk install footprint across 8 Python ORMs, base and extended "
                f"(MiB, lower is better): pgdorm {_fmt_mib(pg['total_unpacked_bytes'])} base, "
                f"{extras_text(pg, kind='unpacked')} extended"
            ),
            title="Unpacked On-Disk Footprint — Base vs Extended (MiB, lower is better)",
            subtitle="Installed bytes without .pyc; each panel has its own scale",
            rows=_build_rows(contenders, kind="unpacked"),
            id_prefix="bench-footprint-unpacked",
            left_heading=left,
            right_heading=right,
            footer=footer,
        ),
    }


def render_tile(src: Path) -> str:
    loaded = load_results()
    if loaded is None:
        return "> *Run `uv run --no-sync python -m bench.footprint` to populate footprint charts.*"
    contenders = loaded["contenders"]
    pg = contenders["pgdorm"]
    smallest_key = min(contenders, key=lambda k: int(contenders[k]["total_wheel_bytes"]))
    smallest = contenders[smallest_key]
    detail_href = rel_link(src, DOCS_DIR / "benchmarks" / "package-footprint.md")
    chart_href = rel_link(src, DIAGRAMS_DIR / "bench-footprint-wheel.svg")
    pills = [
        ("Lower MiB is better", "primary"),
        (f"pgdorm: {_fmt_mib(pg['total_wheel_bytes'])} · {extras_text(pg)} optional", "muted"),
        (f"Smallest: {smallest['label']} ({_fmt_mib(smallest['total_wheel_bytes'])})", "ok"),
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
            "package counts across all 8 ORMs + PostgreSQL drivers, each as a base install "
            "and extended with the ORM's own opt-in runtime extras."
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
        "| **Total Wheel** | **Total Unpacked** | Packages | Optional Extras |",
        "| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | :--- |",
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
            f"| {info['package_count']} | {extras_text(info) or '—'} |"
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
