"""Deterministic 16:9 pure-Python layout and obstacle-aware routing for the constellation SVG."""

import hashlib
import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass

from _compat import frozendict
from archmap.constellation_data import COMPONENTS, ConstellationFile

CANVAS_W = 1440
CANVAS_H = 810


@dataclass(frozen=True, kw_only=True, slots=True)
class TerritoryBox:
    x: float
    y: float
    w: float
    h: float

    @property
    def cx(self) -> float:
        return self.x + self.w / 2

    @property
    def cy(self) -> float:
        return self.y + self.h / 2


@dataclass(frozen=True, kw_only=True, slots=True)
class BandLabel:
    name: str
    y_mid: float
    height: float
    depth: int


@dataclass(frozen=True, kw_only=True, slots=True)
class CubicCurve:
    p0: tuple[float, float]
    c1: tuple[float, float]
    c2: tuple[float, float]
    p1: tuple[float, float]


@dataclass(frozen=True, kw_only=True, slots=True)
class PortMaps:
    src_y: dict[tuple[str, str], float]
    tgt_y: dict[tuple[str, str], float]


# Exact 16:9 widescreen (1440x810) with generous routing corridors (90px, 128px, 144px).
_BOX_SPECS: frozendict[str, tuple[float, float, float, float]] = frozendict(
    {
        "py:codegraph": (36.0, 110.0, 212.0, 142.0),
        "py:testing": (36.0, 286.0, 198.0, 74.0),
        "py:migrate": (338.0, 110.0, 244.0, 144.0),
        "py:runtime": (338.0, 286.0, 244.0, 124.0),
        "py:query": (338.0, 442.0, 244.0, 110.0),
        "py:model": (338.0, 584.0, 244.0, 116.0),
        "py:enums": (36.0, 628.0, 198.0, 66.0),
        "ffi:ddl": (710.0, 134.0, 186.0, 84.0),
        "ffi:pool": (710.0, 286.0, 186.0, 84.0),
        "ffi:query": (710.0, 434.0, 186.0, 104.0),
        "ffi:expr": (710.0, 592.0, 186.0, 104.0),
        "rs:pgdorm-compiler": (1040.0, 112.0, 364.0, 194.0),
        "rs:pgdorm-wire": (1040.0, 352.0, 364.0, 166.0),
        "rs:pgdorm-ir": (1040.0, 570.0, 204.0, 118.0),
        "rs:pgdorm-erd": (1276.0, 582.0, 128.0, 106.0),
    }
)

_ENUMS_TRACK_X: frozendict[str, float] = frozendict(
    {"py:migrate": 262.0, "py:runtime": 272.0, "py:query": 282.0, "py:model": 292.0}
)
_SKIP_TRACK_X: frozendict[tuple[str, str], float] = frozendict(
    {
        ("py:migrate", "py:model"): 298.0,
        ("py:migrate", "py:query"): 310.0,
        ("py:runtime", "py:model"): 322.0,
    }
)


def _unit_hash(key: str) -> float:
    digest = hashlib.blake2b(key.encode("utf-8"), digest_size=4).digest()
    return int.from_bytes(digest, "big") / 0xFFFFFFFF


def compute_territories(present: set[str]) -> dict[str, TerritoryBox]:
    """Return active 16:9 territory boxes keyed by component id."""
    return {
        cid: TerritoryBox(x=x, y=y, w=w, h=h)
        for cid, (x, y, w, h) in _BOX_SPECS.items()
        if cid in present
    }


def _place_band_dots(
    bfiles: list[ConstellationFile],
    dot_x0: float,
    dot_w: float,
    cur_y: float,
    bh: float,
) -> dict[str, tuple[float, float]]:
    n = len(bfiles)
    rows = 1 if (n <= 6 or bh < 24) else (2 if n <= 18 else 3)
    per_row = math.ceil(n / rows)
    out: dict[str, tuple[float, float]] = {}
    for idx, f in enumerate(bfiles):
        r_i, c_i = divmod(idx, per_row)
        row_n = min(per_row, n - r_i * per_row)
        fx = (c_i + 0.5) / max(1, row_n)
        fy = (r_i + 0.5) / rows
        jx = (_unit_hash(f.path + "x") - 0.5) * min(8.0, dot_w / max(2, row_n) * 0.35)
        jy = (_unit_hash(f.path + "y") - 0.5) * min(5.0, bh / max(1, rows) * 0.32)
        px = max(dot_x0 + 4.0, min(dot_x0 + dot_w - 4.0, dot_x0 + fx * dot_w + jx))
        py = max(cur_y + 4.0, min(cur_y + bh - 4.0, cur_y + fy * bh + jy))
        out[f.path] = (px, py)
    return out


def _place_phyllotaxis(
    flist: Sequence[ConstellationFile],
    box: TerritoryBox,
) -> dict[str, tuple[float, float]]:
    inner_x, inner_y = box.x + 14.0, box.y + 28.0
    inner_w, inner_h = box.w - 28.0, box.h - 38.0
    ordered = sorted(flist, key=lambda f: (-f.symbols, f.path))
    n = len(ordered)
    if n == 1:
        return {ordered[0].path: (box.cx, inner_y + inner_h * 0.5)}
    cx, cy = inner_x + inner_w / 2, inner_y + inner_h / 2
    rx, ry = inner_w * 0.42, inner_h * 0.38
    golden = 2.399963229728653
    return {
        f.path: (
            cx + rx * math.sqrt((idx + 0.5) / n) * math.cos(idx * golden),
            cy + ry * math.sqrt((idx + 0.5) / n) * math.sin(idx * golden),
        )
        for idx, f in enumerate(ordered)
    }


def layout_files_stratified(
    comp: str,
    flist: Sequence[ConstellationFile],
    box: TerritoryBox,
) -> tuple[dict[str, tuple[float, float]], list[BandLabel]]:
    """Deterministically arrange files inside `box` in strict top->bottom sub-layer bands."""
    ordered_subs = COMPONENTS[comp].sublayers
    if len(flist) <= 1 or not ordered_subs:
        return _place_phyllotaxis(flist, box), []

    by_sub: dict[str, list[ConstellationFile]] = defaultdict(list)
    for f in flist:
        by_sub[f.sub if f.sub in ordered_subs else "_other"].append(f)

    active_bands = [s for s in ordered_subs if by_sub[s]]
    if by_sub["_other"]:
        active_bands.append("_other")

    weights = [max(1.65, math.sqrt(len(by_sub[b]))) for b in active_bands]
    w_tot = sum(weights)
    inner_x, cur_y = box.x + 14.0, box.y + 28.0
    inner_w, inner_h = box.w - 28.0, box.h - 38.0
    label_pad = 76.0 if comp.startswith("py:") else 64.0
    dot_x0, dot_w = inner_x + label_pad, max(40.0, inner_w - label_pad)

    pos: dict[str, tuple[float, float]] = {}
    bands: list[BandLabel] = []
    for bi, bname in enumerate(active_bands):
        bh = inner_h * (weights[bi] / w_tot)
        bfiles = sorted(by_sub[bname], key=lambda f: (-f.symbols, f.path))
        depth = min(3, round(bi / max(1, len(active_bands) - 1) * 3))
        if bname != "_other":
            bands.append(BandLabel(name=bname, y_mid=cur_y + bh / 2, height=bh, depth=depth))
        pos.update(_place_band_dots(bfiles, dot_x0, dot_w, cur_y, bh))
        cur_y += bh
    return pos, bands


def _spread_ports(
    grouped: dict[str, list[tuple[str, str]]],
    boxes: dict[str, TerritoryBox],
    *,
    sort_target: bool,
) -> dict[tuple[str, str], float]:
    out: dict[tuple[str, str], float] = {}
    for cid, pairs in grouped.items():
        box = boxes[cid]
        pairs.sort(key=lambda pair: boxes[pair[1 if sort_target else 0]].cy)
        n = len(pairs)
        y_top, y_bot = box.y + 34.0, box.y + box.h - 14.0
        for idx, pair in enumerate(pairs):
            out[pair] = (y_top + y_bot) / 2 if n == 1 else y_top + (y_bot - y_top) * (idx / (n - 1))
    return out


def compute_cross_ports(
    pairs: Sequence[tuple[str, str]],
    boxes: dict[str, TerritoryBox],
) -> PortMaps:
    """Distribute exit/entry y-ports evenly along vertical borders for cross-column curves."""
    cross_out: dict[str, list[tuple[str, str]]] = defaultdict(list)
    cross_in: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for cs, ct in pairs:
        ca, cb = COMPONENTS[cs].col, COMPONENTS[ct].col
        py_to_ffi = ca == "py" and cb == "ffi" and cs != "py:codegraph"
        ffi_to_rs = ca == "ffi" and cb == "rs" and not (cs == "ffi:expr" and ct == "rs:pgdorm-erd")
        if py_to_ffi or ffi_to_rs:
            cross_out[cs].append((cs, ct))
            cross_in[ct].append((cs, ct))
    return PortMaps(
        src_y=_spread_ports(cross_out, boxes, sort_target=True),
        tgt_y=_spread_ports(cross_in, boxes, sort_target=False),
    )


def _route_intra_py(cs: str, ct: str, a: TerritoryBox, b: TerritoryBox) -> CubicCurve:
    if ct == "py:enums":
        mid_x = _ENUMS_TRACK_X.get(cs, 276.0)
        p0 = (a.x, a.y + a.h - 16.0)
        p1 = (b.x + b.w, b.cy + (0.0 if cs == "py:model" else -10.0))
        return CubicCurve(p0=p0, c1=(mid_x, p0[1]), c2=(mid_x, p1[1]), p1=p1)
    if cs in ("py:codegraph", "py:testing"):
        p0 = (a.x + a.w, a.cy + 8.0)
        p1 = (b.x, b.y + 34.0)
        dx = p1[0] - p0[0]
        return CubicCurve(
            p0=p0, c1=(p0[0] + dx * 0.52, p0[1]), c2=(p1[0] - dx * 0.52, p1[1]), p1=p1
        )
    dy = b.y - (a.y + a.h)
    if dy < 55.0:
        p0, p1 = (a.cx, a.y + a.h), (b.cx, b.y)
        return CubicCurve(
            p0=p0, c1=(p0[0], p0[1] + dy * 0.45), c2=(p1[0], p1[1] - dy * 0.45), p1=p1
        )
    sx = _SKIP_TRACK_X.get((cs, ct), 312.0)
    p0, p1 = (a.x, a.cy + 10.0), (b.x, b.cy - 6.0)
    return CubicCurve(p0=p0, c1=(sx, p0[1] + 22.0), c2=(sx, p1[1] - 22.0), p1=p1)


def _route_intra_ffi(a: TerritoryBox, b: TerritoryBox) -> CubicCurve:
    going_down = b.cy > a.cy
    if abs(b.cy - a.cy) < 170.0:
        dx = -12.0 if going_down else 12.0
        p0 = (a.cx + dx, a.y + a.h if going_down else a.y)
        p1 = (b.cx + dx, b.y if going_down else b.y + b.h)
        my = (p0[1] + p1[1]) / 2
        return CubicCurve(p0=p0, c1=(p0[0], my), c2=(p1[0], my), p1=p1)
    side_x = 910.0 if going_down else 696.0
    p0 = (a.x + (a.w if going_down else 0.0), a.cy)
    p1 = (b.x + (b.w if going_down else 0.0), b.cy)
    return CubicCurve(p0=p0, c1=(side_x, p0[1]), c2=(side_x, p1[1]), p1=p1)


def _route_intra_rust(cs: str, ct: str, a: TerritoryBox, b: TerritoryBox) -> CubicCurve:
    if cs == "rs:pgdorm-compiler" and ct == "rs:pgdorm-ir":
        p0, p1 = (a.x, a.y + a.h - 14.0), (b.x, b.y + 22.0)
        return CubicCurve(p0=p0, c1=(1014.0, p0[1] + 35.0), c2=(1014.0, p1[1] - 35.0), p1=p1)
    if cs == "rs:pgdorm-wire" and ct == "rs:pgdorm-compiler":
        p0, p1 = (a.cx + 34.0, a.y), (b.cx + 34.0, b.y + b.h)
        my = (p0[1] + p1[1]) / 2
        return CubicCurve(p0=p0, c1=(p0[0], my), c2=(p1[0], my), p1=p1)
    if cs == "rs:pgdorm-wire" and ct == "rs:pgdorm-ir":
        p0, p1 = (a.x + 102.0, a.y + a.h), (b.cx, b.y)
        my = (p0[1] + p1[1]) / 2
        return CubicCurve(p0=p0, c1=(p0[0], my), c2=(p1[0], my), p1=p1)
    p0, p1 = (a.x, a.cy), (b.x + b.w, b.cy + 6.0)
    mx = (p0[0] + p1[0]) / 2
    return CubicCurve(p0=p0, c1=(mx, p0[1]), c2=(mx, p1[1]), p1=p1)


def route_directed_flow(
    cs: str,
    ct: str,
    boxes: dict[str, TerritoryBox],
    ports: PortMaps,
) -> CubicCurve:
    """Compute an obstacle-free cubic Bézier route from `cs` to `ct`."""
    a, b = boxes[cs], boxes[ct]
    ca, cb = COMPONENTS[cs].col, COMPONENTS[ct].col
    if (ca == "py" and cb == "ffi") or (ca == "ffi" and cb == "rs"):
        if cs == "ffi:expr" and ct == "rs:pgdorm-erd":
            p0 = (a.x + a.w, a.y + a.h - 14.0)
            p1 = (b.cx, b.y + b.h)
            return CubicCurve(p0=p0, c1=(1040.0, 716.0), c2=(1300.0, 716.0), p1=p1)
        y0 = ports.src_y.get((cs, ct), a.cy)
        y1 = ports.tgt_y.get((cs, ct), b.cy)
        p0, p1 = (a.x + a.w, y0), (b.x, y1)
        dx = p1[0] - p0[0]
        return CubicCurve(
            p0=p0, c1=(p0[0] + dx * 0.45, p0[1]), c2=(p1[0] - dx * 0.45, p1[1]), p1=p1
        )
    if ca == "py" and cb == "py":
        return _route_intra_py(cs, ct, a, b)
    if ca == "ffi" and cb == "ffi":
        return _route_intra_ffi(a, b)
    if ca == "rs" and cb == "rs":
        return _route_intra_rust(cs, ct, a, b)
    p0, p1 = (a.cx, a.cy), (b.cx, b.cy)
    mx = (p0[0] + p1[0]) / 2
    return CubicCurve(p0=p0, c1=(mx, p0[1]), c2=(mx, p1[1]), p1=p1)


def cubic_point_and_tangent(curve: CubicCurve, t: float) -> tuple[float, float, float]:
    """Return `(x, y, angle_deg)` along `curve` at parameter `t`."""
    p0, c1, c2, p1 = curve.p0, curve.c1, curve.c2, curve.p1
    u = 1.0 - t
    x = u**3 * p0[0] + 3 * u**2 * t * c1[0] + 3 * u * t**2 * c2[0] + t**3 * p1[0]
    y = u**3 * p0[1] + 3 * u**2 * t * c1[1] + 3 * u * t**2 * c2[1] + t**3 * p1[1]
    dx = 3 * u**2 * (c1[0] - p0[0]) + 6 * u * t * (c2[0] - c1[0]) + 3 * t**2 * (p1[0] - c2[0])
    dy = 3 * u**2 * (c1[1] - p0[1]) + 6 * u * t * (c2[1] - c1[1]) + 3 * t**2 * (p1[1] - c2[1])
    return x, y, math.degrees(math.atan2(dy, dx))
