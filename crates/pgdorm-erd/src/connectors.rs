use std::fmt::Write;

use super::layout::{CardLayout, ErdLayout};
use super::routing::{route_all_fks, RoutedFk};
use super::style::xml_escape;

#[derive(Clone, Copy, Debug)]
pub(super) struct PlacedChip {
    pub(super) x: i32,
    pub(super) y: i32,
    pub(super) w: i32,
    pub(super) h: i32,
    pub(super) text: &'static str,
}

#[derive(Clone, Copy)]
struct Rect {
    x1: i32,
    y1: i32,
    x2: i32,
    y2: i32,
}

impl Rect {
    fn intersects(self, o: Self) -> bool {
        self.x1 < o.x2 && self.x2 > o.x1 && self.y1 < o.y2 && self.y2 > o.y1
    }

    fn hits_ortho_seg(self, a: (i32, i32), b: (i32, i32)) -> bool {
        let seg = Self {
            x1: a.0.min(b.0) - 2,
            y1: a.1.min(b.1) - 2,
            x2: a.0.max(b.0) + 2,
            y2: a.1.max(b.1) + 2,
        };
        self.intersects(seg)
    }
}

pub(super) fn render_fk_connectors(svg: &mut String, layout: &ErdLayout<'_>) -> Vec<PlacedChip> {
    let routed = route_all_fks(layout);
    for (ei, edge) in routed.iter().enumerate() {
        render_single_edge(svg, edge, ei);
    }
    place_chips(&routed, &layout.layouts)
}

fn render_single_edge(svg: &mut String, edge: &RoutedFk, edge_idx: usize) {
    let _ = writeln!(svg, "  <g class=\"fk-edge\">");
    let _ = writeln!(svg, "    <title>{}</title>", xml_escape(&edge.tooltip));

    let line_cls = if edge.is_nullable {
        "fk-line fk-line--nullable"
    } else {
        "fk-line"
    };

    if !edge.parent_extra_ys.is_empty() {
        let stagger = ((edge_idx as i32) % 3) * 3;
        let stub_x = edge.px + edge.dir_p * (12 + stagger);
        for &ey in &edge.parent_extra_ys {
            let _ = writeln!(
                svg,
                "    <path class=\"{line_cls}\" d=\"M {} {ey} L {stub_x} {ey} L {stub_x} {}\"/>",
                edge.px, edge.py
            );
        }
    }
    if !edge.child_extra_ys.is_empty() {
        let stub_x = edge.cx + edge.dir_c * 18;
        for &ey in &edge.child_extra_ys {
            let _ = writeln!(
                svg,
                "    <path class=\"{line_cls}\" d=\"M {} {ey} L {stub_x} {ey} L {stub_x} {}\"/>",
                edge.cx, edge.cy
            );
        }
    }

    let _ = writeln!(svg, "    <path class=\"fk-halo\" d=\"{}\"/>", edge.path_d);
    let _ = writeln!(
        svg,
        "    <path class=\"{line_cls}\" d=\"{}\"/>",
        edge.path_d
    );

    render_child_markers(svg, edge);
    let p_bar = edge.px + edge.dir_p * 7;
    let _ = writeln!(
        svg,
        "    <path class=\"fk-line\" d=\"M {p_bar} {} L {p_bar} {}\"/>",
        edge.py - 4,
        edge.py + 4
    );
    svg.push_str("  </g>\n");
}

fn render_child_markers(svg: &mut String, edge: &RoutedFk) {
    let (cx, cy, dc) = (edge.cx, edge.cy, edge.dir_c);
    if edge.is_one_to_one {
        let b1 = cx + dc * 7;
        let _ = writeln!(
            svg,
            "    <path class=\"fk-line\" d=\"M {b1} {} L {b1} {}\"/>",
            cy - 4,
            cy + 4
        );
        if edge.is_nullable {
            let ox = cx + dc * 13;
            let _ = writeln!(
                svg,
                "    <circle class=\"fk-opt\" cx=\"{ox}\" cy=\"{cy}\" r=\"3\"/>"
            );
        } else {
            let b2 = cx + dc * 11;
            let _ = writeln!(
                svg,
                "    <path class=\"fk-line\" d=\"M {b2} {} L {b2} {}\"/>",
                cy - 4,
                cy + 4
            );
        }
    } else {
        let fork = cx + dc * 10;
        let _ = writeln!(
            svg,
            "    <path class=\"fk-line\" d=\"M {cx} {} L {fork} {cy} L {cx} {}\"/>",
            cy - 5,
            cy + 5
        );
        if edge.is_nullable {
            let ox = cx + dc * 14;
            let _ = writeln!(
                svg,
                "    <circle class=\"fk-opt\" cx=\"{ox}\" cy=\"{cy}\" r=\"3\"/>"
            );
        } else {
            let bar = cx + dc * 12;
            let _ = writeln!(
                svg,
                "    <path class=\"fk-line\" d=\"M {bar} {} L {bar} {}\"/>",
                cy - 4,
                cy + 4
            );
        }
    }
}

pub(super) fn place_chips(routed: &[RoutedFk], cards: &[CardLayout<'_>]) -> Vec<PlacedChip> {
    let mut obstacles: Vec<Rect> = cards
        .iter()
        .map(|c| Rect {
            x1: c.x - 3,
            y1: c.y - 3,
            x2: c.x + c.w + 3,
            y2: c.y + c.h + 3,
        })
        .collect();
    for e in routed {
        obstacles.push(Rect {
            x1: e.px.min(e.px + e.dir_p * 18) - 2,
            y1: e.py - 8,
            x2: e.px.max(e.px + e.dir_p * 18) + 2,
            y2: e.py + 8,
        });
        obstacles.push(Rect {
            x1: e.cx.min(e.cx + e.dir_c * 20) - 2,
            y1: e.cy - 8,
            x2: e.cx.max(e.cx + e.dir_c * 20) + 2,
            y2: e.cy + 8,
        });
    }

    let mut chips = Vec::new();
    for (ei, edge) in routed.iter().enumerate() {
        let Some(text) = edge.chip_text else {
            continue;
        };
        let pw = (text.len() as i32) * 6 + 12;
        let ph = 16;
        let spot = find_chip_spot(ei, routed, pw, ph, &obstacles, true)
            .or_else(|| find_chip_spot(ei, routed, pw, ph, &obstacles, false));
        if let Some((lx, ly)) = spot {
            obstacles.push(Rect {
                x1: lx - pw / 2 - 3,
                y1: ly - ph / 2 - 3,
                x2: lx + pw / 2 + 3,
                y2: ly + ph / 2 + 3,
            });
            chips.push(PlacedChip {
                x: lx,
                y: ly,
                w: pw,
                h: ph,
                text,
            });
        }
    }
    chips
}

fn find_chip_spot(
    edge_idx: usize,
    routed: &[RoutedFk],
    pw: i32,
    ph: i32,
    obstacles: &[Rect],
    avoid_other_lines: bool,
) -> Option<(i32, i32)> {
    const FRACS: [(i32, i32); 5] = [(3, 5), (1, 2), (3, 4), (1, 3), (1, 4)];
    let pts = &routed[edge_idx].points;
    for seg in pts.windows(2).rev() {
        let (a, b) = (seg[0], seg[1]);
        let seg_len = (b.0 - a.0).abs() + (b.1 - a.1).abs();
        if seg_len < 24 {
            continue;
        }
        for &(num, den) in &FRACS {
            let x = a.0 + (b.0 - a.0) * num / den;
            let y = a.1 + (b.1 - a.1) * num / den;
            let cand = Rect {
                x1: x - pw / 2,
                y1: y - ph / 2,
                x2: x + pw / 2,
                y2: y + ph / 2,
            };
            if obstacles.iter().any(|o| cand.intersects(*o)) {
                continue;
            }
            if avoid_other_lines && hits_other_edge(cand, edge_idx, routed) {
                continue;
            }
            return Some((x, y));
        }
    }
    None
}

fn hits_other_edge(cand: Rect, own_idx: usize, routed: &[RoutedFk]) -> bool {
    routed
        .iter()
        .enumerate()
        .filter(|&(i, _)| i != own_idx)
        .any(|(_, other)| {
            other
                .points
                .windows(2)
                .any(|w| cand.hits_ortho_seg(w[0], w[1]))
        })
}

pub(super) fn render_fk_labels(svg: &mut String, chips: &[PlacedChip]) {
    for chip in chips {
        let px = chip.x - chip.w / 2;
        let py = chip.y - chip.h / 2;
        let _ = writeln!(
            svg,
            "  <rect class=\"fk-pill\" x=\"{px}\" y=\"{py}\" width=\"{}\" height=\"{}\" rx=\"8\"/>",
            chip.w, chip.h
        );
        let _ = writeln!(
            svg,
            "  <text class=\"fk-label\" x=\"{}\" y=\"{}\" text-anchor=\"middle\" dominant-baseline=\"central\">{}</text>",
            chip.x,
            chip.y,
            xml_escape(chip.text)
        );
    }
}
