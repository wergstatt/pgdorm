"""Nice X-axis ticks, vertical gridlines, SVG patterns, and toolbar HTML for benchmark charts."""

import math
from html import escape

_NORM_STEPS: tuple[int, ...] = (25, 50, 100, 200, 250, 500, 1000, 2000, 2500, 5000, 10000, 20000)
_TONE_SPECS: tuple[tuple[str, str, str], ...] = (
    ("pgdorm", "var(--dorm-d-primary,#1e508c)", "0.85"),
    ("fast", "var(--dorm-d-ok,#146352)", "0.85"),
    ("peer", "var(--dorm-d-muted,#61564c)", "0.65"),
)


def fmt_idx(val: float) -> str:
    if val <= 0.0:
        return "0"
    return f"{val:.1f}" if val < 10.0 else f"{round(val):,}"


def bar_patterns(id_prefix: str, *, include_dots: bool) -> list[str]:
    out: list[str] = []
    for key, color, opacity in _TONE_SPECS:
        out.append(
            f'<pattern id="{id_prefix}-hatch-{key}" patternUnits="userSpaceOnUse" '
            f'width="6" height="6" patternTransform="rotate(45)">'
            f'<rect width="6" height="6" fill="{color}" fill-opacity="0.16"/>'
            f'<line x1="0" y1="0" x2="0" y2="6" stroke="{color}" '
            f'stroke-width="2" stroke-opacity="{opacity}"/></pattern>'
        )
        if include_dots:
            out.append(
                f'<pattern id="{id_prefix}-dots-{key}" patternUnits="userSpaceOnUse" '
                f'width="6" height="6">'
                f'<rect width="6" height="6" fill="{color}" fill-opacity="0.10"/>'
                f'<circle cx="2" cy="2" r="1.15" fill="{color}" fill-opacity="0.62"/>'
                f'<circle cx="5" cy="5" r="1.15" fill="{color}" fill-opacity="0.62"/></pattern>'
            )
    return out


def compute_grid(
    max_v: float, *, unit_fmt: str, target_count: int = 5
) -> tuple[float, tuple[float, ...]]:
    """Return ``(axis_max, ticks)`` with clean multiples and a ``100`` baseline when normalized."""
    safe = max(max_v, 1e-6)
    if unit_fmt == "index":
        step = next(
            (s for s in _NORM_STEPS if safe / s <= target_count),
            math.ceil(safe / target_count / 1000.0) * 1000,
        )
        axis_max = float(max(step, math.ceil(safe / step) * step))
        ticks: list[float] = [0.0]
        cur = float(step)
        while cur <= axis_max + 1e-6:
            ticks.append(cur)
            cur += step
        if axis_max > 100.0 and 100.0 not in ticks:
            ticks.append(100.0)
            ticks.sort()
        return axis_max, tuple(ticks)
    raw_step = safe / target_count
    power = 10.0 ** math.floor(math.log10(raw_step))
    norm_step = raw_step / power
    mult = next((m for m in (1.0, 2.0, 2.5, 5.0) if norm_step <= m), 10.0)
    step_f = mult * power
    axis_max = math.ceil(safe / step_f) * step_f
    out: list[float] = []
    cur = 0.0
    while cur <= axis_max + step_f * 1e-4:
        out.append(cur)
        cur += step_f
    return axis_max, tuple(out)


def _fmt_tick_label(val: float, unit_fmt: str, fmt_ms: object) -> str:
    if val <= 0.0:
        return "0"
    if unit_fmt == "index":
        return fmt_idx(val)
    if callable(fmt_ms) and unit_fmt == "ms":
        return str(fmt_ms(val))
    return f"{val:.1f}"


def _tick_anchor(val: float, *, is_last: bool) -> str:
    if val <= 0.0:
        return "start"
    return "end" if is_last else "middle"


def render_grid_and_axis(
    box: tuple[float, float, float, float],
    axis_max: float,
    ticks: tuple[float, ...],
    *,
    unit_fmt: str,
    fmt_ms: object,
) -> list[str]:
    """Emit vertical dashed gridlines (with highlighted 100 baseline) and X-axis tick labels."""
    x, width, y_top, y_bot = box
    out: list[str] = []
    last_x = -1e9
    for idx, val in enumerate(ticks):
        tx = x + (val / axis_max) * width
        is_base = unit_fmt == "index" and abs(val - 100.0) < 1e-6
        if val > 0.0:
            cls = "b-grid-base" if is_base else "b-grid"
            out.append(
                f'<line x1="{tx:.1f}" y1="{y_top:.1f}" x2="{tx:.1f}" y2="{y_bot:.1f}" '
                f'class="{cls}"/>'
            )
        is_last = idx == len(ticks) - 1
        min_gap = 18.0 if is_base else 34.0
        if val <= 0.0 or is_last or is_base or (tx - last_x >= min_gap):
            lbl = _fmt_tick_label(val, unit_fmt, fmt_ms)
            anchor = _tick_anchor(val, is_last=is_last)
            cls = "b-axis-base" if is_base else "b-axis"
            out.append(
                f'<text x="{tx:.1f}" y="{y_bot + 14:.1f}" text-anchor="{anchor}" '
                f'class="{cls}">{escape(lbl)}</text>'
            )
            last_x = tx
    return out


def _radio(attr: str, val: str, label: str, *, checked: bool = False) -> str:
    chk = "true" if checked else "false"
    return (
        f'<button type="button" class="dorm-bbar__btn" role="radio" '
        f'aria-checked="{chk}" data-bench-{attr}="{val}">{label}</button>'
    )


def toolbar_html() -> str:
    metrics = "".join(
        [
            _radio("metric", "duration", "Total Duration", checked=True),
            _radio("metric", "instructions", "Instructions"),
            _radio("metric", "rtts", "Round-Trips"),
            _radio("metric", "memory", "Peak Py Memory"),
        ]
    )
    scales = "".join(
        [
            _radio("scale", "normalized", "Normalized (100)", checked=True),
            _radio("scale", "raw", "Raw"),
        ]
    )
    lats = "".join(
        [
            _radio("latency", "0", "0 ms"),
            _radio("latency", "1", "1 ms", checked=True),
            _radio("latency", "10", "10 ms"),
        ]
    )
    sorts = "".join(
        [
            _radio("sort", "order", "Order", checked=True),
            _radio("sort", "lead", "Best Lead"),
            _radio("sort", "tightest", "Tightest"),
        ]
    )
    lat_slider = (
        '<div class="dorm-bbar__latwrap">'
        '<input type="range" class="dorm-bbar__slider" data-bench-latency-slider '
        'min="0" max="100" step="1" value="35" '
        'aria-label="Network round-trip latency in milliseconds"/>'
        '<span class="dorm-bbar__latval" data-bench-latency-readout>1.0 ms</span>'
        f'<div class="dorm-bbar__track" role="radiogroup" aria-label="Latency presets">{lats}</div>'
        "</div>"
    )
    legend = "".join(
        f'<span class="dorm-bleg" data-leg="{k}">'
        f'<i class="dorm-bleg__sw dorm-bleg__sw--{k}"></i>{lbl}</span>'
        for k, lbl in (("client", "Client"), ("server", "PG Server"), ("network", "Network"))
    )
    return (
        '<div class="dorm-bbar" role="region" aria-label="Benchmark chart controls">'
        '<div class="dorm-bbar__group" role="radiogroup" aria-label="Benchmark metric">'
        '<span class="dorm-bbar__label">Metric</span>'
        f'<div class="dorm-bbar__track">{metrics}</div></div>'
        '<div class="dorm-bbar__group dorm-bbar__scale" role="radiogroup" '
        'aria-label="Benchmark scale">'
        '<span class="dorm-bbar__label">Scale</span>'
        f'<div class="dorm-bbar__track">{scales}</div></div>'
        '<div class="dorm-bbar__group dorm-bbar__lat" aria-label="Network round-trip latency">'
        '<span class="dorm-bbar__label">Latency</span>'
        f"{lat_slider}</div>"
        '<div class="dorm-bbar__group dorm-bbar__sort" role="radiogroup" '
        'aria-label="Sort workload tiles by geometric mean peer ratio">'
        '<span class="dorm-bbar__label">Sort</span>'
        f'<div class="dorm-bbar__track">{sorts}</div></div>'
        f'<div class="dorm-bbar__legend" aria-label="Bar shading legend">{legend}</div>'
        "</div>"
    )
