"""Theme-aware SVG bar chart renderers with 3-part Client / PG Server / Network shading."""

from collections.abc import Sequence
from dataclasses import dataclass
from html import escape, unescape

from docsgen.bench_grid import bar_patterns, compute_grid, render_grid_and_axis

_SANS = '"Source Sans 3",system-ui,-apple-system,"Segoe UI",sans-serif'
_MONO = '"JetBrains Mono",ui-monospace,Menlo,monospace'
_SVG_STYLE = (
    ".b-bg{fill:var(--dorm-d-bg,#fffdf8)}.b-track{fill:var(--dorm-d-panel,#efe9dc);fill-opacity:0.6}"
    ".b-line{stroke:var(--dorm-d-line,#ddd4c4);stroke-width:1}"
    ".b-grid{stroke:var(--dorm-d-line,#d4cab8);stroke-width:1;stroke-dasharray:2 3}"
    ".b-grid-base{stroke:var(--dorm-d-primary,#1e508c);stroke-width:1.4;stroke-dasharray:3 2;"
    "stroke-opacity:0.85}"
    ".b-div{stroke:var(--dorm-d-bg,#fffdf8);stroke-width:1.2;stroke-opacity:0.9}"
    ".b-pgdorm{fill:var(--dorm-d-primary,#1e508c)}.b-fast{fill:var(--dorm-d-ok,#146352)}"
    ".b-peer{fill:var(--dorm-d-muted,#61564c);fill-opacity:0.58}"
    ".b-row{cursor:pointer}.b-row:hover .b-track,.b-row:focus .b-track{fill-opacity:0.78}"
    f".b-h{{font:700 15px {_SANS};fill:var(--dorm-d-ink,#1e1915)}}"
    f".b-s{{font:500 11.5px {_SANS};fill:var(--dorm-d-muted,#61564c)}}"
    f".b-sh,.b-lbl{{font:500 12px {_SANS};fill:var(--dorm-d-ink,#1e1915)}}.b-sh{{font-weight:700}}"
    f".b-lbl-b{{font:700 12px {_SANS};fill:var(--dorm-d-primary,#1e508c)}}"
    f".b-lbl-ok{{font:700 12px {_SANS};fill:var(--dorm-d-ok,#146352)}}"
    f".b-val{{font:600 11px {_MONO};fill:var(--dorm-d-ink,#1e1915)}}"
    f".b-sub{{font:500 10.5px {_MONO};fill:var(--dorm-d-muted,#61564c)}}"
    f".b-axis{{font:500 10px {_MONO};fill:var(--dorm-d-muted,#61564c)}}"
    f".b-axis-base{{font:700 10px {_MONO};fill:var(--dorm-d-primary,#1e508c)}}"
    f".b-pgpct{{font:700 10px {_MONO};fill:var(--dorm-d-ink,#1e1915);paint-order:stroke;"
    "stroke:var(--dorm-d-bg,#fffdf8);stroke-width:3.5px;stroke-linejoin:round;pointer-events:none}"
    "@media (prefers-color-scheme: dark){svg{--dorm-d-bg:#1f1b18;--dorm-d-panel:#28231f;"
    "--dorm-d-ink:#f5efe4;--dorm-d-muted:#a69b8d;--dorm-d-line:#3a332d;--dorm-d-primary:#7eb2e6;"
    "--dorm-d-ok:#56c4a8}}"
)


@dataclass(frozen=True, kw_only=True, slots=True)
class BarRow:
    label: str
    value: float
    value_text: str
    server_value: float = 0.0
    network_value: float = 0.0
    note: str = ""
    tone: str = "peer"
    tooltip: str = ""


@dataclass(frozen=True, kw_only=True, slots=True)
class DualBarRow:
    label: str
    left_value: float
    left_text: str
    right_value: float
    right_text: str
    left_server_value: float = 0.0
    right_server_value: float = 0.0
    left_network_value: float = 0.0
    right_network_value: float = 0.0
    tone: str = "peer"
    left_tooltip: str = ""
    right_tooltip: str = ""


def fmt_duration_ms(ms: float) -> str:
    """Adaptive millisecond precision: 3 decimals for <0.1ms, 2 for <10ms, 1 for <100ms."""
    if ms <= 0.0:
        return "0 ms"
    for bound, fmt in ((0.1, ".3f"), (10.0, ".2f"), (100.0, ".1f")):
        if ms < bound:
            return f"{ms:{fmt}} ms"
    return f"{ms:,.0f} ms"


def _esc(s: str) -> str:
    return escape(unescape(s))


_DEFAULT_LEGEND: tuple[str, str, str] = ("Client", "PG Server", "Network")


@dataclass(frozen=True, kw_only=True, slots=True)
class ChartSpec:
    aria_label: str
    title: str
    subtitle: str
    footer: str
    id_prefix: str = "chart"
    show_values: bool = True
    axis_unit: str = ""
    legend_labels: tuple[str, str, str] = _DEFAULT_LEGEND


def _render_legend(
    id_prefix: str, *, has_network: bool, labels: tuple[str, str, str] = _DEFAULT_LEGEND
) -> list[str]:
    h_url, d_url = f"url(#{id_prefix}-hatch-pgdorm)", f"url(#{id_prefix}-dots-pgdorm)"
    entries: list[tuple[str, str]] = [
        ('class="b-pgdorm"', labels[0]),
        (f'fill="{h_url}"', labels[1]),
    ]
    if has_network:
        entries.append((f'fill="{d_url}"', labels[2]))
    out: list[str] = []
    cx = 20
    for fill_attr, lbl in entries:
        out += [
            f'<rect x="{cx}" y="58" width="12" height="10" rx="2" {fill_attr}/>',
            f'<text x="{cx + 16}" y="67" class="b-s">{_esc(lbl)}</text>',
        ]
        cx += 16 + max(48, len(lbl) * 7 + 16)
    return out


def _bar_svg(
    geom: tuple[float, float, float, int],
    vals: tuple[float, float, float],
    tone: str,
    prefix: str,
    clip_id: str,
    defs: list[str],
) -> list[str]:
    x, y, total_w, bar_h = geom
    val, sv, nv = vals
    tkey = tone if tone in ("fast", "pgdorm") else "peer"
    if (sv <= 0.0 and nv <= 0.0) or val <= 0.0:
        return [
            f'<rect x="{x}" y="{y}" width="{total_w:.1f}" height="{bar_h}" rx="4" '
            f'class="b-{tkey}"/>'
        ]
    cw = total_w * (max(0.0, val - sv - nv) / val)
    sw = total_w * (max(0.0, sv) / val)
    nw = max(0.0, total_w - cw - sw)
    defs.append(
        f'<clipPath id="{clip_id}">'
        f'<rect x="{x}" y="{y}" width="{total_w:.1f}" height="{bar_h}" rx="4"/></clipPath>'
    )
    parts = [f'<g clip-path="url(#{clip_id})">']
    cur = x
    segs = (
        (cw, f'class="b-{tkey}"', 0.0),
        (sw, f'fill="url(#{prefix}-hatch-{tkey})"', sv),
        (nw, f'fill="url(#{prefix}-dots-{tkey})"', nv),
    )
    pct_labels: list[tuple[float, int]] = []
    for seg_w, attr, seg_v in segs:
        if seg_w <= 0.0:
            continue
        if cur > x + 1.0:
            parts.append(
                f'<line x1="{cur:.1f}" y1="{y}" x2="{cur:.1f}" y2="{y + bar_h}" class="b-div"/>'
            )
        parts.append(f'<rect x="{cur:.1f}" y="{y}" width="{seg_w:.1f}" height="{bar_h}" {attr}/>')
        if seg_w >= 34.0 and seg_v > 0.0:
            pct_labels.append((cur + seg_w / 2.0, round((seg_v / val) * 100)))
        cur += seg_w
    parts.append("</g>")
    for mid, pct in pct_labels:
        parts.append(
            f'<text x="{mid:.1f}" y="{y + bar_h / 2 + 3.5:.1f}" '
            f'text-anchor="middle" class="b-pgpct">{pct}%</text>'
        )
    return parts


def _chart_chrome(
    w: int,
    h: int,
    header_info: tuple[str, str, str],
    *,
    has_stacked: bool,
    has_net: bool,
    legend_labels: tuple[str, str, str] = _DEFAULT_LEGEND,
) -> list[str]:
    title, subtitle, prefix = header_info
    divider_y = 78 if has_stacked else 60
    body = [
        f'<rect width="{w}" height="{h}" class="b-bg"/>',
        f'<text x="20" y="28" class="b-h">{_esc(title)}</text>',
        f'<text x="20" y="48" class="b-s">{_esc(subtitle)}</text>',
    ]
    if has_stacked:
        body.extend(_render_legend(prefix, has_network=has_net, labels=legend_labels))
    body.append(f'<line x1="20" y1="{divider_y}" x2="{w - 20}" y2="{divider_y}" class="b-line"/>')
    return body


def _assemble_svg(
    w: int, h: int, aria: str, title: str, sub: str, defs: list[str], body: list[str]
) -> str:
    vb = f'viewBox="0 0 {w} {h}" role="img" aria-label="{_esc(aria)}"'
    header = [
        f'<svg xmlns="http://www.w3.org/2000/svg" {vb}>',
        f"<title>{_esc(title)}</title>",
        f"<desc>{_esc(sub)}</desc>",
        f"<style>\n{_SVG_STYLE}\n</style>",
    ]
    if defs:
        header.append(f"<defs>\n{chr(10).join(defs)}\n</defs>")
    return "\n".join([*header, *body, "</svg>\n"])


def _row_label(x: int, mid_y: float, label: str, tone: str) -> str:
    c = "b-lbl-ok" if tone == "fast" else ("b-lbl-b" if tone == "pgdorm" else "b-lbl")
    return f'<text x="{x}" y="{mid_y:.1f}" text-anchor="end" class="{c}">{escape(label)}</text>'


def _val_svg(x: int, mid_y: float, text: str, *, show: bool, note: str = "") -> str:
    if not show:
        return ""
    sub = f'<tspan class="b-sub" dx="5">({escape(note)})</tspan>' if note else ""
    return f'<text x="{x}" y="{mid_y:.1f}" class="b-val">{escape(text)}{sub}</text>'


def _bar_cell_svg(
    box: tuple[int, int, int, int],
    max_p: float,
    vals: tuple[float, float, float],
    meta: tuple[str, str, str, str, str],
    extras: tuple[str, str, str],
    defs: list[str],
) -> list[str]:
    px, pw, y, bar_h = box
    label, tone, txt, tip, clip_id = meta
    prefix, val_svg, lbl_svg = extras
    fill_w = max(5.0, (vals[0] / max_p) * pw)
    out = ['<g class="b-row">', f"<title>{escape(tip or f'{label}: {txt}')}</title>"]
    if lbl_svg:
        out.append(lbl_svg)
    out += [
        f'<rect x="{px}" y="{y}" width="{pw}" height="{bar_h}" rx="4" class="b-track"/>',
        *_bar_svg((px, y, fill_w, bar_h), vals, tone, prefix, clip_id, defs),
    ]
    if val_svg:
        out.append(val_svg)
    out.append("</g>")
    return out


def _dual_layout(*, show_values: bool, has_stacked: bool) -> tuple[int, int, int, int]:
    if not show_values:
        return 136, 286, 446, 286
    return (132, 165, 445, 165) if has_stacked else (152, 200, 468, 200)


def render_single_chart(spec: ChartSpec, rows: Sequence[BarRow]) -> str:
    has_net = any(r.network_value > 0.0 for r in rows)
    has_stacked = has_net or any(r.server_value > 0.0 for r in rows)
    w, top, row_h, bar_h = 760, (90 if has_stacked else 72), 30, 18
    bar_x, bar_w = (
        (166, 566) if not spec.show_values else ((162, 266) if has_stacked else (178, 340))
    )
    use_grid = not spec.show_values and bool(spec.axis_unit)
    h = top + len(rows) * row_h + 34 + (18 if use_grid else 0)
    raw_max = max((r.value for r in rows), default=1.0) or 1.0
    axis_max, ticks = (
        compute_grid(raw_max, unit_fmt=spec.axis_unit, target_count=5)
        if use_grid
        else (raw_max, ())
    )
    defs = bar_patterns(spec.id_prefix, include_dots=has_net) if has_stacked else []
    body = _chart_chrome(
        w,
        h,
        (spec.title, spec.subtitle, spec.id_prefix),
        has_stacked=has_stacked,
        has_net=has_net,
        legend_labels=spec.legend_labels,
    )
    if use_grid:
        body += render_grid_and_axis(
            (bar_x, bar_w, top - 4, top + len(rows) * row_h - 6),
            axis_max,
            ticks,
            unit_fmt=spec.axis_unit,
            fmt_ms=fmt_duration_ms,
        )
    for idx, row in enumerate(rows):
        y, mid_y = top + idx * row_h, top + idx * row_h + bar_h / 2 + 4
        lbl = _row_label(bar_x - 10, mid_y, row.label, row.tone)
        val = _val_svg(
            bar_x + bar_w + 10, mid_y, row.value_text, show=spec.show_values, note=row.note
        )
        meta = (row.label, row.tone, row.value_text, row.tooltip, f"{spec.id_prefix}-clip-{idx}")
        vals = (row.value, row.server_value, row.network_value)
        body += _bar_cell_svg(
            (bar_x, bar_w, y, bar_h), axis_max, vals, meta, (spec.id_prefix, val, lbl), defs
        )
    body.append(f'<text x="20" y="{h - 10}" class="b-s">{escape(spec.footer)}</text>')
    return _assemble_svg(w, h, spec.aria_label, spec.title, spec.subtitle, defs, body)


def render_dual_chart(
    spec: ChartSpec,
    rows: Sequence[DualBarRow],
    *,
    left_heading: str,
    right_heading: str,
) -> str:
    has_net = any(r.left_network_value > 0.0 or r.right_network_value > 0.0 for r in rows)
    has_stacked = has_net or any(
        r.left_server_value > 0.0 or r.right_server_value > 0.0 for r in rows
    )
    w, top, row_h, bar_h = 760, (110 if has_stacked else 92), 30, 18
    lx, lw, rx, rw = _dual_layout(show_values=spec.show_values, has_stacked=has_stacked)
    use_grid = not spec.show_values and bool(spec.axis_unit)
    h = top + len(rows) * row_h + 34 + (18 if use_grid else 0)
    raw_l = max((r.left_value for r in rows), default=1.0) or 1.0
    raw_r = max((r.right_value for r in rows), default=1.0) or 1.0
    max_l, ticks_l = (
        compute_grid(raw_l, unit_fmt=spec.axis_unit, target_count=4) if use_grid else (raw_l, ())
    )
    max_r, ticks_r = (
        compute_grid(raw_r, unit_fmt=spec.axis_unit, target_count=4) if use_grid else (raw_r, ())
    )
    defs = bar_patterns(spec.id_prefix, include_dots=has_net) if has_stacked else []
    body = _chart_chrome(
        w,
        h,
        (spec.title, spec.subtitle, spec.id_prefix),
        has_stacked=has_stacked,
        has_net=has_net,
        legend_labels=spec.legend_labels,
    )
    heading_y = 97 if has_stacked else 79
    body += [
        f'<text x="{lx}" y="{heading_y}" class="b-sh">{_esc(left_heading)}</text>',
        f'<text x="{rx}" y="{heading_y}" class="b-sh">{_esc(right_heading)}</text>',
    ]
    if use_grid:
        yb = top + len(rows) * row_h - 6
        body += render_grid_and_axis(
            (lx, lw, top - 4, yb), max_l, ticks_l, unit_fmt=spec.axis_unit, fmt_ms=fmt_duration_ms
        ) + render_grid_and_axis(
            (rx, rw, top - 4, yb), max_r, ticks_r, unit_fmt=spec.axis_unit, fmt_ms=fmt_duration_ms
        )
    for idx, row in enumerate(rows):
        y, mid_y = top + idx * row_h, top + idx * row_h + bar_h / 2 + 4
        body.append(_row_label(lx - 10, mid_y, row.label, row.tone))
        lv = (row.left_value, row.left_server_value, row.left_network_value)
        rv = (row.right_value, row.right_server_value, row.right_network_value)
        lm = (
            row.label,
            row.tone,
            row.left_text,
            row.left_tooltip,
            f"{spec.id_prefix}-clip-l-{idx}",
        )
        rm = (
            row.label,
            row.tone,
            row.right_text,
            row.right_tooltip,
            f"{spec.id_prefix}-clip-r-{idx}",
        )
        lval = _val_svg(lx + lw + 6, mid_y, row.left_text, show=spec.show_values)
        rval = _val_svg(rx + rw + 6, mid_y, row.right_text, show=spec.show_values)
        body += _bar_cell_svg((lx, lw, y, bar_h), max_l, lv, lm, (spec.id_prefix, lval, ""), defs)
        body += _bar_cell_svg((rx, rw, y, bar_h), max_r, rv, rm, (spec.id_prefix, rval, ""), defs)
    body.append(f'<text x="20" y="{h - 10}" class="b-s">{escape(spec.footer)}</text>')
    return _assemble_svg(w, h, spec.aria_label, spec.title, spec.subtitle, defs, body)
