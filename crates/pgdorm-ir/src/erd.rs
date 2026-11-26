//! Pure-Rust SVG Entity-Relationship Diagram generator directly from `pgdorm-ir` `TableDef`s.
//!
//! Renders modern, crisp, GitLab/GitHub-native SVG cards with real PostgreSQL types
//! (`NUMERIC(12, 2)`, `TEXT[]`, `TIMESTAMPTZ`), `PK`/`FK`/`UK` badges, auto-index footers,
//! and smooth cubic Bézier foreign-key connectors — with zero external dependencies.

use std::collections::HashMap;
use std::fmt::Write;

use crate::schema::TableDef;

const CARD_W: i32 = 310;
const HEADER_H: i32 = 38;
const ROW_H: i32 = 28;
const FOOTER_LINE_H: i32 = 20;
const GAP_X: i32 = 96;
const GAP_Y: i32 = 52;
const PAD: i32 = 28;
const MAX_COLS_PER_ROW: usize = 3;

struct CardLayout<'a> {
    table: &'a TableDef,
    x: i32,
    y: i32,
    h: i32,
    col_y: HashMap<&'a str, i32>,
    indexes: Vec<String>,
}

/// Render a deterministic, visually crisp SVG ERD for `tables`.
pub fn to_svg_erd(tables: &[TableDef]) -> String {
    if tables.is_empty() {
        return String::from(
            "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"200\" height=\"40\"></svg>\n",
        );
    }

    let mut layouts: Vec<CardLayout<'_>> = Vec::with_capacity(tables.len());
    let mut row_heights: Vec<i32> = Vec::new();

    // First pass: measure each card height and group into grid rows
    let mut heights: Vec<i32> = Vec::with_capacity(tables.len());
    let mut resolved_idx_labels: Vec<Vec<String>> = Vec::with_capacity(tables.len());
    for t in tables {
        let idxs: Vec<String> = t
            .resolved_indexes()
            .into_iter()
            .map(|i| {
                let prefix = if i.unique { "UQ" } else { "IDX" };
                format!("{prefix} {} ({})", i.name, i.columns.join(", "))
            })
            .collect();
        let footer_h = if idxs.is_empty() {
            10
        } else {
            14 + (idxs.len() as i32) * FOOTER_LINE_H
        };
        let h = HEADER_H + (t.columns.len() as i32) * ROW_H + footer_h;
        heights.push(h);
        resolved_idx_labels.push(idxs);
    }

    for chunk in heights.chunks(MAX_COLS_PER_ROW) {
        row_heights.push(*chunk.iter().max().unwrap_or(&HEADER_H));
    }

    let grid_cols = tables.len().min(MAX_COLS_PER_ROW) as i32;
    let total_w = PAD * 2 + grid_cols * CARD_W + (grid_cols - 1).max(0) * GAP_X;
    let total_h =
        PAD * 2 + row_heights.iter().sum::<i32>() + ((row_heights.len() as i32) - 1).max(0) * GAP_Y;

    let mut cur_y = PAD;
    for (row_idx, row_h) in row_heights.iter().enumerate() {
        let start = row_idx * MAX_COLS_PER_ROW;
        let end = (start + MAX_COLS_PER_ROW).min(tables.len());
        for (col_idx, t_idx) in (start..end).enumerate() {
            let t = &tables[t_idx];
            let x = PAD + (col_idx as i32) * (CARD_W + GAP_X);
            let y = cur_y;
            let mut col_y = HashMap::new();
            for (ci, c) in t.columns.iter().enumerate() {
                col_y.insert(
                    c.name.as_str(),
                    y + HEADER_H + (ci as i32) * ROW_H + ROW_H / 2,
                );
            }
            layouts.push(CardLayout {
                table: t,
                x,
                y,
                h: heights[t_idx],
                col_y,
                indexes: std::mem::take(&mut resolved_idx_labels[t_idx]),
            });
        }
        cur_y += row_h + GAP_Y;
    }

    let by_name: HashMap<&str, usize> = layouts
        .iter()
        .enumerate()
        .map(|(i, l)| (l.table.name.as_str(), i))
        .collect();

    let mut svg = String::with_capacity(4096);
    let _ = writeln!(
        svg,
        "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 {total_w} {total_h}\" width=\"{total_w}\" height=\"{total_h}\" role=\"img\" aria-label=\"PostgreSQL Schema ERD\">"
    );
    svg.push_str(
        r##"  <defs>
    <filter id="card-shadow" x="-6%" y="-6%" width="112%" height="116%">
      <feDropShadow dx="0" dy="3" stdDeviation="4" flood-color="#0f172a" flood-opacity="0.10"/>
    </filter>
    <style>
      .bg { fill: #f8fafc; }
      .card { fill: #ffffff; stroke: #cbd5e1; stroke-width: 1.25; }
      .header { fill: #1e293b; }
      .title { font: 600 14px -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; fill: #f8fafc; }
      .schema-tag { font: 500 11px ui-monospace, SFMono-Regular, Menlo, monospace; fill: #94a3b8; }
      .row-alt { fill: #f8fafc; }
      .col-name { font: 500 12.5px ui-monospace, SFMono-Regular, Menlo, monospace; fill: #0f172a; }
      .col-type { font: 400 11.5px ui-monospace, SFMono-Regular, Menlo, monospace; fill: #475569; }
      .badge-text { font: 700 9.5px -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }
      .footer-bg { fill: #f1f5f9; }
      .footer-text { font: 400 10.5px ui-monospace, SFMono-Regular, Menlo, monospace; fill: #334155; }
      .fk-line { fill: none; stroke: #0284c7; stroke-width: 1.75; }
      .fk-dot { fill: #0284c7; }
      .fk-label { font: 500 10.5px ui-monospace, SFMono-Regular, Menlo, monospace; fill: #0369a1; }
    </style>
  </defs>
"##,
    );
    let _ = writeln!(
        svg,
        "  <rect class=\"bg\" x=\"0\" y=\"0\" width=\"{total_w}\" height=\"{total_h}\" rx=\"12\"/>"
    );

    // Draw FK connector curves underneath table cards
    for child in &layouts {
        for fk in &child.table.foreign_keys {
            let Some(&parent_idx) = by_name.get(fk.ref_table.as_str()) else {
                continue;
            };
            let parent = &layouts[parent_idx];
            let child_col = fk.columns.first().map(String::as_str).unwrap_or("");
            let parent_col = fk.ref_columns.first().map(String::as_str).unwrap_or("");
            let y1 = *child.col_y.get(child_col).unwrap_or(&(child.y + HEADER_H));
            let y2 = *parent
                .col_y
                .get(parent_col)
                .unwrap_or(&(parent.y + HEADER_H));

            let (x1, x2, c1x, c2x) = if parent.x < child.x {
                // Parent is to the left of child
                let sx = child.x;
                let tx = parent.x + CARD_W;
                let mid = (sx + tx) / 2;
                (sx, tx, mid, mid)
            } else if parent.x > child.x {
                // Parent is to the right of child
                let sx = child.x + CARD_W;
                let tx = parent.x;
                let mid = (sx + tx) / 2;
                (sx, tx, mid, mid)
            } else {
                // Same column (stacked vertically): route cleanly along the right edge
                let sx = child.x + CARD_W;
                let tx = parent.x + CARD_W;
                (sx, tx, sx + 44, tx + 44)
            };

            let _ = writeln!(
                svg,
                "  <path class=\"fk-line\" d=\"M {x1} {y1} C {c1x} {y1}, {c2x} {y2}, {x2} {y2}\"/>"
            );
            // Crow's foot on child (many) side, solid dot on parent (one) side
            let cf_dir = if c1x < x1 { -8 } else { 8 };
            let _ = writeln!(
                svg,
                "  <path class=\"fk-line\" d=\"M {} {} L {x1} {y1} L {} {}\"/>",
                x1 + cf_dir,
                y1 - 5,
                x1 + cf_dir,
                y1 + 5
            );
            let _ = writeln!(
                svg,
                "  <circle class=\"fk-dot\" cx=\"{x2}\" cy=\"{y2}\" r=\"3.5\"/>"
            );

            let lx = (c1x + c2x) / 2;
            let ly = (y1 + y2) / 2 - 6;
            let label = match fk.on_delete {
                Some(act) => format!(
                    "{} ({})",
                    fk.columns.join(", "),
                    act.as_sql().to_lowercase()
                ),
                None => fk.columns.join(", "),
            };
            let _ = writeln!(
                svg,
                "  <text class=\"fk-label\" x=\"{lx}\" y=\"{ly}\" text-anchor=\"middle\">{}</text>",
                xml_escape(&label)
            );
        }
    }

    // Draw table cards
    for card in &layouts {
        let x = card.x;
        let y = card.y;
        let h = card.h;
        let _ = writeln!(svg, "  <g filter=\"url(#card-shadow)\">");
        let _ = writeln!(
            svg,
            "    <rect class=\"card\" x=\"{x}\" y=\"{y}\" width=\"{CARD_W}\" height=\"{h}\" rx=\"10\"/>"
        );
        // Header rounded top
        let _ = writeln!(
            svg,
            "    <path class=\"header\" d=\"M {} {y} h {} a 10 10 0 0 1 10 10 v {} h -{CARD_W} v -{} a 10 10 0 0 1 10 -10 z\"/>",
            x + 10,
            CARD_W - 20,
            HEADER_H - 10,
            HEADER_H - 10
        );
        let _ = writeln!(
            svg,
            "    <text class=\"title\" x=\"{}\" y=\"{}\">{}</text>",
            x + 14,
            y + 24,
            xml_escape(&card.table.name)
        );
        if let Some(schema) = &card.table.schema {
            let _ = writeln!(
                svg,
                "    <text class=\"schema-tag\" x=\"{}\" y=\"{}\" text-anchor=\"end\">{}</text>",
                x + CARD_W - 14,
                y + 23,
                xml_escape(schema)
            );
        }

        // Column rows
        for (ci, col) in card.table.columns.iter().enumerate() {
            let ry = y + HEADER_H + (ci as i32) * ROW_H;
            if ci % 2 == 1 {
                let _ = writeln!(
                    svg,
                    "    <rect class=\"row-alt\" x=\"{}\" y=\"{ry}\" width=\"{}\" height=\"{ROW_H}\"/>",
                    x + 1,
                    CARD_W - 2
                );
            }

            let is_fk = card
                .table
                .foreign_keys
                .iter()
                .any(|fk| fk.columns.iter().any(|c| c == &col.name));
            let is_temporal_range = card
                .table
                .temporal_constraints
                .iter()
                .any(|tc| tc.range_column == col.name);
            let badge: Option<(&str, &str, &str)> = if col.primary_key {
                Some(("PK", "#fef3c7", "#b45309"))
            } else if is_fk {
                Some(("FK", "#e0f2fe", "#0369a1"))
            } else if col.generated.is_some() {
                Some(("GEN", "#dcfce7", "#15803d"))
            } else if is_temporal_range {
                Some(("TMP", "#fce7f3", "#be185d"))
            } else if col.unique {
                Some(("UK", "#ede9fe", "#6d28d9"))
            } else {
                None
            };

            if let Some((tag, bg, fg)) = badge {
                let bx = x + 10;
                let by = ry + 6;
                let _ = writeln!(
                    svg,
                    "    <rect x=\"{bx}\" y=\"{by}\" width=\"26\" height=\"16\" rx=\"4\" fill=\"{bg}\"/>"
                );
                let _ = writeln!(
                    svg,
                    "    <text class=\"badge-text\" x=\"{}\" y=\"{}\" text-anchor=\"middle\" fill=\"{fg}\">{tag}</text>",
                    bx + 13,
                    ry + 18
                );
            }

            let _ = writeln!(
                svg,
                "    <text class=\"col-name\" x=\"{}\" y=\"{}\">{}</text>",
                x + 44,
                ry + 18,
                xml_escape(&col.name)
            );

            let mut ty_str = col.pg_type.sql_name();
            if col.nullable {
                ty_str.push('?');
            }
            let _ = writeln!(
                svg,
                "    <text class=\"col-type\" x=\"{}\" y=\"{}\" text-anchor=\"end\">{}</text>",
                x + CARD_W - 12,
                ry + 18,
                xml_escape(&ty_str)
            );
        }

        // Optional index footer
        if !card.indexes.is_empty() {
            let fy = y + HEADER_H + (card.table.columns.len() as i32) * ROW_H;
            let fh = h - (fy - y);
            let _ = writeln!(
                svg,
                "    <path class=\"footer-bg\" d=\"M {} {fy} h {} v {} a 9 9 0 0 1 -9 9 h -{} a 9 9 0 0 1 -9 -9 z\"/>",
                x + 1,
                CARD_W - 2,
                (fh - 10).max(0),
                CARD_W - 20
            );
            let _ = writeln!(
                svg,
                "    <line x1=\"{}\" y1=\"{fy}\" x2=\"{}\" y2=\"{fy}\" stroke=\"#e2e8f0\" stroke-width=\"1\"/>",
                x + 1,
                x + CARD_W - 1
            );
            for (ii, label) in card.indexes.iter().enumerate() {
                let ty = fy + 16 + (ii as i32) * FOOTER_LINE_H;
                let _ = writeln!(
                    svg,
                    "    <text class=\"footer-text\" x=\"{}\" y=\"{ty}\">{}</text>",
                    x + 12,
                    xml_escape(label)
                );
            }
        }

        svg.push_str("  </g>\n");
    }

    svg.push_str("</svg>\n");
    svg
}

fn xml_escape(s: &str) -> String {
    s.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{ColumnDef, ForeignKeyDef, PgType, ReferentialAction};

    #[test]
    fn generates_valid_svg_erd_with_real_pg_types_and_fk_connector() {
        let users = TableDef {
            schema: None,
            name: "users".into(),
            columns: vec![
                ColumnDef {
                    name: "id".into(),
                    pg_type: PgType::Int8,
                    nullable: false,
                    primary_key: true,
                    unique: false,
                    identity: true,
                    default_sql: None,
                    generated: None,
                },
                ColumnDef {
                    name: "balance".into(),
                    pg_type: PgType::Numeric {
                        precision: Some(12),
                        scale: Some(2),
                    },
                    nullable: false,
                    primary_key: false,
                    unique: false,
                    identity: false,
                    default_sql: None,
                    generated: None,
                },
            ],
            foreign_keys: vec![],
            indexes: vec![],
            temporal_constraints: vec![],
        };
        let posts = TableDef {
            schema: None,
            name: "posts".into(),
            columns: vec![
                ColumnDef {
                    name: "id".into(),
                    pg_type: PgType::Int8,
                    nullable: false,
                    primary_key: true,
                    unique: false,
                    identity: true,
                    default_sql: None,
                    generated: None,
                },
                ColumnDef {
                    name: "author_id".into(),
                    pg_type: PgType::Int8,
                    nullable: false,
                    primary_key: false,
                    unique: false,
                    identity: false,
                    default_sql: None,
                    generated: None,
                },
            ],
            foreign_keys: vec![ForeignKeyDef {
                name: None,
                columns: vec!["author_id".into()],
                ref_schema: None,
                ref_table: "users".into(),
                ref_columns: vec!["id".into()],
                on_delete: Some(ReferentialAction::Cascade),
                auto_index: true,
            }],
            indexes: vec![],
            temporal_constraints: vec![],
        };

        let svg = to_svg_erd(&[users, posts]);
        assert!(svg.starts_with("<svg "));
        assert!(svg.ends_with("</svg>\n"));
        assert!(svg.contains("NUMERIC(12, 2)"));
        assert!(svg.contains("idx_posts_author_id"));
        assert!(svg.contains("author_id (cascade)"));
    }
}
