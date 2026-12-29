"""Render Package & Wheel Footprint SVG charts, tile card, and breakdown tables."""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from html import escape
from pathlib import Path
from typing import Any

from docsgen import bench
from docsgen.bench_charts import BarRow, ChartSpec, render_single_chart
from docsgen.paths import DIAGRAMS_DIR, DOCS_DIR, FOOTPRINT_RESULTS, rel_link

_MIB = 1024 * 1024


@dataclass(frozen=True, kw_only=True, slots=True)
class FootprintPackage:
    bucket: str
    name: str
    version: str
    wheel_bytes: int
    unpacked_bytes: int


@dataclass(frozen=True, kw_only=True, slots=True)
class FootprintContender:
    key: str
    label: str
    version: str
    driver: str
    package_count: int
    orm_wheel_bytes: int
    driver_wheel_bytes: int
    deps_wheel_bytes: int
    total_wheel_bytes: int
    orm_unpacked_bytes: int
    driver_unpacked_bytes: int
    deps_unpacked_bytes: int
    total_unpacked_bytes: int
    packages: tuple[FootprintPackage, ...]
    import_stmt: str = ""
    import_ms_min: float | None = None
    import_ms_median: float | None = None
    import_instructions_median: int | None = None

    def bytes_for(self, role: str, kind: str) -> int:
        if kind == "wheel":
            table = {
                "orm": self.orm_wheel_bytes,
                "driver": self.driver_wheel_bytes,
                "deps": self.deps_wheel_bytes,
            }
            return table.get(role, self.total_wheel_bytes)
        table = {
            "orm": self.orm_unpacked_bytes,
            "driver": self.driver_unpacked_bytes,
            "deps": self.deps_unpacked_bytes,
        }
        return table.get(role, self.total_unpacked_bytes)


@dataclass(frozen=True, kw_only=True, slots=True)
class FootprintEnv:
    os: str
    arch: str
    python: str
    wheel_tag: str
    vcs_revision: str = "n/a"


@dataclass(frozen=True, kw_only=True, slots=True)
class FootprintSnapshot:
    generated_at: str
    environment: FootprintEnv
    contenders: tuple[FootprintContender, ...]

    def by_key(self, key: str) -> FootprintContender:
        for c in self.contenders:
            if c.key == key:
                return c
        raise KeyError(key)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> FootprintSnapshot:
        raw_env = data["environment"]
        env = FootprintEnv(
            os=str(raw_env["os"]),
            arch=str(raw_env["arch"]),
            python=str(raw_env["python"]),
            wheel_tag=str(raw_env["wheel_tag"]),
            vcs_revision=str(raw_env.get("vcs_revision", "n/a")),
        )
        raw_contenders: Mapping[str, Mapping[str, Any]] = data["contenders"]
        order: list[str] = list(data.get("contender_order", raw_contenders.keys()))
        contenders = tuple(
            FootprintContender(
                key=k,
                label=str(info["label"]),
                version=str(info["version"]),
                driver=str(info["driver"]),
                package_count=int(info["package_count"]),
                orm_wheel_bytes=int(info["orm_wheel_bytes"]),
                driver_wheel_bytes=int(info["driver_wheel_bytes"]),
                deps_wheel_bytes=int(info["deps_wheel_bytes"]),
                total_wheel_bytes=int(info["total_wheel_bytes"]),
                orm_unpacked_bytes=int(info["orm_unpacked_bytes"]),
                driver_unpacked_bytes=int(info["driver_unpacked_bytes"]),
                deps_unpacked_bytes=int(info["deps_unpacked_bytes"]),
                total_unpacked_bytes=int(info["total_unpacked_bytes"]),
                import_stmt=str(info.get("import_stmt", "")),
                import_ms_min=(
                    float(info["import_ms_min"]) if info.get("import_ms_min") is not None else None
                ),
                import_ms_median=(
                    float(info["import_ms_median"])
                    if info.get("import_ms_median") is not None
                    else None
                ),
                import_instructions_median=(
                    int(info["import_instructions_median"])
                    if info.get("import_instructions_median") is not None
                    else None
                ),
                packages=tuple(
                    FootprintPackage(
                        bucket=str(p["bucket"]),
                        name=str(p["name"]),
                        version=str(p["version"]),
                        wheel_bytes=int(p["wheel_bytes"]),
                        unpacked_bytes=int(p["unpacked_bytes"]),
                    )
                    for p in info["packages"]
                ),
            )
            for k in order
            if k in raw_contenders
            for info in (raw_contenders[k],)
        )
        return cls(generated_at=str(data["generated_at"]), environment=env, contenders=contenders)


def load_results(path: Path = FOOTPRINT_RESULTS) -> FootprintSnapshot | None:
    if not path.is_file():
        return None
    data: Any = json.loads(path.read_text(encoding="utf-8"))
    return FootprintSnapshot.from_dict(data) if isinstance(data, dict) else None


def _resolve_snapshot(
    data: FootprintSnapshot | Mapping[str, Any] | None,
) -> FootprintSnapshot | None:
    if data is None:
        return load_results()
    if isinstance(data, FootprintSnapshot):
        return data
    return FootprintSnapshot.from_dict(data)


def _mib(n_bytes: int) -> float:
    return n_bytes / _MIB


def _fmt_mib(n_bytes: int) -> str:
    return f"{_mib(n_bytes):.2f} MiB"


def _fmt_pkgs(count: int) -> str:
    return f"{count} package" if count == 1 else f"{count} packages"


def _breakdown(info: FootprintContender, kind: str) -> str:
    parts = (("ORM", "orm"), ("Driver", "driver"), ("Deps", "deps"))
    return " + ".join(f"{name} {_fmt_mib(info.bytes_for(role, kind))}" for name, role in parts)


def _build_rows(contenders: tuple[FootprintContender, ...], *, kind: str) -> list[BarRow]:
    rows: list[BarRow] = []
    for info in contenders:
        driver = info.bytes_for("driver", kind)
        deps = info.bytes_for("deps", kind)
        total = info.bytes_for("total", kind)
        rows.append(
            BarRow(
                label=info.label,
                value=_mib(total),
                server_value=_mib(driver),
                network_value=_mib(deps),
                value_text=_fmt_mib(total),
                note=f"{info.driver} · {_fmt_pkgs(info.package_count)}",
                tone="pgdorm" if info.key == "pgdorm" else "peer",
                tooltip=(
                    f"{info.label} ({info.driver}): {_fmt_mib(total)} — "
                    f"{_breakdown(info, kind)} ({_fmt_pkgs(info.package_count)})"
                ),
            )
        )
    rows.sort(key=lambda r: r.value)
    return rows


def _build_import_rows(contenders: tuple[FootprintContender, ...]) -> list[BarRow]:
    rows: list[BarRow] = []
    for info in contenders:
        if info.import_ms_median is None:
            continue
        instr = (
            bench.fmt_instr(info.import_instructions_median)
            if info.import_instructions_median is not None
            else "n/a"
        )
        rows.append(
            BarRow(
                label=info.label,
                value=info.import_ms_median,
                value_text=f"{info.import_ms_median:.1f} ms",
                note=f"{instr} instr",
                tone="pgdorm" if info.key == "pgdorm" else "peer",
                tooltip=(
                    f"{info.label} (`{info.import_stmt}`): "
                    f"{info.import_ms_median:.1f} ms med ({info.import_ms_min:.1f} ms min), "
                    f"{instr} instructions"
                ),
            )
        )
    rows.sort(key=lambda r: r.value)
    return rows


def chart_files(data: FootprintSnapshot | Mapping[str, Any] | None = None) -> dict[Path, str]:
    loaded = _resolve_snapshot(data)
    if loaded is None:
        return {}
    env = loaded.environment
    footer = (
        f"Metric: MiB (lower is better) · uv.lock wheels + universal pgdorm wheel · "
        f"Python {env.python} ({env.arch})"
    )
    pg = loaded.by_key("pgdorm")
    n_orms = len(loaded.contenders)
    out = {
        DIAGRAMS_DIR / "bench-footprint-wheel.svg": render_single_chart(
            ChartSpec(
                aria_label=(
                    f"Compressed wheel download footprint across {n_orms} Python ORMs "
                    "(MiB, lower is better): "
                    f"pgdorm {_fmt_mib(pg.total_wheel_bytes)} required install "
                    "(pure-Python wheel + psycopg[binary] + deps)"
                ),
                title="Compressed Wheel Footprint — Required Install (MiB, lower is better)",
                subtitle="ORM + PG driver + required transitive dependencies",
                id_prefix="bench-footprint-wheel",
                legend_labels=("ORM", "PG Driver", "Deps"),
                footer=footer,
            ),
            _build_rows(loaded.contenders, kind="wheel"),
        ),
        DIAGRAMS_DIR / "bench-footprint-unpacked.svg": render_single_chart(
            ChartSpec(
                aria_label=(
                    f"Unpacked on-disk install footprint across {n_orms} Python ORMs "
                    "(MiB, lower is better): "
                    f"pgdorm {_fmt_mib(pg.total_unpacked_bytes)} total"
                ),
                title=(
                    "Unpacked On-Disk Install Footprint — Required Install (MiB, lower is better)"
                ),
                subtitle="Installed site-packages bytes without .pyc",
                id_prefix="bench-footprint-unpacked",
                legend_labels=("ORM", "PG Driver", "Deps"),
                footer=footer,
            ),
            _build_rows(loaded.contenders, kind="unpacked"),
        ),
    }
    imp_rows = _build_import_rows(loaded.contenders)
    if imp_rows:
        out[DIAGRAMS_DIR / "bench-footprint-import.svg"] = render_single_chart(
            ChartSpec(
                aria_label=(
                    f"Cold-process import startup time across {n_orms} Python ORMs "
                    "(ms, lower is better)"
                ),
                title="Cold-Process Import Startup — Fresh Interpreter (ms, lower is better)",
                subtitle=(
                    "Median of 5 fresh Python subprocesses importing ORM + PG async/driver stack"
                ),
                id_prefix="bench-footprint-import",
                footer=(
                    f"Metric: ms + hardware instructions retired · Python {env.python} ({env.arch})"
                ),
            ),
            imp_rows,
        )
    return out


def render_tile(src: Path) -> str:
    loaded = load_results()
    if loaded is None:
        return ""
    pg = loaded.by_key("pgdorm")
    smallest = min(loaded.contenders, key=lambda c: c.total_wheel_bytes)
    detail_href = rel_link(src, DOCS_DIR / "benchmarks" / "package-footprint.md")
    chart_href = rel_link(src, DIAGRAMS_DIR / "bench-footprint-wheel.svg")
    pills = [
        ("Lower MiB is better", "primary"),
        (
            f"pgdorm: {_fmt_mib(pg.total_wheel_bytes)} wheel · "
            f"{_fmt_mib(pg.total_unpacked_bytes)} unpacked",
            "ok",
        ),
        (
            f"Smallest wheel: {smallest.label} ({_fmt_mib(smallest.total_wheel_bytes)})",
            "muted",
        ),
    ]
    pill_html = "".join(
        f'<span class="dorm-pill dorm-pill--{tone}">{escape(txt)}</span>' for txt, tone in pills
    )
    n_orms = len(loaded.contenders)
    return "\n".join(
        [
            '<article class="dorm-tile" markdown="1">',
            '<div class="dorm-tile__kicker">Install Footprint · Dependency Hygiene</div>',
            "",
            f"### [Package & Wheel Footprint ({n_orms} Python ORMs)]"
            f"({detail_href}){{ .dorm-tile__link }}",
            "",
            f'<div class="dorm-tile__pills">{pill_html}</div>',
            "",
            '<div class="dorm-tile__chart" markdown="1">',
            f"![Package and wheel download footprint across {n_orms} Python ORMs]({chart_href})",
            "</div>",
            "",
            '<p class="dorm-tile__blurb" markdown="span">'
            "Compares compressed `.whl` downloads, unpacked site-packages bytes, and transitive "
            f"package counts for the required PostgreSQL install across all {n_orms} Python ORMs "
            "+ drivers."
            "</p>",
            "",
            '<div class="dorm-tile__cta" aria-hidden="true">'
            "Open wheel &amp; disk breakdown + full package lists →"
            "</div>",
            "</article>",
        ]
    )


def _render_meta(loaded: FootprintSnapshot) -> str:
    env = loaded.environment
    return "\n".join(
        [
            "- **Method:** Compressed wheel sizes come from `uv.lock` (matching active platform "
            "tags and PEP 508 markers) plus a freshly built pure-Python universal wheel "
            "(`uv build --wheel`) for `pgdorm`; unpacked sizes sum installed "
            "package files excluding `__pycache__`/`.pyc`.",
            f"- **Environment:** {env.os} ({env.arch}) · Python `{env.python}` · "
            f"wheel tag `{env.wheel_tag}`",
            f"- **Snapshot:** `{loaded.generated_at}` · rev `{env.vcs_revision}`",
        ]
    )


def _render_summary(loaded: FootprintSnapshot) -> str:
    rows = sorted(loaded.contenders, key=lambda c: c.total_wheel_bytes)
    lines = [
        "| ORM | PG Driver | ORM Wheel | Driver Wheel | Transitive Deps "
        "| **Total Wheel** | **Total Unpacked** | Packages |",
        "| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for info in rows:
        lbl = f"**{info.label}**" if info.key == "pgdorm" else info.label
        name = f"{lbl} `{info.version}`"
        lines.append(
            f"| {name} | {info.driver} "
            f"| {_fmt_mib(info.orm_wheel_bytes)} "
            f"| {_fmt_mib(info.driver_wheel_bytes)} "
            f"| {_fmt_mib(info.deps_wheel_bytes)} "
            f"| **{_fmt_mib(info.total_wheel_bytes)}** "
            f"| {_fmt_mib(info.total_unpacked_bytes)} "
            f"| {info.package_count} |"
        )
    return "\n".join(lines)


def _render_packages(loaded: FootprintSnapshot) -> str:
    blocks: list[str] = []
    for info in sorted(loaded.contenders, key=lambda c: c.total_wheel_bytes):
        blocks.append(
            f"### {info.label} `{info.version}` ({info.driver}) — "
            f"{_fmt_mib(info.total_wheel_bytes)} wheel · "
            f"{_fmt_mib(info.total_unpacked_bytes)} unpacked · "
            f"{_fmt_pkgs(info.package_count)}"
        )
        blocks.append("")
        blocks.append("| Role | Package | Version | Wheel | Unpacked |")
        blocks.append("| :--- | :--- | :--- | ---: | ---: |")
        for pkg in info.packages:
            blocks.append(
                f"| `{pkg.bucket}` | `{pkg.name}` | `{pkg.version}` "
                f"| {bench.fmt_bytes(pkg.wheel_bytes)} "
                f"| {bench.fmt_bytes(pkg.unpacked_bytes)} |"
            )
        blocks.append("")
    return "\n".join(blocks).rstrip()


def _render_import_table(loaded: FootprintSnapshot) -> str:
    rows = [c for c in loaded.contenders if c.import_ms_median is not None]
    if not rows:
        return (
            "> *Run `uv run --no-sync python -m bench.footprint` to populate cold-import numbers.*"
        )
    rows.sort(key=lambda c: c.import_ms_median or 0.0)
    lines = [
        "| ORM | Cold Import Statement | Median ms | Min ms | Retired Instructions |",
        "| :--- | :--- | ---: | ---: | ---: |",
    ]
    for info in rows:
        lbl = f"**{info.label}**" if info.key == "pgdorm" else info.label
        instr = (
            bench.fmt_instr(info.import_instructions_median)
            if info.import_instructions_median is not None
            else "n/a"
        )
        lines.append(
            f"| {lbl} `{info.version}` | `{info.import_stmt}` | "
            f"**{info.import_ms_median:.1f} ms** | {info.import_ms_min:.1f} ms | {instr} |"
        )
    return "\n".join(lines)


def render_section(kind: str, data: FootprintSnapshot | Mapping[str, Any] | None = None) -> str:
    loaded = _resolve_snapshot(data)
    if loaded is None:
        return "> *Run `uv run --no-sync python -m bench.footprint` to populate footprint tables.*"
    if kind == "meta":
        return _render_meta(loaded)
    if kind == "summary":
        return _render_summary(loaded)
    if kind == "import":
        return _render_import_table(loaded)
    if kind == "packages":
        return _render_packages(loaded)
    raise ValueError(f"Unknown bench-footprint section {kind!r}")
