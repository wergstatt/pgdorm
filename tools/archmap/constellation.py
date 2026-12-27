"""Pure-Python 16:9 SVG renderer for the 3-band architectural constellation."""

import hashlib
import math
from collections import Counter, defaultdict
from dataclasses import dataclass
from html import escape
from pathlib import Path

from _compat import frozendict
from archmap.constellation_data import (
    COMPONENTS,
    ConstellationData,
    ConstellationEdge,
    ConstellationFile,
    extract_constellation,
)
from archmap.constellation_layout import (
    CANVAS_H,
    CANVAS_W,
    BandLabel,
    PortMaps,
    TerritoryBox,
    compute_cross_ports,
    compute_territories,
    cubic_point_and_tangent,
    layout_files_stratified,
    route_directed_flow,
)
from archmap.paths import REPO_ROOT

CONSTELLATION_REV = "2"
_FONT_MONO = '"JetBrains Mono",ui-monospace,Menlo,monospace'
_FONT_SANS = '"Source Sans 3",system-ui,-apple-system,"Segoe UI",sans-serif'

# Scoped `--dc-*` (light, dark) palette pairs (never pollute global `:root` in MkDocs).
_PALETTE: frozendict[str, tuple[str, str]] = frozendict(
    {
        "bg": ("#fffdf8", "#1f1b18"),
        "panel": ("#f5f0e6", "#28231f"),
        "ink": ("#1e1915", "#f5efe4"),
        "muted": ("#61564c", "#a69b8d"),
        "line": ("#d4cab8", "#3a332d"),
        "c-cg": ("#7b4b94", "#c29be0"),
        "c-test": ("#b37412", "#e5b24c"),
        "c-fac": ("#475569", "#cbd5e1"),
        "c-mig": ("#146352", "#56c4a8"),
        "c-rt": ("#1e508c", "#7eb2e6"),
        "c-qry": ("#24608d", "#72b8d8"),
        "c-mod": ("#2f649c", "#8ec0eb"),
        "c-enum": ("#163b68", "#a6ccf0"),
        "c-cmp": ("#334155", "#94a3b8"),
        "t-cg": ("#f3edf8", "#292030"),
        "t-test": ("#fbf1d9", "#2e2518"),
        "t-fac": ("#f1f5f9", "#242830"),
        "t-mig": ("#e3f2ed", "#172b25"),
        "t-rt": ("#e6eef8", "#1a2636"),
        "t-qry": ("#e8f0f6", "#172834"),
        "t-mod": ("#eaf1f8", "#1c2838"),
        "t-enum": ("#e3ebf5", "#1e2c3e"),
        "t-cmp": ("#edf2f7", "#222933"),
        "d0": ("0.42", "0.48"),
        "d1": ("0.62", "0.68"),
        "d2": ("0.82", "0.85"),
        "d3": ("1.00", "1.00"),
    }
)


@dataclass(frozen=True, kw_only=True, slots=True)
class _FlowSpec:
    src: str
    tgt: str
    weight: int
    pairs: int


@dataclass(frozen=True, kw_only=True, slots=True)
class _ArrowSpec:
    weight: int
    x: float
    y: float
    angle: float
    cls: str
    tip: str


def _slug(cid: str) -> str:
    return cid.replace(":", "-").replace("_", "-")


def _v(key: str) -> str:
    return f"var(--dc-{key},{_PALETTE[key][0]})"


def _build_css() -> str:
    light_vars = ";".join(f"--dc-{k}:{lt}" for k, (lt, _) in _PALETTE.items())
    dark_vars = ";".join(f"--dc-{k}:{dk}" for k, (_, dk) in _PALETTE.items())
    s = ".dorm-constellation"
    lines = [
        f"{s}{{{light_vars};font-family:{_FONT_SANS}}}",
        f"@media (prefers-color-scheme: dark){{{s}{{{dark_vars}}}}}",
        f'[data-md-color-scheme="default"] {s}{{{light_vars}}}',
        f'[data-md-color-scheme="slate"] {s}{{{dark_vars}}}',
        f"{s} .bg-rect{{fill:{_v('bg')}}}",
        f"{s} .title{{font-family:{_FONT_SANS};font-weight:700;font-size:20px;fill:{_v('ink')}}}",
        f"{s} .subtitle{{font-family:{_FONT_SANS};font-size:12px;fill:{_v('muted')}}}",
        (
            f"{s} .band-hdr{{font-family:{_FONT_SANS};font-size:11px;font-weight:700;"
            f"letter-spacing:.07em;fill:{_v('muted')}}}"
        ),
        (
            f"{s} .band-div{{stroke:{_v('line')};stroke-opacity:.72;"
            "stroke-dasharray:4 4;stroke-width:1.1}"
        ),
        (
            f"{s} .card-hdr{{font-family:{_FONT_MONO};font-size:11.5px;"
            f"font-weight:700;fill:{_v('ink')}}}"
        ),
        f"{s} .card-cnt{{font-family:{_FONT_MONO};font-size:10px;fill:{_v('muted')}}}",
        (
            f"{s} .sub-lbl{{font-family:{_FONT_MONO};font-size:10px;"
            f"font-weight:600;fill:{_v('ink')};opacity:.86}}"
        ),
        f"{s} .band-sep{{stroke:{_v('line')};stroke-opacity:.42;stroke-width:.7}}",
        f"{s} .intra{{fill:none;stroke-opacity:.22;stroke-width:.85}}",
        f"{s} .flow{{fill:none;stroke-linecap:round}}",
        f"{s} .flow-thin{{fill:none;stroke-linecap:round;stroke-dasharray:4 3}}",
        f"{s} .dot{{stroke:{_v('bg')};stroke-width:1.0}}",
        f"{s} .arrow{{stroke:{_v('bg')};stroke-width:1.4;stroke-linejoin:round}}",
        f"{s} .leg-box{{fill:{_v('panel')};stroke:{_v('line')};stroke-width:1}}",
        f"{s} .leg-txt{{font-family:{_FONT_SANS};font-size:10.5px;fill:{_v('muted')}}}",
        f"{s} .leg-b{{font-family:{_FONT_MONO};font-size:10px;font-weight:700;fill:{_v('ink')}}}",
    ]
    for cid, meta in COMPONENTS.items():
        sl = _slug(cid)
        acc, tnt = _v(meta.accent), _v(meta.tint)
        lines.append(
            f"{s} .hull-{sl}{{fill:{tnt};stroke:{acc};stroke-opacity:.58;stroke-width:1.4}}"
        )
        lines.append(f"{s} .bar-{sl}{{fill:{acc}}}")
        lines.append(f"{s} .dot-{sl}{{fill:{acc}}}")
        lines.append(f"{s} .edge-{sl}{{stroke:{acc}}}")
        lines.append(f"{s} .arr-{sl}{{fill:{acc}}}")
    for di in range(4):
        lines.append(f"{s} .d{di}{{fill-opacity:{_v(f'd{di}')}}}")
    return "\n".join(lines)


CONSTELLATION_CSS = _build_css()


def _partition_edges(
    data: ConstellationData,
    boxes: dict[str, TerritoryBox],
) -> tuple[dict[str, list[ConstellationEdge]], list[_FlowSpec]]:
    by_path = {f.path: f.comp for f in data.files}
    intra: dict[str, list[ConstellationEdge]] = defaultdict(list)
    weights: Counter[tuple[str, str]] = Counter()
    pairs: Counter[tuple[str, str]] = Counter()
    for e in data.edges:
        cs, ct = by_path.get(e.src), by_path.get(e.tgt)
        if not cs or not ct:
            continue
        if cs == ct:
            intra[cs].append(e)
        elif cs != "py:testing":
            weights[(cs, ct)] += e.weight
            pairs[(cs, ct)] += 1

    flows = [
        _FlowSpec(src=cs, tgt=ct, weight=w, pairs=pairs[(cs, ct)])
        for (cs, ct), w in sorted(weights.items(), key=lambda kv: (kv[1], kv[0]))
        if cs in boxes and ct in boxes and w >= 5
    ]
    return intra, flows


def _emit_cards(
    boxes: dict[str, TerritoryBox],
    comp_files: dict[str, list[ConstellationFile]],
    comp_bands: dict[str, list[BandLabel]],
) -> list[str]:
    out = ['<g class="cards">\n']
    for comp, box in boxes.items():
        meta = COMPONENTS[comp]
        sl = _slug(comp)
        flist = comp_files[comp]
        n_files, n_syms = len(flist), sum(f.symbols for f in flist)
        unit = f"{n_files}f" if n_files > 1 else f"1f · {n_syms}s"
        tip = f"{meta.full}: {n_files} files, {n_syms:,} symbols"
        out.append(
            f'  <rect class="hull-{sl}" x="{box.x:.1f}" y="{box.y:.1f}" '
            f'width="{box.w:.1f}" height="{box.h:.1f}" rx="10">'
            f"<title>{escape(tip)}</title></rect>\n"
            f'  <rect class="bar-{sl}" x="{box.x:.1f}" y="{box.y:.1f}" '
            f'width="4.5" height="{box.h:.1f}" rx="2.2"/>\n'
            f'  <text x="{box.x + 12:.1f}" y="{box.y + 18:.1f}" class="card-hdr">'
            f"{escape(meta.label)}</text>\n"
            f'  <text x="{box.x + box.w - 10:.1f}" y="{box.y + 18:.1f}" '
            f'text-anchor="end" class="card-cnt">{unit}</text>\n'
        )
        for bi, band in enumerate(comp_bands.get(comp, [])):
            if bi > 0:
                sep_y = band.y_mid - band.height / 2
                out.append(
                    f'  <line class="band-sep" x1="{box.x + 8:.1f}" y1="{sep_y:.1f}" '
                    f'x2="{box.x + box.w - 8:.1f}" y2="{sep_y:.1f}"/>\n'
                )
            out.append(
                f'  <text x="{box.x + 12:.1f}" y="{band.y_mid + 3.5:.1f}" class="sub-lbl">'
                f"{escape(band.name)}</text>\n"
            )
    out.append("</g>\n")
    return out


def _emit_intra_webs(
    comp_files: dict[str, list[ConstellationFile]],
    intra: dict[str, list[ConstellationEdge]],
    pos: dict[str, tuple[float, float]],
    boxes: dict[str, TerritoryBox],
) -> list[str]:
    out = ['<g class="intra-webs">\n']
    for comp, elist in sorted(intra.items()):
        if comp not in boxes:
            continue
        sl = _slug(comp)
        cap = min(28, max(6, len(comp_files[comp]) // 2))
        for e in sorted(elist, key=lambda x: (-x.weight, x.src, x.tgt))[:cap]:
            x1, y1 = pos[e.src]
            x2, y2 = pos[e.tgt]
            cx_p = (x1 + x2) / 2 - (y2 - y1) * 0.10
            cy_p = (y1 + y2) / 2 + (x2 - x1) * 0.10
            out.append(
                f'  <path class="intra edge-{sl}" d="M{x1:.1f},{y1:.1f} '
                f'Q{cx_p:.1f},{cy_p:.1f} {x2:.1f},{y2:.1f}"/>\n'
            )
    out.append("</g>\n")
    return out


def _depth_bucket(ordered: tuple[str, ...], sub: str) -> int:
    if not ordered or sub not in ordered:
        return 2
    return min(3, round(ordered.index(sub) / max(1, len(ordered) - 1) * 3))


def _emit_nodes(
    comp_files: dict[str, list[ConstellationFile]],
    pos: dict[str, tuple[float, float]],
    boxes: dict[str, TerritoryBox],
) -> list[str]:
    out = ['<g class="nodes">\n']
    for comp, flist in sorted(comp_files.items()):
        if comp not in boxes:
            continue
        sl = _slug(comp)
        ordered = COMPONENTS[comp].sublayers
        for f in flist:
            x, y = pos[f.path]
            is_anchor = comp in ("py:enums", "py:_compat")
            r = 8.0 if is_anchor else max(2.4, min(7.6, 1.9 + math.sqrt(f.symbols) * 0.28))
            didx = _depth_bucket(ordered, f.sub)
            out.append(
                f'  <circle class="dot dot-{sl} d{didx}" cx="{x:.1f}" cy="{y:.1f}" r="{r:.1f}">'
                f"<title>{escape(f.path)} ({f.symbols} symbols)</title></circle>\n"
            )
    out.append("</g>\n")
    return out


def _emit_single_flow(
    fl: _FlowSpec,
    boxes: dict[str, TerritoryBox],
    ports: PortMaps,
) -> tuple[str, _ArrowSpec]:
    ss = _slug(fl.src)
    ecls, acls = f"edge-{ss}", f"arr-{ss}"
    is_light = fl.weight < 10
    sw = max(1.2, min(6.8, 0.75 + fl.weight**0.34 * 0.62))
    op = 0.44 if is_light else min(0.76, 0.34 + math.log1p(fl.weight) * 0.06)
    fcls = "flow-thin" if is_light else "flow"
    tip = (
        f"{COMPONENTS[fl.src].full} → {COMPONENTS[fl.tgt].full}: "
        f"{fl.weight:,} refs ({fl.pairs} file pairs)"
    )
    curve = route_directed_flow(fl.src, fl.tgt, boxes, ports)
    svg = (
        f'  <path class="{fcls} {ecls}" stroke-opacity="{op:.2f}" stroke-width="{sw:.1f}" '
        f'd="M{curve.p0[0]:.1f},{curve.p0[1]:.1f} C{curve.c1[0]:.1f},{curve.c1[1]:.1f} '
        f'{curve.c2[0]:.1f},{curve.c2[1]:.1f} {curve.p1[0]:.1f},{curve.p1[1]:.1f}">'
        f"<title>{escape(tip)}</title></path>\n"
    )
    ax, ay, ang = cubic_point_and_tangent(curve, 0.78)
    return svg, _ArrowSpec(weight=fl.weight, x=ax, y=ay, angle=ang, cls=acls, tip=tip)


def _emit_arrows(arrows: list[_ArrowSpec]) -> list[str]:
    out = ['<g class="arrows">\n']
    placed: list[tuple[float, float]] = []
    for arr in sorted(arrows, key=lambda a: (-a.weight, a.x, a.y)):
        if any(math.hypot(arr.x - px, arr.y - py) < 15.0 for px, py in placed):
            continue
        placed.append((arr.x, arr.y))
        out.append(
            f'  <g transform="translate({arr.x:.1f},{arr.y:.1f}) rotate({arr.angle:.1f})">'
            f"<title>{escape(arr.tip)}</title>"
            f'<path class="arrow {arr.cls}" d="M-5.8,-4.2 L5.2,0 L-5.8,4.2 L-3.2,0 Z"/></g>\n'
        )
    out.append("</g>\n")
    return out


def _emit_flows_and_arrows(
    flows: list[_FlowSpec],
    boxes: dict[str, TerritoryBox],
    ports: PortMaps,
) -> list[str]:
    out = ['<g class="flows">\n']
    arrows: list[_ArrowSpec] = []
    if "py:testing" in boxes and "py:pgdorm" in boxes:
        tb, fb = boxes["py:testing"], boxes["py:pgdorm"]
        tip = "pgdorm.testing builds via root pgdorm & pgdorm.typing public facades"
        out.append(
            f'  <path class="flow-thin edge-py-testing" stroke-opacity=".62" stroke-width="1.8" '
            f'd="M{tb.x:.1f},{tb.cy:.1f} L{fb.x + fb.w:.1f},{fb.cy:.1f}">'
            f"<title>{escape(tip)}</title></path>\n"
        )
        arrows.append(
            _ArrowSpec(
                weight=20,
                x=fb.x + fb.w + 8.0,
                y=fb.cy,
                angle=180.0,
                cls="arr-py-testing",
                tip=tip,
            )
        )
    for fl in flows:
        svg, arrow = _emit_single_flow(fl, boxes, ports)
        out.append(svg)
        arrows.append(arrow)
    out.append("</g>\n")
    out.extend(_emit_arrows(arrows))
    return out


def _emit_legend() -> str:
    ly = CANVAS_H - 68
    return (
        f'<rect class="leg-box" x="36" y="{ly}" width="{CANVAS_W - 72}" height="48" rx="9"/>\n'
        f'<text x="54" y="{ly + 20}" class="leg-b">Reading this map:</text>\n'
        f'<text x="174" y="{ly + 20}" class="leg-txt">'
        "f = source files · s = symbols · dashed line = light / facade-mediated link (&lt;10 refs)"
        " · flow width = total cross-component semantic refs</text>\n"
        f'<text x="54" y="{ly + 37}" class="leg-b">Sub-layer depth:</text>\n'
        f'<circle class="dot dot-py-model d0" cx="168" cy="{ly + 33}" r="4.5"/>'
        f'<circle class="dot dot-py-model d1" cx="181" cy="{ly + 33}" r="4.5"/>'
        f'<circle class="dot dot-py-model d2" cx="194" cy="{ly + 33}" r="4.5"/>'
        f'<circle class="dot dot-py-model d3" cx="207" cy="{ly + 33}" r="4.5"/>\n'
        f'<text x="220" y="{ly + 37}" class="leg-txt">'
        "outer (top, light) → deep (bottom, dark) · strictly downward import-linter spine "
        "(Band 3 → Band 2 → Band 1)</text>\n"
    )


def render_constellation_svg(root: Path = REPO_ROOT) -> str:
    """Render the stamped, theme-aware 16:9 3-band pure-Python constellation SVG offline."""
    data = extract_constellation(root)
    comp_files: dict[str, list[ConstellationFile]] = defaultdict(list)
    for f in data.files:
        comp_files[f.comp].append(f)
    boxes = compute_territories(set(comp_files))

    pos: dict[str, tuple[float, float]] = {}
    comp_bands: dict[str, list[BandLabel]] = {}
    for comp, flist in sorted(comp_files.items()):
        if comp not in boxes:
            continue
        cpos, bands = layout_files_stratified(comp, flist, boxes[comp])
        pos.update(cpos)
        comp_bands[comp] = bands

    intra, flows = _partition_edges(data, boxes)
    ports = compute_cross_ports([(f.src, f.tgt) for f in flows], boxes)

    title = "pgdorm Pure-Python Architectural Constellation"
    parts = [
        '<g class="dorm-constellation">\n',
        f'<rect class="bg-rect" width="{CANVAS_W}" height="{CANVAS_H}" rx="12"/>\n',
        f'<text x="36" y="36" class="title">{escape(title)}</text>\n',
        f'<text x="36" y="56" class="subtitle">'
        f"{len(data.files)} production Python files (tests excluded) · 9 import-linter layers · "
        "dot size = symbols · arrows show dependency direction (A → B)"
        "</text>\n",
        '<text x="56" y="88" class="band-hdr">'
        "BAND 3 · MIGRATIONS, FACADE, TESTING &amp; CODEGRAPH</text>\n",
        '<line class="band-div" x1="56" y1="301" x2="1384" y2="301"/>\n',
        '<text x="56" y="320" class="band-hdr">'
        "BAND 2 · TYPED SQL COMPILER &amp; 1-RTT BINARY WIRE ENGINE</text>\n",
        '<line class="band-div" x1="56" y1="529" x2="1384" y2="529"/>\n',
        '<text x="56" y="548" class="band-hdr">BAND 1 · FOUNDATION &amp; SCHEMA IR</text>\n',
        *_emit_cards(boxes, comp_files, comp_bands),
        *_emit_intra_webs(comp_files, intra, pos, boxes),
        *_emit_nodes(comp_files, pos, boxes),
        *_emit_flows_and_arrows(flows, boxes, ports),
        _emit_legend(),
        "</g>\n</svg>\n",
    ]
    body = "".join(parts)
    payload = f"{CONSTELLATION_REV}\x00{CONSTELLATION_CSS}\x00{body}"
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return (
        f"<!-- archmap source sha256={digest} -->\n"
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {CANVAS_W} {CANVAS_H}" '
        f'role="img" aria-label="{escape(title)}" '
        f'style="max-width:{CANVAS_W}px;margin-inline:auto">\n'
        f"<style>\n{CONSTELLATION_CSS}\n</style>\n"
        f"{body}"
    )
