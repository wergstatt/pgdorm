"""Pure-Python 16:9 SVG renderer for the cross-FFI codebase constellation."""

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

CONSTELLATION_REV = "1"
_FONT_MONO = '"JetBrains Mono",ui-monospace,Menlo,monospace'
_FONT_SANS = '"Source Sans 3",system-ui,-apple-system,"Segoe UI",sans-serif'

# Scoped `--dc-*` palette variables (never pollute global `:root` when inlined in MkDocs).
_LIGHT: frozendict[str, str] = frozendict(
    {
        "bg": "#fffdf8",
        "panel": "#f5f0e6",
        "ink": "#1e1915",
        "muted": "#61564c",
        "line": "#d4cab8",
        "c-cg": "#7b4b94",
        "c-test": "#a62d42",
        "c-mig": "#146352",
        "c-rt": "#1e508c",
        "c-qry": "#24608d",
        "c-mod": "#2f649c",
        "c-enum": "#163b68",
        "c-ffi": "#b37412",
        "c-comp": "#9a4319",
        "c-wire": "#a93f26",
        "c-ir": "#8a2f46",
        "c-erd": "#a63829",
        "t-cg": "#f3edf8",
        "t-test": "#fce9ec",
        "t-mig": "#e3f2ed",
        "t-rt": "#e6eef8",
        "t-qry": "#e8f0f6",
        "t-mod": "#eaf1f8",
        "t-enum": "#e3ebf5",
        "t-ffi": "#fbf1d9",
        "t-rust": "#f9ece3",
        "d0": "0.42",
        "d1": "0.62",
        "d2": "0.82",
        "d3": "1.00",
    }
)

_DARK: frozendict[str, str] = frozendict(
    {
        "bg": "#1f1b18",
        "panel": "#28231f",
        "ink": "#f5efe4",
        "muted": "#a69b8d",
        "line": "#3a332d",
        "c-cg": "#c29be0",
        "c-test": "#ee8898",
        "c-mig": "#56c4a8",
        "c-rt": "#7eb2e6",
        "c-qry": "#72b8d8",
        "c-mod": "#8ec0eb",
        "c-enum": "#a6ccf0",
        "c-ffi": "#e5b24c",
        "c-comp": "#eb9b60",
        "c-wire": "#e88367",
        "c-ir": "#e68fa8",
        "c-erd": "#ed9780",
        "t-cg": "#292030",
        "t-test": "#341e24",
        "t-mig": "#172b25",
        "t-rt": "#1a2636",
        "t-qry": "#172834",
        "t-mod": "#1c2838",
        "t-enum": "#1e2c3e",
        "t-ffi": "#2e2518",
        "t-rust": "#2e2018",
        "d0": "0.48",
        "d1": "0.68",
        "d2": "0.85",
        "d3": "1.00",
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
    return f"var(--dc-{key},{_LIGHT[key]})"


def _build_css() -> str:
    light_vars = ";".join(f"--dc-{k}:{v}" for k, v in _LIGHT.items())
    dark_vars = ";".join(f"--dc-{k}:{v}" for k, v in _DARK.items())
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
            f"{s} .zone-hdr{{font-family:{_FONT_SANS};font-size:11px;font-weight:700;"
            f"letter-spacing:.07em;fill:{_v('muted')}}}"
        ),
        (
            f"{s} .zone-div{{stroke:{_v('c-ffi')};stroke-opacity:.28;"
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
    lines.append(f"{s} .edge-ffi{{stroke:{_v('c-ffi')}}}")
    lines.append(f"{s} .arr-ffi{{fill:{_v('c-ffi')}}}")
    for di in range(4):
        lines.append(f"{s} .d{di}{{fill-opacity:{_v(f'd{di}')}}}")
    return "\n".join(lines)


CONSTELLATION_CSS = _build_css()


def _keep_flow(cs: str, ct: str, weight: int) -> bool:
    ca, cb = COMPONENTS[cs].col, COMPONENTS[ct].col
    if (ca == "ffi" and cb == "rs") or (ca == "rs" and cb == "rs"):
        return True
    return weight >= 6 if (ca == "py" and cb == "ffi") else weight >= 9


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
        if cs in boxes and ct in boxes and _keep_flow(cs, ct, w)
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
            r = 7.5 if comp == "py:enums" else max(2.4, min(7.6, 1.9 + math.sqrt(f.symbols) * 0.28))
            didx = _depth_bucket(ordered, f.sub)
            out.append(
                f'  <circle class="dot dot-{sl} d{didx}" cx="{x:.1f}" cy="{y:.1f}" r="{r:.1f}">'
                f"<title>{escape(f.path)} ({f.symbols} symbols)</title></circle>\n"
            )
    out.append("</g>\n")
    return out


def _flow_classes(src: str, tgt: str) -> tuple[str, str]:
    ca, cb = COMPONENTS[src].col, COMPONENTS[tgt].col
    if ca == "py" and cb == "ffi":
        return "edge-ffi", "arr-ffi"
    if ca == "ffi" and cb == "rs":
        ts = _slug(tgt)
        return f"edge-{ts}", f"arr-{ts}"
    ss = _slug(src)
    return f"edge-{ss}", f"arr-{ss}"


def _emit_single_flow(
    fl: _FlowSpec,
    boxes: dict[str, TerritoryBox],
    ports: PortMaps,
) -> tuple[str, _ArrowSpec]:
    ca, cb = COMPONENTS[fl.src].col, COMPONENTS[fl.tgt].col
    ecls, acls = _flow_classes(fl.src, fl.tgt)
    is_light = fl.weight < 10 or (ca == cb == "ffi" and fl.weight < 15)
    sw = max(1.2, min(6.8, 0.75 + fl.weight**0.34 * 0.62))
    op = 0.44 if is_light else min(0.76, 0.34 + math.log1p(fl.weight) * 0.06)
    fcls = "flow-thin" if is_light else "flow"
    tip = (
        f"{COMPONENTS[fl.src].full} → {COMPONENTS[fl.tgt].full}: "
        f"{fl.weight:,} refs ({fl.pairs} file pairs)"
    )
    if fl.src == "py:codegraph" and fl.tgt.startswith("ffi:"):
        sb, tb_box = boxes[fl.src], boxes[fl.tgt]
        sx, sy = sb.x + sb.w - 18.0, sb.y + sb.h
        tx, ty = tb_box.cx - 22.0, tb_box.y + tb_box.h
        d_path = (
            f"M{sx:.1f},{sy:.1f} Q254,{sy + 26:.1f} 254,420 L254,698 "
            f"Q254,718 274,718 L{tx - 20:.1f},718 Q{tx:.1f},718 {tx:.1f},{ty:.1f}"
        )
        svg = (
            f'  <path class="{fcls} {ecls}" stroke-opacity="{op:.2f}" stroke-width="{sw:.1f}" '
            f'd="{d_path}"><title>{escape(tip)}</title></path>\n'
        )
        return svg, _ArrowSpec(weight=fl.weight, x=tx - 46.0, y=718.0, angle=0.0, cls=acls, tip=tip)

    curve = route_directed_flow(fl.src, fl.tgt, boxes, ports)
    svg = (
        f'  <path class="{fcls} {ecls}" stroke-opacity="{op:.2f}" stroke-width="{sw:.1f}" '
        f'd="M{curve.p0[0]:.1f},{curve.p0[1]:.1f} C{curve.c1[0]:.1f},{curve.c1[1]:.1f} '
        f'{curve.c2[0]:.1f},{curve.c2[1]:.1f} {curve.p1[0]:.1f},{curve.p1[1]:.1f}">'
        f"<title>{escape(tip)}</title></path>\n"
    )
    t_arr = 0.70 if abs(curve.p1[0] - curve.p0[0]) < 80.0 else 0.80
    ax, ay, ang = cubic_point_and_tangent(curve, t_arr)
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
    if "py:testing" in boxes and "py:runtime" in boxes:
        tb, rb = boxes["py:testing"], boxes["py:runtime"]
        out.append(
            f'  <path class="flow-thin edge-py-testing" stroke-opacity=".50" stroke-width="1.5" '
            f'd="M{tb.x + tb.w:.1f},{tb.cy:.1f} C{tb.x + tb.w + 28:.1f},{tb.cy:.1f} '
            f'{rb.x - 28:.1f},{rb.cy - 22:.1f} {rb.x:.1f},{rb.cy - 22:.1f}">'
            "<title>pgdorm.testing builds via root pgdorm &amp; pgdorm.typing public facades"
            "</title></path>\n"
        )
    arrows: list[_ArrowSpec] = []
    for fl in flows:
        svg, arrow = _emit_single_flow(fl, boxes, ports)
        out.append(svg)
        arrows.append(arrow)
    out.append("</g>\n")
    out.extend(_emit_arrows(arrows))
    return out


def _emit_legend(ffi_binds: int) -> str:
    ly = CANVAS_H - 68
    return (
        f'<rect class="leg-box" x="36" y="{ly}" width="{CANVAS_W - 72}" height="48" rx="9"/>\n'
        f'<text x="54" y="{ly + 20}" class="leg-b">Reading this map:</text>\n'
        f'<text x="174" y="{ly + 20}" class="leg-txt">'
        "f = source files · s = symbols · dashed line = light / facade-mediated link (&lt;10 refs)"
        " · flow width = total cross-component refs (zero truncation)</text>\n"
        f'<text x="54" y="{ly + 37}" class="leg-b">Sub-layer depth:</text>\n'
        f'<circle class="dot dot-py-model d0" cx="168" cy="{ly + 33}" r="4.5"/>'
        f'<circle class="dot dot-py-model d1" cx="181" cy="{ly + 33}" r="4.5"/>'
        f'<circle class="dot dot-py-model d2" cx="194" cy="{ly + 33}" r="4.5"/>'
        f'<circle class="dot dot-py-model d3" cx="207" cy="{ly + 33}" r="4.5"/>\n'
        f'<text x="220" y="{ly + 37}" class="leg-txt">'
        "outer (top, light) → deep (bottom, dark)</text>\n"
        f'<line class="flow edge-ffi" x1="510" y1="{ly + 33}" x2="544" y2="{ly + 33}" '
        'stroke-width="3" stroke-opacity=".75"/>\n'
        f'<text x="552" y="{ly + 37}" class="leg-txt">'
        f"Python → PyO3 FFI ({ffi_binds} FFI_BINDS resolved 1-hop)</text>\n"
        f'<line class="flow edge-rs-pgdorm-compiler" x1="910" y1="{ly + 33}" '
        f'x2="944" y2="{ly + 33}" stroke-width="3" stroke-opacity=".75"/>\n'
        f'<text x="952" y="{ly + 37}" class="leg-txt">'
        "FFI → Rust crates (colored by target crate)</text>\n"
    )


def render_constellation_svg(root: Path = REPO_ROOT) -> str:
    """Render the stamped, theme-aware 16:9 codebase constellation SVG offline."""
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

    title = "pgdorm Codebase Constellation — Python, PyO3 FFI & Rust"
    parts = [
        '<g class="dorm-constellation">\n',
        f'<rect class="bg-rect" width="{CANVAS_W}" height="{CANVAS_H}" rx="12"/>\n',
        f'<text x="36" y="38" class="title">{escape(title)}</text>\n',
        f'<text x="36" y="59" class="subtitle">'
        f"{len(data.files)} production source files (tests excluded) · dot size = symbols · "
        "sub-layer shading = outer (light) → deep (dark) · arrows show dependency direction (A → B)"
        "</text>\n",
        '<text x="309" y="90" text-anchor="middle" class="zone-hdr">'
        "PYTHON ORM SURFACE (IMPORT-LINTER SPINE ↓)</text>\n",
        '<text x="803" y="90" text-anchor="middle" class="zone-hdr">PYO3 FFI (PGDORM-PY)</text>\n',
        '<text x="1222" y="90" text-anchor="middle" class="zone-hdr">'
        "RUST CORE CRATES (SRC/)</text>\n",
        '<line class="zone-div" x1="688" y1="100" x2="688" y2="716"/>\n',
        '<line class="zone-div" x1="918" y1="100" x2="918" y2="716"/>\n',
        *_emit_cards(boxes, comp_files, comp_bands),
        *_emit_intra_webs(comp_files, intra, pos, boxes),
        *_emit_nodes(comp_files, pos, boxes),
        *_emit_flows_and_arrows(flows, boxes, ports),
        _emit_legend(data.ffi_binds),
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
