"""Pure-Python deterministic vector SVG ERD layout & renderer (`to_svg_erd`)."""

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass

from pgdorm.model._rules import HasTables, table_info, validate_schema_set
from pgdorm.model._schema._meta import AnyTable, Table
from pgdorm.model._schema._type_table import TypeTable

_BOX_W = 240
_HEADER_H = 28
_ROW_H = 18
_PAD_X = 48
_PAD_Y = 36
_GHOST_H = 32
_MARGIN = 24


def _xml_escape(text: str) -> str:
    return (
        text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    )


def _iter_erd_tables(items: tuple[object, ...]) -> list[AnyTable]:
    raw: list[AnyTable] = []
    for item in items:
        if not isinstance(item, type) and isinstance(item, HasTables):
            raw.extend(
                t for t in item.tables if isinstance(t, type) and issubclass(t, (Table, TypeTable))
            )
        elif isinstance(item, type) and issubclass(item, (Table, TypeTable)):
            raw.append(item)
    return raw


def _flatten_erd_tables(items: tuple[object, ...]) -> list[AnyTable]:
    dedup: list[AnyTable] = []
    seen: set[int] = set()
    for t in _iter_erd_tables(items):
        root_raw = t.__pg_meta__.sti_root
        root: AnyTable = (
            root_raw
            if isinstance(root_raw, type) and issubclass(root_raw, (Table, TypeTable))
            else t
        )
        if id(root) not in seen:
            seen.add(id(root))
            dedup.append(root)
    return dedup


def _table_key(t: AnyTable) -> tuple[str | None, str]:
    meta = t.__pg_meta__
    return (meta.schema, meta.table)


@dataclass(frozen=True, kw_only=True, slots=True)
class _BoxLayout:
    table: AnyTable
    x: int
    y: int
    w: int
    h: int
    ghost: bool


def _collect_edges(
    tables: list[AnyTable],
) -> list[tuple[tuple[str | None, str], tuple[str | None, str]]]:
    keys = {_table_key(t) for t in tables}
    edges: list[tuple[tuple[str | None, str], tuple[str | None, str]]] = []
    for t in tables:
        src = _table_key(t)
        meta = t.__pg_meta__
        for fk in (*meta.resolved_fks, *meta.logical_fks):
            dst = (fk.ref_schema, fk.ref_table)
            if dst in keys:
                edges.append((src, dst))
    return edges


def _filter_focus(
    tables: list[AnyTable],
    edges: list[tuple[tuple[str | None, str], tuple[str | None, str]]],
    focus: Sequence[AnyTable],
) -> tuple[list[AnyTable], set[tuple[str | None, str]]]:
    focus_keys = {
        (f_meta.schema, f_meta.table)
        for f in focus
        for f_meta in (table_info(f.__pg_meta__.sti_root or f),)
    }
    neighbors: set[tuple[str | None, str]] = set()
    for src, dst in edges:
        if src in focus_keys and dst not in focus_keys:
            neighbors.add(dst)
        elif dst in focus_keys and src not in focus_keys:
            neighbors.add(src)
    kept = [t for t in tables if _table_key(t) in focus_keys or _table_key(t) in neighbors]
    return kept, neighbors


def _relax_ranks_once(
    rank: dict[tuple[str | None, str], int],
    edges: list[tuple[tuple[str | None, str], tuple[str | None, str]]],
    cap: int,
) -> bool:
    changed = False
    for src, dst in edges:
        if src == dst or src not in rank or dst not in rank:
            continue
        if rank[src] < rank[dst] + 1:
            rank[src] = min(rank[dst] + 1, cap)
            changed = True
    return changed


def _assign_layers(
    tables: list[AnyTable],
    edges: list[tuple[tuple[str | None, str], tuple[str | None, str]]],
) -> list[list[AnyTable]]:
    rank: dict[tuple[str | None, str], int] = {_table_key(t): 0 for t in tables}
    remaining = len(tables)
    while remaining > 0 and _relax_ranks_once(rank, edges, len(tables)):
        remaining -= 1
    max_cols_per_row = 4
    buckets: dict[int, list[AnyTable]] = {}
    for t in tables:
        buckets.setdefault(rank[_table_key(t)], []).append(t)
    rows: list[list[AnyTable]] = []
    for r in sorted(buckets):
        grp = buckets[r]
        rows.extend(grp[i : i + max_cols_per_row] for i in range(0, len(grp), max_cols_per_row))
    return rows


def _layout_boxes(
    rows: list[list[AnyTable]],
    ghosts: set[tuple[str | None, str]],
    *,
    top_offset: int,
) -> tuple[dict[tuple[str | None, str], _BoxLayout], int, int]:
    layouts: dict[tuple[str | None, str], _BoxLayout] = {}
    cur_y = _MARGIN + top_offset
    max_w = _MARGIN * 2 + _BOX_W
    for row in rows:
        cur_x = _MARGIN
        row_h = 0
        for t in row:
            key = _table_key(t)
            is_ghost = key in ghosts
            ncols = len(t.__pg_meta__.column_order)
            h = _GHOST_H if is_ghost else _HEADER_H + max(1, ncols) * _ROW_H + 8
            layouts[key] = _BoxLayout(table=t, x=cur_x, y=cur_y, w=_BOX_W, h=h, ghost=is_ghost)
            cur_x += _BOX_W + _PAD_X
            row_h = max(row_h, h)
        max_w = max(max_w, cur_x - _PAD_X + _MARGIN)
        cur_y += row_h + _PAD_Y
    return layouts, max_w, max(cur_y - _PAD_Y + _MARGIN, 100)


def _render_style(pfx: str) -> str:
    return (
        "<style>"
        "svg.pgdorm-erd{--dorm-d-bg:#fdfaf4;--dorm-d-card:#ffffff;--dorm-d-border:#b8a99a;"
        "--dorm-d-head:#ebe1d1;--dorm-d-text:#231f1a;--dorm-d-muted:#6c6258;--dorm-d-edge:#8a7968;"
        "font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:11px;"
        "background:var(--dorm-d-bg)}"
        "@media (prefers-color-scheme: dark){svg.pgdorm-erd{--dorm-d-bg:#1a1613;"
        "--dorm-d-card:#26201c;--dorm-d-border:#55483e;--dorm-d-head:#342b24;"
        "--dorm-d-text:#f0e8dc;--dorm-d-muted:#a99b8d;--dorm-d-edge:#8e7d6d}}"
        ".tbl rect{fill:var(--dorm-d-card);stroke:var(--dorm-d-border);stroke-width:1.2;rx:6}"
        ".tbl .hd{fill:var(--dorm-d-head)}"
        ".tbl text{fill:var(--dorm-d-text)}"
        ".tbl .ty{fill:var(--dorm-d-muted);font-size:10px}"
        ".ghost{opacity:.55}.ghost rect{fill:var(--dorm-d-card);stroke:var(--dorm-d-border);"
        "stroke-width:1.2;rx:6;stroke-dasharray:4 3}"
        ".edge{fill:none;stroke:var(--dorm-d-edge);stroke-width:1.2}"
        ".banner{fill:var(--dorm-d-muted);font-weight:600;font-size:12px}"
        "</style>"
        f'<defs><filter id="{pfx}-shadow">'
        '<feDropShadow dx="0" dy="1" stdDeviation="1.5" flood-opacity="0.08"/>'
        "</filter></defs>"
    )


def _render_box(box: _BoxLayout, pfx: str) -> str:
    meta = box.table.__pg_meta__
    tname = meta.table
    schema = meta.schema
    label = f"{schema}.{tname}" if schema else tname
    comment = meta.comment
    cls_attr = 'class="ghost"' if box.ghost else 'class="tbl"'
    parts: list[str] = [f'<g {cls_attr} transform="translate({box.x},{box.y})">']
    if comment:
        parts.append(f"<title>{_xml_escape(f'{tname} — {comment}')}</title>")
    parts.append(f'<rect width="{box.w}" height="{box.h}" filter="url(#{pfx}-shadow)"/>')
    if box.ghost:
        parts.append(f'<text x="10" y="20" font-weight="600">{_xml_escape(label)}</text></g>')
        return "".join(parts)
    parts.append(f'<rect class="hd" width="{box.w}" height="{_HEADER_H}"/>')
    parts.append(f'<text x="10" y="18" font-weight="600">{_xml_escape(label)}</text>')
    cols = meta.columns
    y = _HEADER_H + 14
    for cname in meta.column_order:
        col = cols[cname]
        title_tag = f"<title>{_xml_escape(col.comment)}</title>" if col.comment else ""
        parts.append(f'<text x="10" y="{y}">{title_tag}{_xml_escape(cname)}</text>')
        parts.append(
            f'<text class="ty" x="{box.w - 10}" y="{y}" text-anchor="end">'
            f"{_xml_escape(col.pg_type)}</text>"
        )
        y += _ROW_H
    parts.append("</g>")
    return "".join(parts)


def _render_edges(
    edges: list[tuple[tuple[str | None, str], tuple[str | None, str]]],
    layouts: dict[tuple[str | None, str], _BoxLayout],
) -> list[str]:
    out: list[str] = []
    seen: set[tuple[tuple[str | None, str], tuple[str | None, str]]] = set()
    for src, dst in edges:
        if (src, dst) in seen or src not in layouts or dst not in layouts:
            continue
        seen.add((src, dst))
        sb, db = layouts[src], layouts[dst]
        if src == dst:
            x0, y0 = sb.x + sb.w, sb.y + 16
            out.append(
                f'<path class="edge" d="M{x0},{y0} '
                f'C{x0 + 28},{y0 - 16} {x0 + 28},{y0 + 20} {x0},{y0 + 8}"/>'
            )
        else:
            x1, y1 = sb.x + sb.w // 2, sb.y
            x2, y2 = db.x + db.w // 2, db.y + db.h
            my = (y1 + y2) // 2
            out.append(f'<path class="edge" d="M{x1},{y1} C{x1},{my} {x2},{my} {x2},{y2}"/>')
    return out


def to_svg_erd(
    *items: object, focus: Sequence[AnyTable] | None = None
) -> str:  # typing-boundary: heterogeneous Table/Registry items
    """Render a deterministic, dark-mode-aware pure-Python SVG Entity-Relationship Diagram."""
    tables = _flatten_erd_tables(items)
    validate_schema_set(tables)
    edges = _collect_edges(tables)
    ghosts: set[tuple[str | None, str]] = set()
    banner = ""
    top_offset = 0
    if focus:
        tables, ghosts = _filter_focus(tables, edges, focus)
        kept_keys = {_table_key(t) for t in tables}
        edges = [e for e in edges if e[0] in kept_keys and e[1] in kept_keys]
        focus_names = ", ".join(str(f.__pg_table__) for f in focus)
        banner = (
            f'<text class="banner" x="{_MARGIN}" y="22">'
            f"ERD excerpt: {_xml_escape(focus_names)}</text>"
        )
        top_offset = 24
    rows = _assign_layers(tables, edges)
    layouts, width, height = _layout_boxes(rows, ghosts, top_offset=top_offset)
    key_str = "|".join(sorted(f"{s or ''}.{n}" for s, n in (_table_key(t) for t in tables)))
    pfx = f"erd-{hashlib.sha256(key_str.encode()).hexdigest()[:8]}"
    parts: list[str] = [
        f'<svg class="pgdorm-erd" xmlns="http://www.w3.org/2000/svg" '
        f'viewBox="0 0 {width} {height}" width="{width}" height="{height}">',
        _render_style(pfx),
    ]
    if banner:
        parts.append(banner)
    parts.extend(_render_edges(edges, layouts))
    parts.extend(_render_box(layouts[_table_key(t)], pfx) for t in tables)
    parts.append("</svg>")
    return "".join(parts)


__all__ = ["to_svg_erd"]
