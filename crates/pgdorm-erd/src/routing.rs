use std::collections::HashMap;
use std::fmt::Write;

use pgdorm_ir::schema::{ForeignKeyDef, ReferentialAction, TableDef};

use super::layout::{CardLayout, ErdLayout, GutterSpan};
use super::style::{format_period_cols, CORNER_R, HEADER_H};

pub(super) struct RoutedFk {
    pub(super) px: i32,
    pub(super) py: i32,
    pub(super) dir_p: i32,
    pub(super) cx: i32,
    pub(super) cy: i32,
    pub(super) dir_c: i32,
    pub(super) parent_extra_ys: Vec<i32>,
    pub(super) child_extra_ys: Vec<i32>,
    pub(super) points: Vec<(i32, i32)>,
    pub(super) path_d: String,
    pub(super) is_nullable: bool,
    pub(super) is_one_to_one: bool,
    pub(super) chip_text: Option<&'static str>,
    pub(super) tooltip: String,
}

pub(super) fn route_all_fks(layout: &ErdLayout<'_>) -> Vec<RoutedFk> {
    let mut pending = collect_pending_fks(layout);
    fan_column_ports(layout, &mut pending);
    let mut track_used: Vec<usize> = vec![0; layout.gutters.len()];
    let track_totals = count_gutter_requests(layout, &pending);

    let mut out = Vec::with_capacity(pending.len());
    for p in pending {
        let child = &layout.layouts[p.child_idx];
        let parent = &layout.layouts[p.parent_idx];
        let px = if p.dir_p > 0 {
            parent.x + parent.w
        } else {
            parent.x
        };
        let cx = if p.dir_c > 0 {
            child.x + child.w
        } else {
            child.x
        };

        let mut pts = build_waypoints(layout, &p, px, cx, &mut track_used, &track_totals);
        simplify_collinear(&mut pts);
        if polyline_hits_any_card(&pts, &layout.layouts) {
            pts = perimeter_fallback(layout, px, p.py, cx, p.cy, &mut track_used, &track_totals);
            simplify_collinear(&mut pts);
        }

        let path_d = polyline_to_rounded_d(&pts, CORNER_R);
        let is_nullable = p.fk.columns.iter().any(|cn| {
            child
                .table
                .columns
                .iter()
                .any(|c| &c.name == cn && c.nullable)
        });
        let is_one_to_one = is_one_to_one_fk(child.table, p.fk);
        let chip_text = p.fk.on_delete.as_ref().and_then(action_chip);
        let tooltip = format_tooltip(child.table, parent.table, p.fk, is_one_to_one, is_nullable);

        out.push(RoutedFk {
            px,
            py: p.py,
            dir_p: p.dir_p,
            cx,
            cy: p.cy,
            dir_c: p.dir_c,
            parent_extra_ys: extra_col_ys(parent, &p.fk.ref_columns),
            child_extra_ys: extra_col_ys(child, &p.fk.columns),
            points: pts,
            path_d,
            is_nullable,
            is_one_to_one,
            chip_text,
            tooltip,
        });
    }
    out
}

fn count_gutter_requests(layout: &ErdLayout<'_>, pending: &[PendingFk<'_>]) -> Vec<usize> {
    let mut totals = vec![0usize; layout.gutters.len()];
    for p in pending {
        let pr = layout.layouts[p.parent_idx].rank;
        let cr = layout.layouts[p.child_idx].rank;
        if pr == cr {
            if let Some(slot) = totals.get_mut(pr + 1) {
                *slot += 1;
            }
        } else {
            let (lo, hi) = (pr.min(cr), pr.max(cr));
            for slot in totals.iter_mut().take(hi + 1).skip(lo + 1) {
                *slot += 1;
            }
        }
    }
    totals
}

fn alloc_track_x(gutters: &[GutterSpan], g: usize, used: &mut [usize], totals: &[usize]) -> i32 {
    let Some(span) = gutters.get(g) else {
        return 0;
    };
    let idx = used[g];
    used[g] += 1;
    let total = totals[g].max(used[g]).max(1);
    let pad = if g == 0 || g + 1 == gutters.len() {
        18
    } else {
        32
    };
    let lo = (span.left + pad).min((span.left + span.right) / 2);
    let hi = (span.right - pad).max(lo);
    if total == 1 || hi <= lo {
        (span.left + span.right) / 2
    } else {
        lo + (idx as i32) * (hi - lo) / ((total as i32) - 1)
    }
}

fn build_waypoints(
    layout: &ErdLayout<'_>,
    p: &PendingFk<'_>,
    px: i32,
    cx: i32,
    used: &mut [usize],
    totals: &[usize],
) -> Vec<(i32, i32)> {
    let pr = layout.layouts[p.parent_idx].rank;
    let cr = layout.layouts[p.child_idx].rank;
    let child_glob = layout.layouts[p.child_idx].idx;
    if pr == cr {
        let tx = alloc_track_x(&layout.gutters, pr + 1, used, totals);
        return vec![(px, p.py), (tx, p.py), (tx, p.cy), (cx, p.cy)];
    }
    if pr.abs_diff(cr) == 1 {
        let g = pr.max(cr);
        let tx = alloc_track_x(&layout.gutters, g, used, totals);
        return vec![(px, p.py), (tx, p.py), (tx, p.cy), (cx, p.cy)];
    }
    let edge_id = layout.fk_edge_ids.get(&(child_glob, p.fk_idx)).copied();
    let mut pts = vec![(px, p.py)];
    if pr < cr {
        let mut cur_y = p.py;
        for r in (pr + 1)..cr {
            let tx = alloc_track_x(&layout.gutters, r, used, totals);
            let lane_y = edge_id
                .and_then(|eid| layout.dummy_y.get(&(eid, r)).copied())
                .unwrap_or(layout.top_corridor_y);
            pts.push((tx, cur_y));
            pts.push((tx, lane_y));
            cur_y = lane_y;
        }
        let tx_end = alloc_track_x(&layout.gutters, cr, used, totals);
        pts.push((tx_end, cur_y));
        pts.push((tx_end, p.cy));
    } else {
        let mut cur_y = p.py;
        for r in ((cr + 1)..pr).rev() {
            let tx = alloc_track_x(&layout.gutters, r + 1, used, totals);
            let lane_y = edge_id
                .and_then(|eid| layout.dummy_y.get(&(eid, r)).copied())
                .unwrap_or(layout.bottom_corridor_y);
            pts.push((tx, cur_y));
            pts.push((tx, lane_y));
            cur_y = lane_y;
        }
        let tx_end = alloc_track_x(&layout.gutters, cr + 1, used, totals);
        pts.push((tx_end, cur_y));
        pts.push((tx_end, p.cy));
    }
    pts.push((cx, p.cy));
    pts
}

fn perimeter_fallback(
    layout: &ErdLayout<'_>,
    px: i32,
    py: i32,
    cx: i32,
    cy: i32,
    used: &mut [usize],
    totals: &[usize],
) -> Vec<(i32, i32)> {
    let mid_y = (py + cy) / 2;
    let lane_y =
        if (mid_y - layout.top_corridor_y).abs() <= (layout.bottom_corridor_y - mid_y).abs() {
            layout.top_corridor_y
        } else {
            layout.bottom_corridor_y
        };
    let g_start = nearest_gutter(&layout.gutters, px);
    let g_end = nearest_gutter(&layout.gutters, cx);
    let tx1 = alloc_track_x(&layout.gutters, g_start, used, totals);
    let tx2 = alloc_track_x(&layout.gutters, g_end, used, totals);
    vec![
        (px, py),
        (tx1, py),
        (tx1, lane_y),
        (tx2, lane_y),
        (tx2, cy),
        (cx, cy),
    ]
}

fn nearest_gutter(gutters: &[GutterSpan], x: i32) -> usize {
    gutters
        .iter()
        .enumerate()
        .min_by_key(|(_, s)| (x - s.left).abs().min((x - s.right).abs()))
        .map_or(0, |(i, _)| i)
}

fn simplify_collinear(pts: &mut Vec<(i32, i32)>) {
    pts.dedup();
    let mut i = 1;
    while i + 1 < pts.len() {
        let (a, b, c) = (pts[i - 1], pts[i], pts[i + 1]);
        if (a.0 == b.0 && b.0 == c.0) || (a.1 == b.1 && b.1 == c.1) {
            pts.remove(i);
        } else {
            i += 1;
        }
    }
}

pub(super) fn polyline_hits_any_card(pts: &[(i32, i32)], cards: &[CardLayout<'_>]) -> bool {
    pts.windows(2).any(|w| {
        cards
            .iter()
            .any(|c| segment_hits_card_interior(w[0], w[1], c))
    })
}

pub(super) fn segment_hits_card_interior(a: (i32, i32), b: (i32, i32), c: &CardLayout<'_>) -> bool {
    let (rx1, ry1, rx2, ry2) = (c.x, c.y, c.x + c.w, c.y + c.h);
    if a.1 == b.1 {
        let y = a.1;
        if y <= ry1 || y >= ry2 {
            return false;
        }
        let (lx, hx) = (a.0.min(b.0), a.0.max(b.0));
        lx < rx2 && hx > rx1
    } else if a.0 == b.0 {
        let x = a.0;
        if x <= rx1 || x >= rx2 {
            return false;
        }
        let (ly, hy) = (a.1.min(b.1), a.1.max(b.1));
        ly < ry2 && hy > ry1
    } else {
        false
    }
}

fn polyline_to_rounded_d(pts: &[(i32, i32)], radius: i32) -> String {
    let mut d = String::with_capacity(pts.len() * 20);
    let Some(&(sx, sy)) = pts.first() else {
        return d;
    };
    let _ = write!(d, "M {sx} {sy}");
    for i in 1..(pts.len().saturating_sub(1)) {
        let (prev, curr, next) = (pts[i - 1], pts[i], pts[i + 1]);
        let len1 = (curr.0 - prev.0).abs() + (curr.1 - prev.1).abs();
        let len2 = (next.0 - curr.0).abs() + (next.1 - curr.1).abs();
        let r = radius.min(len1 / 2).min(len2 / 2);
        if r <= 1 {
            let _ = write!(d, " L {} {}", curr.0, curr.1);
            continue;
        }
        let (dx1, dy1) = ((curr.0 - prev.0).signum(), (curr.1 - prev.1).signum());
        let (dx2, dy2) = ((next.0 - curr.0).signum(), (next.1 - curr.1).signum());
        let _ = write!(
            d,
            " L {} {} Q {} {} {} {}",
            curr.0 - dx1 * r,
            curr.1 - dy1 * r,
            curr.0,
            curr.1,
            curr.0 + dx2 * r,
            curr.1 + dy2 * r
        );
    }
    if let Some(&(ex, ey)) = pts.last().filter(|_| pts.len() >= 2) {
        let _ = write!(d, " L {ex} {ey}");
    }
    d
}

pub(super) struct PendingFk<'a> {
    pub(super) fk_idx: usize,
    pub(super) fk: &'a ForeignKeyDef,
    pub(super) child_idx: usize,
    pub(super) parent_idx: usize,
    pub(super) dir_p: i32,
    pub(super) dir_c: i32,
    pub(super) parent_col: &'a str,
    pub(super) child_col: &'a str,
    pub(super) raw_py: i32,
    pub(super) raw_cy: i32,
    pub(super) py: i32,
    pub(super) cy: i32,
}

pub(super) fn collect_pending_fks<'a>(layout: &'a ErdLayout<'a>) -> Vec<PendingFk<'a>> {
    let mut pending = Vec::new();
    for (child_idx, child) in layout.layouts.iter().enumerate() {
        for (fk_idx, fk) in child.table.foreign_keys.iter().enumerate() {
            let Some(parent_glob) = layout.index.resolve_fk_target(child.table, fk) else {
                continue;
            };
            if layout.lookup_set.contains(&parent_glob) {
                continue;
            }
            let Some(&parent_idx) = layout.glob_to_layout.get(&parent_glob) else {
                continue;
            };
            let parent = &layout.layouts[parent_idx];
            let (dir_p, dir_c) = if parent.rank < child.rank {
                (1, -1)
            } else if parent.rank > child.rank {
                (-1, 1)
            } else {
                (1, 1)
            };
            let child_col = fk.columns.first().map_or("", String::as_str);
            let parent_col = fk.ref_columns.first().map_or("", String::as_str);
            let raw_cy = *child.col_y.get(child_col).unwrap_or(&(child.y + HEADER_H));
            let raw_py = *parent
                .col_y
                .get(parent_col)
                .unwrap_or(&(parent.y + HEADER_H));
            pending.push(PendingFk {
                fk_idx,
                fk,
                child_idx,
                parent_idx,
                dir_p,
                dir_c,
                parent_col,
                child_col,
                raw_py,
                raw_cy,
                py: raw_py,
                cy: raw_cy,
            });
        }
    }
    pending.sort_by_key(|p| {
        let dy = p.raw_cy - p.raw_py;
        let nest_key = if dy <= 0 {
            (0, p.raw_cy)
        } else {
            (1, -p.raw_cy)
        };
        (
            layout.layouts[p.parent_idx].rank,
            nest_key,
            p.raw_py,
            p.child_idx,
            p.fk_idx,
        )
    });
    pending
}

type PortGroupKey<'a> = (usize, i32, &'a str);
type PortAttachment = (usize, bool, i32, i32);

pub(super) fn fan_column_ports<'a>(layout: &ErdLayout<'a>, pending: &mut [PendingFk<'a>]) {
    let mut groups: HashMap<PortGroupKey<'a>, Vec<PortAttachment>> = HashMap::new();
    for (ei, p) in pending.iter().enumerate() {
        let child = &layout.layouts[p.child_idx];
        let parent = &layout.layouts[p.parent_idx];
        groups
            .entry((p.parent_idx, p.dir_p, p.parent_col))
            .or_default()
            .push((ei, true, p.raw_cy, child.x));
        groups
            .entry((p.child_idx, p.dir_c, p.child_col))
            .or_default()
            .push((ei, false, p.raw_py, parent.x));
    }
    for items in groups.values_mut() {
        if items.len() <= 1 {
            continue;
        }
        items.sort_by_key(|&(ei, is_p, opp_y, opp_x)| (opp_y, opp_x, ei, !is_p));
        let k = items.len() as i32;
        let span = ((k - 1) * 4).min(14);
        for (slot, &(ei, is_parent, _, _)) in items.iter().enumerate() {
            let offset = -span / 2 + (slot as i32) * span / (k - 1);
            if is_parent {
                pending[ei].py = pending[ei].raw_py + offset;
            } else {
                pending[ei].cy = pending[ei].raw_cy + offset;
            }
        }
    }
}

pub(super) fn extra_col_ys(card: &CardLayout<'_>, cols: &[String]) -> Vec<i32> {
    cols.iter()
        .skip(1)
        .filter_map(|c| card.col_y.get(c.as_str()).copied())
        .collect()
}

pub(super) fn action_chip(act: &ReferentialAction) -> Option<&'static str> {
    match act {
        ReferentialAction::NoAction => None,
        ReferentialAction::Cascade => Some("CASCADE"),
        ReferentialAction::Restrict => Some("RESTRICT"),
        ReferentialAction::SetNull(_) => Some("SET NULL"),
        ReferentialAction::SetDefault => Some("SET DEFAULT"),
    }
}

pub(super) fn format_tooltip(
    child: &TableDef,
    parent: &TableDef,
    fk: &ForeignKeyDef,
    is_1_to_1: bool,
    is_nullable: bool,
) -> String {
    let card = if is_1_to_1 { "1:1" } else { "1:N" };
    let null_str = if is_nullable { ", nullable" } else { "" };
    let del_str = fk
        .on_delete
        .as_ref()
        .map_or_else(String::new, |a| format!(", ON DELETE {}", a.to_sql()));
    format!(
        "{}.{} → {}.{} ({card}{null_str}{del_str})",
        child.name,
        format_period_cols(&fk.columns, fk.period),
        parent.name,
        format_period_cols(&fk.ref_columns, fk.period)
    )
}

pub(super) fn is_one_to_one_fk(table: &TableDef, fk: &ForeignKeyDef) -> bool {
    let pk_cols = table.primary_key_columns();
    if !pk_cols.is_empty()
        && fk.columns.len() >= pk_cols.len()
        && pk_cols
            .iter()
            .all(|pk| fk.columns.iter().any(|c| c.as_str() == *pk))
    {
        return true;
    }
    fk.columns.len() == 1
        && table
            .columns
            .iter()
            .any(|c| c.name == fk.columns[0] && c.unique)
}
