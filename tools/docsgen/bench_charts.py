"""Theme-aware SVG bar chart renderers with optional stacked client + PG server hatching."""

from dataclasses import dataclass
from html import escape, unescape

_SANS = 'Geist,system-ui,-apple-system,"Segoe UI",sans-serif'
_MONO = '"JetBrains Mono",ui-monospace,Menlo,monospace'
_SVG_STYLE = (
    ".b-bg{fill:var(--dorm-d-bg,#ffffff)}.b-track{fill:var(--dorm-d-panel,#f4f2ec)}\n"
    ".b-line{stroke:var(--dorm-d-line,#e7e3da);stroke-width:1}\n"
    ".b-div{stroke:var(--dorm-d-bg,#ffffff);stroke-width:1;stroke-opacity:0.85}\n"
    ".b-pgdorm{fill:var(--dorm-d-primary,#3b4bdb)}.b-fast{fill:var(--dorm-d-ok,#0c8f78)}\n"
    ".b-peer{fill:var(--dorm-d-muted,#5d6579);fill-opacity:0.55}\n"
    f".b-h{{font:750 15px {_SANS};fill:var(--dorm-d-ink,#10131f)}}\n"
    f".b-s{{font:500 11.5px {_SANS};fill:var(--dorm-d-muted,#5d6579)}}\n"
    f".b-sh{{font:700 12px {_SANS};fill:var(--dorm-d-ink,#10131f)}}\n"
    f".b-lbl{{font:500 12px {_SANS};fill:var(--dorm-d-ink,#10131f)}}\n"
    f".b-lbl-b{{font:700 12px {_SANS};fill:var(--dorm-d-primary,#3b4bdb)}}\n"
    f".b-lbl-ok{{font:700 12px {_SANS};fill:var(--dorm-d-ok,#0c8f78)}}\n"
    f".b-val{{font:600 11px {_MONO};fill:var(--dorm-d-ink,#10131f)}}\n"
    f".b-sub{{font:500 10.5px {_MONO};fill:var(--dorm-d-muted,#5d6579)}}"
)

_TONE_SPECS: tuple[tuple[str, str, str], ...] = (
    ("pgdorm", "var(--dorm-d-primary,#3b4bdb)", "0.85"),
    ("fast", "var(--dorm-d-ok,#0c8f78)", "0.85"),
    ("peer", "var(--dorm-d-muted,#5d6579)", "0.65"),
)


@dataclass(frozen=True, kw_only=True, slots=True)
class BarRow:
    label: str
    value: float
    value_text: str
    server_value: float = 0.0
    note: str = ""
    tone: str = "peer"


@dataclass(frozen=True, kw_only=True, slots=True)
class DualBarRow:
    label: str
    left_value: float
    left_text: str
    right_value: float
    right_text: str
    left_server_value: float = 0.0
    right_server_value: float = 0.0
    tone: str = "peer"


def _esc(s: str) -> str:
    return escape(unescape(s))


def _tone_key(tone: str) -> str:
    if tone in ("fast", "pgdorm"):
        return tone
    return "peer"


def _bar_class(tone: str) -> str:
    return f"b-{_tone_key(tone)}"


def _label_class(tone: str) -> str:
    if tone == "fast":
        return "b-lbl-ok"
    if tone == "pgdorm":
        return "b-lbl-b"
    return "b-lbl"


def _hatch_patterns(id_prefix: str) -> list[str]:
    out: list[str] = []
    for key, color, opacity in _TONE_SPECS:
        out.append(
            f'<pattern id="{id_prefix}-hatch-{key}" patternUnits="userSpaceOnUse" '
            f'width="6" height="6" patternTransform="rotate(45)">'
            f'<rect width="6" height="6" fill="{color}" fill-opacity="0.16"/>'
            f'<line x1="0" y1="0" x2="0" y2="6" stroke="{color}" '
            f'stroke-width="2" stroke-opacity="{opacity}"/>'
            f"</pattern>"
        )
    return out


def _render_legend(id_prefix: str, w: int) -> list[str]:
    lx = w - 156
    return [
        f'<rect x="{lx}" y="39" width="12" height="10" rx="2" class="b-pgdorm"/>',
        f'<text x="{lx + 16}" y="48" class="b-s">Client</text>',
        f'<rect x="{lx + 62}" y="39" width="12" height="10" rx="2" '
        f'fill="url(#{id_prefix}-hatch-pgdorm)"/>',
        f'<text x="{lx + 78}" y="48" class="b-s">PG Server</text>',
    ]


def _render_bar(
    *,
    x: float,
    y: float,
    total_w: float,
    bar_h: int,
    value: float,
    server_value: float,
    tone: str,
    id_prefix: str,
    clip_id: str,
    defs: list[str],
) -> list[str]:
    bar_cls = _bar_class(tone)
    if server_value <= 0.0 or value <= 0.0:
        return [
            f'<rect x="{x}" y="{y}" width="{total_w:.1f}" height="{bar_h}" rx="4" '
            f'class="{bar_cls}"/>'
        ]
    s_ratio = min(1.0, max(0.0, server_value / value))
    server_w = total_w * s_ratio
    client_w = total_w - server_w
    tkey = _tone_key(tone)
    defs.append(
        f'<clipPath id="{clip_id}">'
        f'<rect x="{x}" y="{y}" width="{total_w:.1f}" height="{bar_h}" rx="4"/>'
        f"</clipPath>"
    )
    parts = [f'<g clip-path="url(#{clip_id})">']
    if client_w > 0.0:
        parts.append(
            f'<rect x="{x}" y="{y}" width="{client_w:.1f}" height="{bar_h}" class="{bar_cls}"/>'
        )
    parts.append(
        f'<rect x="{x + client_w:.1f}" y="{y}" width="{server_w:.1f}" height="{bar_h}" '
        f'fill="url(#{id_prefix}-hatch-{tkey})"/>'
    )
    if client_w > 1.0 and server_w > 1.0:
        div_x = x + client_w
        parts.append(
            f'<line x1="{div_x:.1f}" y1="{y}" x2="{div_x:.1f}" y2="{y + bar_h}" class="b-div"/>'
        )
    parts.append("</g>")
    return parts


def render_single_chart(
    *,
    aria_label: str,
    title: str,
    subtitle: str,
    rows: list[BarRow],
    footer: str,
    id_prefix: str = "chart",
) -> str:
    has_stacked = any(r.server_value > 0.0 for r in rows)
    w, top, row_h, bar_h = 760, 72, 30, 18
    bar_x, bar_w = (162, 266) if has_stacked else (178, 340)
    h = top + len(rows) * row_h + 34
    max_v = max((r.value for r in rows), default=1.0) or 1.0

    defs: list[str] = _hatch_patterns(id_prefix) if has_stacked else []
    body: list[str] = [
        f'<rect width="{w}" height="{h}" class="b-bg"/>',
        f'<text x="20" y="28" class="b-h">{_esc(title)}</text>',
        f'<text x="20" y="48" class="b-s">{_esc(subtitle)}</text>',
        f'<line x1="20" y1="60" x2="{w - 20}" y2="60" class="b-line"/>',
    ]
    if has_stacked:
        body.extend(_render_legend(id_prefix, w))

    for idx, row in enumerate(rows):
        y = top + idx * row_h
        fill_w = max(6.0, (row.value / max_v) * bar_w)
        mid_y = y + bar_h / 2 + 4
        body.append(
            f'<text x="{bar_x - 10}" y="{mid_y:.1f}" text-anchor="end" '
            f'class="{_label_class(row.tone)}">{escape(row.label)}</text>'
        )
        body.append(
            f'<rect x="{bar_x}" y="{y}" width="{bar_w}" height="{bar_h}" rx="4" class="b-track"/>'
        )
        body.extend(
            _render_bar(
                x=bar_x,
                y=y,
                total_w=fill_w,
                bar_h=bar_h,
                value=row.value,
                server_value=row.server_value,
                tone=row.tone,
                id_prefix=id_prefix,
                clip_id=f"{id_prefix}-clip-{idx}",
                defs=defs,
            )
        )
        val_x = bar_x + bar_w + 10
        note_part = f"  ({row.note})" if row.note else ""
        body.append(
            f'<text x="{val_x}" y="{mid_y:.1f}" class="b-val">{escape(row.value_text)}'
            f'<tspan class="b-sub">{escape(note_part)}</tspan></text>'
        )

    body.append(f'<text x="20" y="{h - 10}" class="b-s">{escape(footer)}</text>')
    header = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" role="img" '
        f'aria-label="{escape(unescape(aria_label))}">',
        f"<title>{escape(unescape(title))}</title>",
        f"<desc>{escape(unescape(subtitle))}</desc>",
        "<style>",
        _SVG_STYLE,
        "</style>",
    ]
    if defs:
        header.append("<defs>")
        header.extend(defs)
        header.append("</defs>")
    return "\n".join([*header, *body, "</svg>\n"])


def render_dual_chart(
    *,
    aria_label: str,
    title: str,
    subtitle: str,
    left_heading: str,
    right_heading: str,
    rows: list[DualBarRow],
    footer: str,
    id_prefix: str = "chart",
) -> str:
    has_stacked = any(r.left_server_value > 0.0 or r.right_server_value > 0.0 for r in rows)
    w, top, row_h, bar_h = 760, 92, 30, 18
    if has_stacked:
        lx, lw = 132, 165
        rx, rw = 445, 165
    else:
        lx, lw = 152, 200
        rx, rw = 468, 200
    h = top + len(rows) * row_h + 34
    max_l = max((r.left_value for r in rows), default=1.0) or 1.0
    max_r = max((r.right_value for r in rows), default=1.0) or 1.0

    defs: list[str] = _hatch_patterns(id_prefix) if has_stacked else []
    body: list[str] = [
        f'<rect width="{w}" height="{h}" class="b-bg"/>',
        f'<text x="20" y="28" class="b-h">{_esc(title)}</text>',
        f'<text x="20" y="48" class="b-s">{_esc(subtitle)}</text>',
        f'<line x1="20" y1="60" x2="{w - 20}" y2="60" class="b-line"/>',
        f'<text x="{lx}" y="79" class="b-sh">{_esc(left_heading)}</text>',
        f'<text x="{rx}" y="79" class="b-sh">{_esc(right_heading)}</text>',
    ]
    if has_stacked:
        body.extend(_render_legend(id_prefix, w))

    for idx, row in enumerate(rows):
        y = top + idx * row_h
        mid_y = y + bar_h / 2 + 4
        fl = max(6.0, (row.left_value / max_l) * lw)
        fr = max(6.0, (row.right_value / max_r) * rw)
        body.append(
            f'<text x="{lx - 10}" y="{mid_y:.1f}" text-anchor="end" '
            f'class="{_label_class(row.tone)}">{escape(row.label)}</text>'
        )
        body.append(
            f'<rect x="{lx}" y="{y}" width="{lw}" height="{bar_h}" rx="4" class="b-track"/>'
        )
        body.extend(
            _render_bar(
                x=lx,
                y=y,
                total_w=fl,
                bar_h=bar_h,
                value=row.left_value,
                server_value=row.left_server_value,
                tone=row.tone,
                id_prefix=id_prefix,
                clip_id=f"{id_prefix}-clip-l-{idx}",
                defs=defs,
            )
        )
        body.append(
            f'<text x="{lx + lw + 6}" y="{mid_y:.1f}" class="b-val">{escape(row.left_text)}</text>'
        )
        body.append(
            f'<rect x="{rx}" y="{y}" width="{rw}" height="{bar_h}" rx="4" class="b-track"/>'
        )
        body.extend(
            _render_bar(
                x=rx,
                y=y,
                total_w=fr,
                bar_h=bar_h,
                value=row.right_value,
                server_value=row.right_server_value,
                tone=row.tone,
                id_prefix=id_prefix,
                clip_id=f"{id_prefix}-clip-r-{idx}",
                defs=defs,
            )
        )
        body.append(
            f'<text x="{rx + rw + 6}" y="{mid_y:.1f}" class="b-val">{escape(row.right_text)}</text>'
        )

    body.append(f'<text x="20" y="{h - 10}" class="b-s">{escape(footer)}</text>')
    header = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" role="img" '
        f'aria-label="{escape(unescape(aria_label))}">',
        f"<title>{escape(unescape(title))}</title>",
        f"<desc>{escape(unescape(subtitle))}</desc>",
        "<style>",
        _SVG_STYLE,
        "</style>",
    ]
    if defs:
        header.append("<defs>")
        header.extend(defs)
        header.append("</defs>")
    return "\n".join([*header, *body, "</svg>\n"])
