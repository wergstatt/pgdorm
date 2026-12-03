use std::fmt::Write;

use crate::schema::{ColumnDef, TableDef};

use super::focus::CardRole;
use super::layout::{CardLayout, ErdLayout};
use super::style::{xml_escape, FOOTER_LINE_H, HEADER_H, LEGEND_H, PAD, ROW_H, SVG_STYLE};

pub(super) fn render_defs(svg: &mut String, layout: &ErdLayout<'_>, id_prefix: &str) {
    svg.push_str("  <defs>\n");
    let _ = writeln!(
        svg,
        "    <filter id=\"{id_prefix}-shadow\" x=\"-6%\" y=\"-6%\" width=\"112%\" height=\"116%\">\n      \
<feDropShadow dx=\"0\" dy=\"2\" stdDeviation=\"3.5\" flood-color=\"#0f172a\" flood-opacity=\"0.10\"/>\n    </filter>"
    );
    svg.push_str(SVG_STYLE);
    for card in &layout.layouts {
        let _ = writeln!(
            svg,
            "    <clipPath id=\"{id_prefix}-clip-{}\"><rect x=\"{}\" y=\"{}\" width=\"{}\" height=\"{}\" rx=\"10\"/></clipPath>",
            card.idx, card.x, card.y, card.w, card.h
        );
    }
    svg.push_str("  </defs>\n");
}

pub(super) fn render_card(
    svg: &mut String,
    card: &CardLayout<'_>,
    id_prefix: &str,
    role: CardRole,
) {
    let (x, y, w, h) = (card.x, card.y, card.w, card.h);

    let class = if role == CardRole::Ghost {
        " class=\"ghost\""
    } else {
        ""
    };
    let _ = writeln!(svg, "  <g filter=\"url(#{id_prefix}-shadow)\"{class}>");
    let _ = writeln!(svg, "    <title>{}</title>", xml_escape(&card.table.name));
    let _ = writeln!(
        svg,
        "    <rect class=\"card-fill\" x=\"{x}\" y=\"{y}\" width=\"{w}\" height=\"{h}\" rx=\"10\"/>"
    );
    let _ = writeln!(
        svg,
        "    <g clip-path=\"url(#{id_prefix}-clip-{})\">",
        card.idx
    );
    let hdr_cls = if card.is_lookup {
        "header-lookup"
    } else {
        "header"
    };
    let _ = writeln!(
        svg,
        "      <rect class=\"{hdr_cls}\" x=\"{x}\" y=\"{y}\" width=\"{w}\" height=\"{HEADER_H}\"/>"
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
    } else if card.is_lookup {
        Some("type")
    } else {
        card.table.schema.as_deref()
    };
    let header_tag = if role == CardRole::Focus {
        Some("NEW")
    } else {
        header_tag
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
        render_column_row(svg, card, ci, col);
    }
    if let Some(dy) = card.pk_divider_y {
        let _ = writeln!(
            svg,
            "      <line class=\"footer-line\" x1=\"{x}\" y1=\"{dy}\" x2=\"{}\" y2=\"{dy}\"/>",
            x + w
        );
    }
    render_card_footers(svg, card);

    svg.push_str("    </g>\n");
    let stroke = if role == CardRole::Focus {
        "card-focus"
    } else {
        "card-stroke"
    };
    let _ = writeln!(
        svg,
        "    <rect class=\"{stroke}\" x=\"{x}\" y=\"{y}\" width=\"{w}\" height=\"{h}\" rx=\"10\"/>"
    );
    svg.push_str("  </g>\n");
}

fn column_badge(
    table: &TableDef,
    col: &ColumnDef,
) -> Option<(&'static str, &'static str, &'static str)> {
    let is_fk = table
        .foreign_keys
        .iter()
        .any(|fk| fk.columns.iter().any(|c| c == &col.name));
    let is_temporal_pk_col = table
        .temporal_constraints
        .iter()
        .any(|tc| tc.is_primary_key && tc.columns.iter().any(|c| c == &col.name));
    let is_temporal_range = table
        .temporal_constraints
        .iter()
        .any(|tc| tc.range_column == col.name);

    if col.primary_key || is_temporal_pk_col {
        Some(("PK", "#fef3c7", "#92400e"))
    } else if col.is_discriminator {
        Some(("DSC", "#e0e7ff", "#3730a3"))
    } else if is_fk {
        Some(("FK", "#e0f2fe", "#075985"))
    } else if col.generated.is_some() {
        Some(("GEN", "#dcfce7", "#166534"))
    } else if is_temporal_range {
        Some(("TMP", "#fce7f3", "#9d174d"))
    } else if col.unique {
        Some(("UK", "#ede9fe", "#5b21b6"))
    } else {
        None
    }
}

fn render_column_row(svg: &mut String, card: &CardLayout<'_>, ci: usize, col: &ColumnDef) {
    let (x, w) = (card.x, card.w);
    let cy = *card
        .col_y
        .get(col.name.as_str())
        .unwrap_or(&(card.y + HEADER_H + (ci as i32) * ROW_H + ROW_H / 2));
    let ry = cy - ROW_H / 2;
    if ci % 2 == 1 {
        let _ = writeln!(
            svg,
            "      <rect class=\"row-alt\" x=\"{x}\" y=\"{ry}\" width=\"{w}\" height=\"{ROW_H}\"/>"
        );
    }

    if let Some((tag, bg, fg)) = column_badge(card.table, col) {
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

    let mut right_cursor = x + w - 14;
    if let Some(&target_type) = card.lookup_badges.get(col.name.as_str()) {
        let ref_lbl = format!("→ {target_type}");
        let rw = (ref_lbl.chars().count() as i32) * 6 + 14;
        let rx = right_cursor - rw;
        let _ = writeln!(
            svg,
            "      <rect class=\"ref-pill\" x=\"{rx}\" y=\"{}\" width=\"{rw}\" height=\"17\" rx=\"8\"/>",
            ry + 5
        );
        let _ = writeln!(
            svg,
            "      <text class=\"ref-text\" x=\"{}\" y=\"{cy}\" text-anchor=\"middle\" dominant-baseline=\"central\">{}</text>",
            rx + rw / 2,
            xml_escape(&ref_lbl)
        );
        right_cursor = rx - 8;
    }

    let mut ty_str = col.pg_type.sql_name();
    if col.nullable {
        ty_str.push('?');
    }
    let _ = writeln!(
        svg,
        "      <text class=\"col-type\" x=\"{right_cursor}\" y=\"{cy}\" text-anchor=\"end\" dominant-baseline=\"central\">{}</text>",
        xml_escape(&ty_str)
    );
}

fn render_card_footers(svg: &mut String, card: &CardLayout<'_>) {
    if card.footers.is_empty() {
        return;
    }
    let (x, y, w, h) = (card.x, card.y, card.w, card.h);
    let fh = 12 + (card.footers.len() as i32) * FOOTER_LINE_H;
    let fy = y + h - fh;
    let _ = writeln!(
        svg,
        "      <rect class=\"footer-bg\" x=\"{x}\" y=\"{fy}\" width=\"{w}\" height=\"{fh}\"/>"
    );
    let _ = writeln!(
        svg,
        "      <line class=\"footer-line\" x1=\"{x}\" y1=\"{fy}\" x2=\"{}\" y2=\"{fy}\"/>",
        x + w
    );
    for (ii, entry) in card.footers.iter().enumerate() {
        let ty = fy + 6 + (ii as i32) * FOOTER_LINE_H + FOOTER_LINE_H / 2;
        let _ = writeln!(
            svg,
            "      <text class=\"footer-text\" x=\"{}\" y=\"{ty}\" dominant-baseline=\"central\"><title>{}</title>{}</text>",
            x + 12,
            xml_escape(&entry.full),
            xml_escape(&entry.display)
        );
    }
}

pub(super) fn render_legend(svg: &mut String, content_w: i32, legend_y: i32) {
    let _ = writeln!(
        svg,
        "  <rect class=\"legend-bg\" x=\"{PAD}\" y=\"{legend_y}\" width=\"{content_w}\" height=\"{LEGEND_H}\" rx=\"8\"/>"
    );
    let ly = legend_y + LEGEND_H / 2;
    let _ = writeln!(
        svg,
        "  <text class=\"legend-text\" x=\"{}\" y=\"{ly}\" dominant-baseline=\"central\">\
Legend: PK primary key · FK foreign key · DSC discriminator · GEN generated · TMP temporal · \
→ *_type lookup badge · crow's foot = many (N) · | = one (1) · ○ = nullable FK · ? = nullable col</text>",
        PAD + 14
    );
}
