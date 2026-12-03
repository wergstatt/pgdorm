use std::collections::HashMap;
use std::fmt::Write;

use crate::schema::{ForeignKeyDef, TableDef};

use super::layout::{CardLayout, ErdLayout, GutterSpan};
use super::style::{xml_escape, HEADER_H};

pub(super) struct FkLabel {
    x: i32,
    y: i32,
    text: String,
}

fn gutter_mid(gutters: &[GutterSpan], g: usize, fallback: i32) -> i32 {
    gutters
        .get(g)
        .map_or(fallback, |span| (span.left + span.right) / 2)
}

fn route_fk_edge(
    layout: &ErdLayout<'_>,
    fk_idx: usize,
    child: &CardLayout<'_>,
    parent: &CardLayout<'_>,
    y1: i32,
    y2: i32,
    channel_slot: &mut HashMap<(i32, i32), i32>,
) -> (i32, i32, i32, i32, i32, i32, i32) {
    let mid_corridor = layout
        .fk_edge_ids
        .get(&(child.idx, fk_idx))
        .and_then(|&eid| layout.dummy_y.get(&(eid, parent.rank + 1)))
        .copied()
        .unwrap_or_else(|| {
            ((y1 + y2) / 2).clamp(
                layout.top_corridor_y,
                layout.bottom_corridor_y.max(y1.max(y2)),
            )
        });
    if parent.x + parent.w < child.x {
        let (sx, tx) = (child.x, parent.x + parent.w);
        let slot = channel_slot.entry((tx, sx)).or_insert(0);
        let offset = ((*slot % 5) - 2) * 14;
        *slot += 1;
        let mx = gutter_mid(&layout.gutters, child.rank, (sx + tx) / 2) + offset;
        (sx, tx, -1, 1, mx, mx, mid_corridor)
    } else if child.x + child.w < parent.x {
        let (sx, tx) = (child.x + child.w, parent.x);
        let slot = channel_slot.entry((sx, tx)).or_insert(0);
        let offset = ((*slot % 5) - 2) * 14;
        *slot += 1;
        let mx = gutter_mid(&layout.gutters, parent.rank, (sx + tx) / 2) + offset;
        (sx, tx, 1, -1, mx, mx, mid_corridor)
    } else {
        let (sx, tx) = (child.x + child.w, parent.x + parent.w);
        let slot = channel_slot.entry((sx, sx)).or_insert(0);
        let base = gutter_mid(&layout.gutters, child.rank + 1, sx.max(tx) + 46);
        let mx = base + (*slot * 14);
        *slot += 1;
        (sx, tx, 1, 1, mx, mx, mid_corridor)
    }
}

pub(super) fn render_fk_connectors(svg: &mut String, layout: &ErdLayout<'_>) -> Vec<FkLabel> {
    let mut fk_labels = Vec::new();
    let mut channel_slot: HashMap<(i32, i32), i32> = HashMap::new();

    for child in &layout.layouts {
        for (fk_idx, fk) in child.table.foreign_keys.iter().enumerate() {
            let Some(parent_glob) = layout.index.resolve_fk_target(child.table, fk) else {
                continue;
            };
            if layout.lookup_set.contains(&parent_glob) {
                continue;
            }
            let Some(&parent_layout_idx) = layout.glob_to_layout.get(&parent_glob) else {
                continue;
            };
            let parent = &layout.layouts[parent_layout_idx];
            let child_col = fk.columns.first().map(String::as_str).unwrap_or("");
            let parent_col = fk.ref_columns.first().map(String::as_str).unwrap_or("");
            let y1 = *child.col_y.get(child_col).unwrap_or(&(child.y + HEADER_H));
            let y2 = *parent
                .col_y
                .get(parent_col)
                .unwrap_or(&(parent.y + HEADER_H));

            let is_nullable = fk.columns.iter().any(|cn| {
                child
                    .table
                    .columns
                    .iter()
                    .any(|c| &c.name == cn && c.nullable)
            });
            let is_one_to_one = is_one_to_one_fk(child.table, fk);
            let (x1, x2, dir1, dir2, mid_x, lx, ly) =
                route_fk_edge(layout, fk_idx, child, parent, y1, y2, &mut channel_slot);

            if fk.columns.len() > 1 {
                let stub_x = x1 + dir1 * 18;
                for extra_col in fk.columns.iter().skip(1) {
                    if let Some(&ey) = child.col_y.get(extra_col.as_str()) {
                        let _ = writeln!(
                            svg,
                            "  <path class=\"fk-line\" d=\"M {x1} {ey} L {stub_x} {ey} L {stub_x} {y1}\"/>"
                        );
                    }
                }
            }

            let _ = writeln!(
                svg,
                "  <path class=\"fk-line\" d=\"M {x1} {y1} C {mid_x} {y1}, {mid_x} {y2}, {x2} {y2}\"/>"
            );

            let fork_base = x1 + dir1 * 11;
            if is_one_to_one {
                let bar_x = x1 + dir1 * 7;
                let _ = writeln!(
                    svg,
                    "  <path class=\"fk-line\" d=\"M {bar_x} {} L {bar_x} {}\"/>",
                    y1 - 6,
                    y1 + 6
                );
            } else {
                let _ = writeln!(
                    svg,
                    "  <path class=\"fk-line\" d=\"M {x1} {} L {fork_base} {y1} L {x1} {}\"/>",
                    y1 - 6,
                    y1 + 6
                );
            }
            if is_nullable {
                let opt_x = x1 + dir1 * 17;
                let _ = writeln!(
                    svg,
                    "  <circle class=\"fk-opt\" cx=\"{opt_x}\" cy=\"{y1}\" r=\"3.5\"/>"
                );
            }

            let p_bar = x2 + dir2 * 8;
            let _ = writeln!(
                svg,
                "  <path class=\"fk-line\" d=\"M {p_bar} {} L {p_bar} {}\"/>",
                y2 - 6,
                y2 + 6
            );

            let card_lbl = if is_one_to_one { "1:1" } else { "1:N" };
            let label = match &fk.on_delete {
                Some(act) => format!("{card_lbl} · {}", act.short_label()),
                None => card_lbl.to_string(),
            };
            fk_labels.push(FkLabel {
                x: lx,
                y: ly,
                text: label,
            });
        }
    }
    fk_labels
}

pub(super) fn render_fk_labels(svg: &mut String, fk_labels: &[FkLabel]) {
    for lbl in fk_labels {
        let pw = (lbl.text.chars().count() as i32) * 6 + 16;
        let ph = 18;
        let px = lbl.x - pw / 2;
        let py = lbl.y - ph / 2;
        let _ = writeln!(
            svg,
            "  <rect class=\"fk-pill\" x=\"{px}\" y=\"{py}\" width=\"{pw}\" height=\"{ph}\" rx=\"9\"/>"
        );
        let _ = writeln!(
            svg,
            "  <text class=\"fk-label\" x=\"{}\" y=\"{}\" text-anchor=\"middle\" dominant-baseline=\"central\">{}</text>",
            lbl.x,
            lbl.y,
            xml_escape(&lbl.text)
        );
    }
}

fn is_one_to_one_fk(table: &TableDef, fk: &ForeignKeyDef) -> bool {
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
