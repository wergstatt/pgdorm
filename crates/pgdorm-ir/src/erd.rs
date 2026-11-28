//! Pure-Rust SVG Entity-Relationship Diagram generator directly from `pgdorm-ir` `TableDef`s.
//!
//! Computes dynamic per-card widths, clips every card to its exact rounded rectangle via
//! `<clipPath>`, renders PostgreSQL types, `PK`/`FK`/`UK`/`GEN`/`TMP` badges, constraint &
//! index footers, and pill-labeled cubic Bézier FK connectors that never collide with cards.

use std::collections::HashMap;
use std::fmt::Write;

use crate::schema::TableDef;

const MIN_CARD_W: i32 = 290;
const HEADER_H: i32 = 40;
const ROW_H: i32 = 28;
const FOOTER_LINE_H: i32 = 20;
const GAP_X: i32 = 152;
const GAP_Y: i32 = 56;
const PAD: i32 = 28;
const MAX_COLS_PER_ROW: usize = 3;

struct CardLayout<'a> {
    idx: usize,
    table: &'a TableDef,
    x: i32,
    y: i32,
    w: i32,
    h: i32,
    col_y: HashMap<&'a str, i32>,
    footers: Vec<String>,
}

struct FkLabel {
    x: i32,
    y: i32,
    text: String,
}

fn estimate_card_width(t: &TableDef, footers: &[String]) -> i32 {
    // Monospace 12.5px ≈ 7.6px/char, 11.5px ≈ 7.0px/char, 10.5px ≈ 6.4px/char.
    let mut w = MIN_CARD_W;
    let title_w = (t.name.len() as i32) * 9 + 40;
    w = w.max(title_w);

    for c in &t.columns {
        let mut ty_len = c.pg_type.sql_name().len();
        if c.nullable {
            ty_len += 1;
        }
        // left pad + badge(28) + gap(12) + name + min gap(24) + type + right pad(14)
        let row_w = 54 + (c.name.len() as i32) * 8 + 24 + (ty_len as i32) * 7 + 16;
        w = w.max(row_w);
    }

    for f in footers {
        let fw = 28 + (f.len() as i32) * 7;
        w = w.max(fw);
    }
    w
}

/// Render a deterministic, visually crisp SVG ERD for `tables`.
pub fn to_svg_erd(tables: &[TableDef]) -> String {
    if tables.is_empty() {
        return String::from(
            "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"200\" height=\"40\"></svg>\n",
        );
    }

    let mut widths: Vec<i32> = Vec::with_capacity(tables.len());
    let mut heights: Vec<i32> = Vec::with_capacity(tables.len());
    let mut footer_lists: Vec<Vec<String>> = Vec::with_capacity(tables.len());

    for t in tables {
        let mut footers: Vec<String> = Vec::new();
        for tc in &t.temporal_constraints {
            let kind = if tc.is_primary_key { "PK" } else { "UQ" };
            let mut cols = tc.columns.clone();
            cols.push(format!("{} WITHOUT OVERLAPS", tc.range_column));
            footers.push(format!("{kind} ({})", cols.join(", ")));
        }
        if let Some(p) = &t.partition_by {
            footers.push(format!(
                "PARTITION BY {} ({})",
                p.strategy.as_sql(),
                p.columns.join(", ")
            ));
        }
        for uq in &t.unique_constraints {
            match &uq.name {
                Some(name) => footers.push(format!("UQ {name} ({})", uq.columns.join(", "))),
                None => footers.push(format!("UQ ({})", uq.columns.join(", "))),
            }
        }
        for chk in &t.checks {
            let expr = format_check_expr(&chk.expr_sql);
            match &chk.name {
                Some(name) => footers.push(format!("CHECK {name}: {expr}")),
                None => footers.push(format!("CHECK ({expr})")),
            }
        }
        for idx in t.resolved_indexes() {
            let prefix = if idx.unique { "UQ" } else { "IDX" };
            footers.push(format!(
                "{prefix} {} ({})",
                idx.name,
                idx.columns.join(", ")
            ));
        }
        let footer_h = if footers.is_empty() {
            0
        } else {
            14 + (footers.len() as i32) * FOOTER_LINE_H
        };
        widths.push(estimate_card_width(t, &footers));
        heights.push(HEADER_H + (t.columns.len() as i32) * ROW_H + footer_h);
        footer_lists.push(footers);
    }

    let num_cols = tables.len().min(MAX_COLS_PER_ROW);
    let mut col_widths = vec![0i32; num_cols];
    for (i, &w) in widths.iter().enumerate() {
        let c = i % MAX_COLS_PER_ROW;
        col_widths[c] = col_widths[c].max(w);
    }

    let mut row_heights: Vec<i32> = Vec::new();
    for chunk in heights.chunks(MAX_COLS_PER_ROW) {
        row_heights.push(*chunk.iter().max().unwrap_or(&HEADER_H));
    }

    let mut col_x = Vec::with_capacity(num_cols);
    let mut cx = PAD;
    for &cw in &col_widths {
        col_x.push(cx);
        cx += cw + GAP_X;
    }

    let total_w = PAD * 2 + col_widths.iter().sum::<i32>() + ((num_cols as i32) - 1).max(0) * GAP_X;
    let total_h =
        PAD * 2 + row_heights.iter().sum::<i32>() + ((row_heights.len() as i32) - 1).max(0) * GAP_Y;

    let mut layouts: Vec<CardLayout<'_>> = Vec::with_capacity(tables.len());
    let mut cur_y = PAD;
    for (row_idx, &row_h) in row_heights.iter().enumerate() {
        let start = row_idx * MAX_COLS_PER_ROW;
        let end = (start + MAX_COLS_PER_ROW).min(tables.len());
        for (col_idx, t_idx) in (start..end).enumerate() {
            let t = &tables[t_idx];
            let x = col_x[col_idx];
            let y = cur_y;
            let mut col_y = HashMap::new();
            for (ci, c) in t.columns.iter().enumerate() {
                col_y.insert(
                    c.name.as_str(),
                    y + HEADER_H + (ci as i32) * ROW_H + ROW_H / 2,
                );
            }
            layouts.push(CardLayout {
                idx: t_idx,
                table: t,
                x,
                y,
                w: widths[t_idx],
                h: heights[t_idx],
                col_y,
                footers: std::mem::take(&mut footer_lists[t_idx]),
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
      <feDropShadow dx="0" dy="2" stdDeviation="3.5" flood-color="#0f172a" flood-opacity="0.09"/>
    </filter>
    <style>
      .bg { fill: #f8fafc; }
      .card-fill { fill: #ffffff; }
      .card-stroke { fill: none; stroke: #cbd5e1; stroke-width: 1.25; }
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
      .fk-pill { fill: #f0f9ff; stroke: #bae6fd; stroke-width: 1; }
      .fk-label { font: 600 10px ui-monospace, SFMono-Regular, Menlo, monospace; fill: #0369a1; }
    </style>
"##,
    );

    for card in &layouts {
        let _ = writeln!(
            svg,
            "    <clipPath id=\"clip-card-{}\"><rect x=\"{}\" y=\"{}\" width=\"{}\" height=\"{}\" rx=\"10\"/></clipPath>",
            card.idx, card.x, card.y, card.w, card.h
        );
    }
    svg.push_str("  </defs>\n");
    let _ = writeln!(
        svg,
        "  <rect class=\"bg\" x=\"0\" y=\"0\" width=\"{total_w}\" height=\"{total_h}\" rx=\"12\"/>"
    );

    // Draw FK connector curves underneath table cards; defer pill labels to render on top
    let mut fk_labels: Vec<FkLabel> = Vec::new();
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

            let (x1, x2, c1x, c2x, lx, ly) = if parent.x < child.x {
                let sx = child.x;
                let tx = parent.x + parent.w;
                let mid = (sx + tx) / 2;
                (sx, tx, mid, mid, mid, (y1 + y2) / 2)
            } else if parent.x > child.x {
                let sx = child.x + child.w;
                let tx = parent.x;
                let mid = (sx + tx) / 2;
                (sx, tx, mid, mid, mid, (y1 + y2) / 2)
            } else {
                let sx = child.x + child.w;
                let tx = parent.x + parent.w;
                (sx, tx, sx + 56, tx + 56, sx + 56, (y1 + y2) / 2)
            };

            let is_one_to_one = is_one_to_one_fk(child.table, fk);
            let _ = writeln!(
                svg,
                "  <path class=\"fk-line\" d=\"M {x1} {y1} C {c1x} {y1}, {c2x} {y2}, {x2} {y2}\"/>"
            );
            let cf_dir = if c1x < x1 { -9 } else { 9 };
            if is_one_to_one {
                let bar_x = x1 + (cf_dir / 2);
                let _ = writeln!(
                    svg,
                    "  <path class=\"fk-line\" d=\"M {bar_x} {} L {bar_x} {}\"/>",
                    y1 - 6,
                    y1 + 6
                );
            } else {
                let _ = writeln!(
                    svg,
                    "  <path class=\"fk-line\" d=\"M {} {} L {x1} {y1} L {} {}\"/>",
                    x1 + cf_dir,
                    y1 - 5,
                    x1 + cf_dir,
                    y1 + 5
                );
            }
            let _ = writeln!(
                svg,
                "  <circle class=\"fk-dot\" cx=\"{x2}\" cy=\"{y2}\" r=\"3.5\"/>"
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

    // Draw table cards with pixel-perfect rounded clipping
    for card in &layouts {
        let x = card.x;
        let y = card.y;
        let w = card.w;
        let h = card.h;

        let _ = writeln!(svg, "  <g filter=\"url(#card-shadow)\">");
        let _ = writeln!(
            svg,
            "    <rect class=\"card-fill\" x=\"{x}\" y=\"{y}\" width=\"{w}\" height=\"{h}\" rx=\"10\"/>"
        );
        let _ = writeln!(svg, "    <g clip-path=\"url(#clip-card-{})\">", card.idx);
        let _ = writeln!(
            svg,
            "      <rect class=\"header\" x=\"{x}\" y=\"{y}\" width=\"{w}\" height=\"{HEADER_H}\"/>"
        );
        let _ = writeln!(
            svg,
            "      <text class=\"title\" x=\"{}\" y=\"{}\" dominant-baseline=\"central\">{}</text>",
            x + 14,
            y + HEADER_H / 2,
            xml_escape(&card.table.name)
        );
        let header_tag: Option<&str> = if card.table.temp_mode.is_some() {
            Some("pg_temp")
        } else {
            card.table.schema.as_deref()
        };
        if let Some(tag) = header_tag {
            let _ = writeln!(
                svg,
                "      <text class=\"schema-tag\" x=\"{}\" y=\"{}\" text-anchor=\"end\" dominant-baseline=\"central\">{}</text>",
                x + w - 14,
                y + HEADER_H / 2,
                xml_escape(tag)
            );
        }

        for (ci, col) in card.table.columns.iter().enumerate() {
            let ry = y + HEADER_H + (ci as i32) * ROW_H;
            let cy = ry + ROW_H / 2;
            if ci % 2 == 1 {
                let _ = writeln!(
                    svg,
                    "      <rect class=\"row-alt\" x=\"{x}\" y=\"{ry}\" width=\"{w}\" height=\"{ROW_H}\"/>"
                );
            }

            let is_fk = card
                .table
                .foreign_keys
                .iter()
                .any(|fk| fk.columns.iter().any(|c| c == &col.name));
            let is_temporal_pk_col = card
                .table
                .temporal_constraints
                .iter()
                .any(|tc| tc.is_primary_key && tc.columns.iter().any(|c| c == &col.name));
            let is_temporal_range = card
                .table
                .temporal_constraints
                .iter()
                .any(|tc| tc.range_column == col.name);

            let badge: Option<(&str, &str, &str)> = if col.primary_key || is_temporal_pk_col {
                Some(("PK", "#fef3c7", "#b45309"))
            } else if col.is_discriminator {
                Some(("DSC", "#e0e7ff", "#4338ca"))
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
                let bx = x + 12;
                let by = ry + 6;
                let _ = writeln!(
                    svg,
                    "      <rect x=\"{bx}\" y=\"{by}\" width=\"28\" height=\"16\" rx=\"4\" fill=\"{bg}\"/>"
                );
                let _ = writeln!(
                    svg,
                    "      <text class=\"badge-text\" x=\"{}\" y=\"{cy}\" text-anchor=\"middle\" dominant-baseline=\"central\" fill=\"{fg}\">{tag}</text>",
                    bx + 14
                );
            }

            let _ = writeln!(
                svg,
                "      <text class=\"col-name\" x=\"{}\" y=\"{cy}\" dominant-baseline=\"central\">{}</text>",
                x + 48,
                xml_escape(&col.name)
            );

            let mut ty_str = col.pg_type.sql_name();
            if col.nullable {
                ty_str.push('?');
            }
            let _ = writeln!(
                svg,
                "      <text class=\"col-type\" x=\"{}\" y=\"{cy}\" text-anchor=\"end\" dominant-baseline=\"central\">{}</text>",
                x + w - 14,
                xml_escape(&ty_str)
            );
        }

        if !card.footers.is_empty() {
            let fy = y + HEADER_H + (card.table.columns.len() as i32) * ROW_H;
            let fh = h - (fy - y);
            let _ = writeln!(
                svg,
                "      <rect class=\"footer-bg\" x=\"{x}\" y=\"{fy}\" width=\"{w}\" height=\"{fh}\"/>"
            );
            let _ = writeln!(
                svg,
                "      <line x1=\"{x}\" y1=\"{fy}\" x2=\"{}\" y2=\"{fy}\" stroke=\"#e2e8f0\" stroke-width=\"1\"/>",
                x + w
            );
            for (ii, label) in card.footers.iter().enumerate() {
                let ty = fy + 7 + (ii as i32) * FOOTER_LINE_H + FOOTER_LINE_H / 2;
                let _ = writeln!(
                    svg,
                    "      <text class=\"footer-text\" x=\"{}\" y=\"{ty}\" dominant-baseline=\"central\">{}</text>",
                    x + 12,
                    xml_escape(label)
                );
            }
        }

        svg.push_str("    </g>\n");
        let _ = writeln!(
            svg,
            "    <rect class=\"card-stroke\" x=\"{x}\" y=\"{y}\" width=\"{w}\" height=\"{h}\" rx=\"10\"/>"
        );
        svg.push_str("  </g>\n");
    }

    // Draw crisp FK pill labels on top so they are never clipped by cards
    for lbl in &fk_labels {
        let pw = (lbl.text.len() as i32) * 6 + 18;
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

    svg.push_str("</svg>\n");
    svg
}

fn is_one_to_one_fk(table: &TableDef, fk: &crate::schema::ForeignKeyDef) -> bool {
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

fn format_check_expr(expr: &str) -> String {
    let clean = expr.replace('"', "");
    if clean.chars().count() > 74 {
        let truncated: String = clean.chars().take(73).collect();
        format!("{truncated}…")
    } else {
        clean
    }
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
                    is_discriminator: false,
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
                    is_discriminator: false,
                    default_sql: None,
                    generated: None,
                },
            ],
            pk_order: vec![],
            foreign_keys: vec![],
            unique_constraints: vec![],
            indexes: vec![],
            temporal_constraints: vec![],
            checks: vec![],
            partition_by: None,
            temp_mode: None,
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
                    is_discriminator: false,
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
                    is_discriminator: false,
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
            pk_order: vec![],
            unique_constraints: vec![],
            indexes: vec![],
            temporal_constraints: vec![],
            checks: vec![],
            partition_by: None,
            temp_mode: None,
        };

        let svg = to_svg_erd(&[users, posts]);
        assert!(svg.starts_with("<svg "));
        assert!(svg.ends_with("</svg>\n"));
        assert!(svg.contains("NUMERIC(12, 2)"));
        assert!(svg.contains("idx_posts_author_id"));
        assert!(svg.contains("1:N · cascade"));
        assert!(svg.contains("clip-card-0"));
    }
}
