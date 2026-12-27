"""Deterministic 16:9 3-band pure-Python layout and obstacle-aware routing."""

import hashlib
import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass

from _compat import frozendict
from archmap.constellation_data import COMPONENTS, BandId, ConstellationFile

CANVAS_W = 1440
CANVAS_H = 810

_BAND_RANK: frozendict[BandId, int] = frozendict({"band3": 3, "band2": 2, "band1": 1})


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
    src_x: dict[tuple[str, str], float]
    tgt_x: dict[tuple[str, str], float]


# Exact 16:9 widescreen (1440x810) with 3 horizontal architectural bands and express corridors:
# - Band 3 (top): Migrations, Facade, Testing & CodeGraph (y=98..272)
# - Band 2 (mid): Typed SQL Compiler & 1-RTT Binary Wire Engine (y=330..500)
# - Band 1 (bot): Foundation & Schema IR (y=558..720)
_BOX_SPECS: frozendict[str, tuple[float, float, float, float]] = frozendict(
    {
        "py:migrate": (56.0, 98.0, 456.0, 174.0),
        "py:pgdorm": (536.0, 98.0, 172.0, 174.0),
        "py:testing": (732.0, 98.0, 206.0, 174.0),
        "py:codegraph": (962.0, 98.0, 422.0, 174.0),
        "py:query": (56.0, 330.0, 634.0, 170.0),
        "py:runtime": (750.0, 330.0, 634.0, 170.0),
        "py:model": (56.0, 558.0, 790.0, 162.0),
        "py:enums": (878.0, 558.0, 238.0, 162.0),
        "py:_compat": (1146.0, 558.0, 238.0, 162.0),
    }
)

_CENTER_SKIP_X: frozendict[tuple[str, str], float] = frozendict(
    {
        ("py:migrate", "py:enums"): 706.0,
        ("py:migrate", "py:_compat"): 700.0,
        ("py:pgdorm", "py:model"): 716.0,
        ("py:pgdorm", "py:enums"): 724.0,
        ("py:pgdorm", "py:_compat"): 732.0,
        ("py:codegraph", "py:model"): 740.0,
    }
)


def _unit_hash(key: str) -> float:
    digest = hashlib.blake2b(key.encode("utf-8"), digest_size=4).digest()
    return int.from_bytes(digest, "big") / 0xFFFFFFFF


def compute_territories(present: set[str]) -> dict[str, TerritoryBox]:
    """Return active 16:9 3-band territory boxes keyed by component id."""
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
    rows = 1 if (n <= 8 or bh < 22) else (2 if n <= 24 else 3)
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
    rx, ry = inner_w * 0.38, inner_h * 0.36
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

    weights = [max(1.55, math.sqrt(len(by_sub[b]))) for b in active_bands]
    w_tot = sum(weights)
    inner_x, cur_y = box.x + 14.0, box.y + 28.0
    inner_w, inner_h = box.w - 28.0, box.h - 38.0
    label_pad = 78.0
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


def _spread_x_ports(
    grouped: dict[str, list[tuple[str, str]]],
    boxes: dict[str, TerritoryBox],
    *,
    sort_target: bool,
) -> dict[tuple[str, str], float]:
    out: dict[tuple[str, str], float] = {}
    for cid, pairs in grouped.items():
        box = boxes[cid]
        pairs.sort(key=lambda pair: boxes[pair[1 if sort_target else 0]].cx)
        n = len(pairs)
        x_left, x_right = box.x + 36.0, box.x + box.w - 36.0
        for idx, pair in enumerate(pairs):
            out[pair] = (
                (x_left + x_right) / 2 if n == 1 else x_left + (x_right - x_left) * (idx / (n - 1))
            )
    return out


def compute_cross_ports(
    pairs: Sequence[tuple[str, str]],
    boxes: dict[str, TerritoryBox],
) -> PortMaps:
    """Distribute bottom/top x-ports evenly along horizontal borders for adjacent-band flows."""
    adj_out: dict[str, list[tuple[str, str]]] = defaultdict(list)
    adj_in: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for cs, ct in pairs:
        if _BAND_RANK[COMPONENTS[cs].band] - _BAND_RANK[COMPONENTS[ct].band] == 1:
            adj_out[cs].append((cs, ct))
            adj_in[ct].append((cs, ct))
    return PortMaps(
        src_x=_spread_x_ports(adj_out, boxes, sort_target=True),
        tgt_x=_spread_x_ports(adj_in, boxes, sort_target=False),
    )


def _route_same_band(a: TerritoryBox, b: TerritoryBox) -> CubicCurve:
    going_right = b.cx > a.cx
    gap = (b.x - (a.x + a.w)) if going_right else (a.x - (b.x + b.w))
    if gap < 80.0:
        p0 = (a.x + a.w if going_right else a.x, a.cy)
        p1 = (b.x if going_right else b.x + b.w, b.cy)
        mx = (p0[0] + p1[0]) / 2
        return CubicCurve(p0=p0, c1=(mx, p0[1]), c2=(mx, p1[1]), p1=p1)
    # Non-adjacent cards in the same band arc cleanly along the outer rim of the band.
    rim_y = a.y - 16.0 if a.y < 200.0 else a.y + a.h + 16.0
    p0 = (a.cx, a.y if a.y < 200.0 else a.y + a.h)
    p1 = (b.cx, b.y if a.y < 200.0 else b.y + b.h)
    return CubicCurve(p0=p0, c1=(p0[0], rim_y), c2=(p1[0], rim_y), p1=p1)


def _route_skip_band(cs: str, ct: str, a: TerritoryBox, b: TerritoryBox) -> CubicCurve:
    if cs == "py:migrate" and ct == "py:model":
        p0, p1 = (a.x, a.cy), (b.x, b.cy)
        return CubicCurve(p0=p0, c1=(18.0, p0[1] + 40.0), c2=(18.0, p1[1] - 40.0), p1=p1)
    if cs == "py:codegraph" and ct in ("py:enums", "py:_compat"):
        lane = 1412.0 if ct == "py:enums" else 1424.0
        p0, p1 = (a.x + a.w, a.cy), (b.x + b.w, b.cy)
        return CubicCurve(p0=p0, c1=(lane, p0[1] + 40.0), c2=(lane, p1[1] - 40.0), p1=p1)
    lane = _CENTER_SKIP_X.get((cs, ct), 720.0)
    p0 = (min(a.x + a.w - 16.0, max(a.x + 16.0, lane)), a.y + a.h)
    p1 = (min(b.x + b.w - 16.0, max(b.x + 16.0, lane)), b.y)
    return CubicCurve(p0=p0, c1=(lane, p0[1] + 75.0), c2=(lane, p1[1] - 75.0), p1=p1)


def route_directed_flow(
    cs: str,
    ct: str,
    boxes: dict[str, TerritoryBox],
    ports: PortMaps,
) -> CubicCurve:
    """Compute an obstacle-free cubic Bézier route from `cs` to `ct`."""
    a, b = boxes[cs], boxes[ct]
    delta = _BAND_RANK[COMPONENTS[cs].band] - _BAND_RANK[COMPONENTS[ct].band]
    if delta == 0:
        return _route_same_band(a, b)
    if delta == 1:
        x0 = ports.src_x.get((cs, ct), a.cx)
        x1 = ports.tgt_x.get((cs, ct), b.cx)
        p0, p1 = (x0, a.y + a.h), (x1, b.y)
        my = (p0[1] + p1[1]) / 2
        return CubicCurve(p0=p0, c1=(p0[0], my), c2=(p1[0], my), p1=p1)
    return _route_skip_band(cs, ct, a, b)


def cubic_point_and_tangent(curve: CubicCurve, t: float) -> tuple[float, float, float]:
    """Return `(x, y, angle_deg)` along `curve` at parameter `t`."""
    p0, c1, c2, p1 = curve.p0, curve.c1, curve.c2, curve.p1
    u = 1.0 - t
    x = u**3 * p0[0] + 3 * u**2 * t * c1[0] + 3 * u * t**2 * c2[0] + t**3 * p1[0]
    y = u**3 * p0[1] + 3 * u**2 * t * c1[1] + 3 * u * t**2 * c2[1] + t**3 * p1[1]
    dx = 3 * u**2 * (c1[0] - p0[0]) + 6 * u * t * (c2[0] - c1[0]) + 3 * t**2 * (p1[0] - c2[0])
    dy = 3 * u**2 * (c1[1] - p0[1]) + 6 * u * t * (c2[1] - c1[1]) + 3 * t**2 * (p1[1] - c2[1])
    return x, y, math.degrees(math.atan2(dy, dx))
