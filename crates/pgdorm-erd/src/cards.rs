use std::fmt::Write;

use pgdorm_ir::schema::ColumnDef;

use super::graph::CardRole;
use super::layout::{CardLayout, ErdLayout};
use super::style::{
    card_col_x_offset, column_badges, xml_escape, FOOTER_LINE_H, HEADER_H, LEGEND_H, PAD, ROW_H,
    SVG_STYLE,
};

pub(super) fn render_defs(svg: &mut String, layout: &ErdLayout<'_>, id_prefix: &str) {
    svg.push_str("  <defs>\n");
    let _ = writeln!(
        svg,
        "    <filter id=\"{id_prefix}-shadow\" x=\"-6%\" y=\"-6%\" width=\"112%\" height=\"116%\">\n      \
<feDropShadow dx=\"0\" dy=\"1.5\" stdDeviation=\"2.5\" flood-color=\"#0f172a\" flood-opacity=\"0.07\"/>\n    </filter>"
    );
    svg.push_str(SVG_STYLE);
    for card in &layout.layouts {
        let _ = writeln!(
            svg,
            "    <clipPath id=\"{id_prefix}-clip-{}\"><rect x=\"{}\" y=\"{}\" width=\"{}\" height=\"{}\" rx=\"8\"/></clipPath>",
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
    match card.table.comment.as_deref() {
        Some(c) => {
            let _ = writeln!(
                svg,
                "    <title>{} — {}</title>",
                xml_escape(&card.table.name),
                xml_escape(c)
            );
        }
        None => {
            let _ = writeln!(svg, "    <title>{}</title>", xml_escape(&card.table.name));
        }
    }
    let _ = writeln!(
        svg,
        "    <rect class=\"card-fill\" x=\"{x}\" y=\"{y}\" width=\"{w}\" height=\"{h}\" rx=\"8\"/>"
    );
    let _ = writeln!(
        svg,
        "    <g clip-path=\"url(#{id_prefix}-clip-{})\">",
        card.idx
    );

    render_card_header(svg, card, role);

    let col_x = x + card_col_x_offset(card.table);
    for (ci, col) in card.table.columns.iter().enumerate() {
        render_column_row(svg, card, ci, col, col_x);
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
        "    <rect class=\"{stroke}\" x=\"{x}\" y=\"{y}\" width=\"{w}\" height=\"{h}\" rx=\"8\"/>"
    );
    svg.push_str("  </g>\n");
}

fn render_card_header(svg: &mut String, card: &CardLayout<'_>, role: CardRole) {
    let (x, y, w) = (card.x, card.y, card.w);
    let (hdr_cls, acc_cls) = if role == CardRole::Focus {
        ("header-focus", "accent-focus")
    } else if card.is_lookup {
        ("header-lookup", "accent-lookup")
    } else {
        ("header", "accent")
    };
    let _ = writeln!(
        svg,
        "      <rect class=\"{hdr_cls}\" x=\"{x}\" y=\"{y}\" width=\"{w}\" height=\"{HEADER_H}\"/>"
    );
    let _ = writeln!(
        svg,
        "      <rect class=\"{acc_cls}\" x=\"{x}\" y=\"{y}\" width=\"{w}\" height=\"3\"/>"
    );
    let _ = writeln!(
        svg,
        "      <line class=\"footer-line\" x1=\"{x}\" y1=\"{}\" x2=\"{}\" y2=\"{}\"/>",
        y + HEADER_H,
        x + w,
        y + HEADER_H
    );

    let (ix, iy) = (x + 12, y + (HEADER_H - 12) / 2 + 1);
    let _ = writeln!(
        svg,
        "      <rect class=\"tbl-icon\" x=\"{ix}\" y=\"{iy}\" width=\"12\" height=\"12\" rx=\"2\"/>"
    );
    let _ = writeln!(
        svg,
        "      <path class=\"tbl-icon\" d=\"M {ix} {} L {} {} M {} {} L {} {}\"/>",
        iy + 4,
        ix + 12,
        iy + 4,
        ix + 5,
        iy + 4,
        ix + 5,
        iy + 12
    );

    let cy = y + HEADER_H / 2 + 1;
    let _ = writeln!(
        svg,
        "      <text class=\"title\" x=\"{}\" y=\"{cy}\" dominant-baseline=\"central\">{}</text>",
        x + 30,
        xml_escape(&card.table.name)
    );

    let header_tag: Option<&str> = if role == CardRole::Focus {
        Some("NEW")
    } else if card.table.temp_mode.is_some() {
        Some("pg_temp")
    } else if card.is_lookup {
        Some("type")
    } else {
        card.table.schema.as_deref()
    };
    if let Some(tag) = header_tag {
        let tw = (tag.len() as i32) * 6 + 12;
        let tx = x + w - 10 - tw;
        let _ = writeln!(
            svg,
            "      <rect class=\"tag-pill\" x=\"{tx}\" y=\"{}\" width=\"{tw}\" height=\"16\" rx=\"4\"/>",
            cy - 8
        );
        let _ = writeln!(
            svg,
            "      <text class=\"schema-tag\" x=\"{}\" y=\"{cy}\" text-anchor=\"middle\" dominant-baseline=\"central\">{}</text>",
            tx + tw / 2,
            xml_escape(tag)
        );
    }
}

fn render_column_row(
    svg: &mut String,
    card: &CardLayout<'_>,
    ci: usize,
    col: &ColumnDef,
    col_x: i32,
) {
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

    let badges = column_badges(card.table, col);
    let mut bx = x + 10;
    for b in badges {
        let bw = if b.label().len() == 2 { 24 } else { 28 };
        let _ = writeln!(
            svg,
            "      <rect class=\"{}\" x=\"{bx}\" y=\"{}\" width=\"{bw}\" height=\"15\" rx=\"3.5\"/>",
            b.bg_cls(),
            cy - 7
        );
        let _ = writeln!(
            svg,
            "      <text class=\"badge-text {}\" x=\"{}\" y=\"{cy}\" text-anchor=\"middle\" dominant-baseline=\"central\">{}</text>",
            b.fg_cls(),
            bx + bw / 2,
            b.label()
        );
        bx += bw + 3;
    }

    let name_cls = if col.nullable {
        "col-name-null"
    } else {
        "col-name"
    };
    match col.comment.as_deref() {
        Some(c) => {
            let _ = writeln!(
                svg,
                "      <text class=\"{name_cls}\" x=\"{col_x}\" y=\"{cy}\" dominant-baseline=\"central\"><title>{}</title>{}</text>",
                xml_escape(c),
                xml_escape(&col.name)
            );
        }
        None => {
            let _ = writeln!(
                svg,
                "      <text class=\"{name_cls}\" x=\"{col_x}\" y=\"{cy}\" dominant-baseline=\"central\">{}</text>",
                xml_escape(&col.name)
            );
        }
    }

    let mut right_cursor = x + w - 12;
    if let Some(&target_type) = card.lookup_badges.get(col.name.as_str()) {
        let ref_lbl = format!("→ {target_type}");
        let rw = (ref_lbl.chars().count() as i32) * 6 + 14;
        let rx = right_cursor - rw;
        let _ = writeln!(
            svg,
            "      <rect class=\"ref-pill\" x=\"{rx}\" y=\"{}\" width=\"{rw}\" height=\"16\" rx=\"8\"/>",
            cy - 8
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

const LEGEND_LINE_H: i32 = 18;
const LEGEND_ITEMS: [&str; 10] = [
    "Legend: PK primary key",
    "FK foreign key",
    "DSC discriminator",
    "GEN generated",
    "TMP temporal",
    "→ *_type lookup",
    "solid = NOT NULL",
    "dashed + ○ = nullable",
    "crow's foot = 1:N",
    "|| = 1:1",
];

fn estimate_legend_px(text: &str) -> i32 {
    ((text.chars().count() as i32) * 13 + 1) / 2
}

pub(super) fn wrap_legend_lines(content_w: i32) -> Vec<String> {
    let max_w = (content_w - 28).max(160);
    let mut lines: Vec<String> = Vec::new();
    let mut current = String::new();
    for item in LEGEND_ITEMS {
        if current.is_empty() {
            current.push_str(item);
            continue;
        }
        let candidate_w =
            estimate_legend_px(&current) + estimate_legend_px(" · ") + estimate_legend_px(item);
        if candidate_w <= max_w {
            current.push_str(" · ");
            current.push_str(item);
        } else {
            lines.push(current);
            current = item.to_string();
        }
    }
    if !current.is_empty() {
        lines.push(current);
    }
    lines
}

pub(super) fn legend_height(n_lines: usize) -> i32 {
    if n_lines <= 1 {
        LEGEND_H
    } else {
        20 + (n_lines as i32) * LEGEND_LINE_H
    }
}

pub(super) fn render_legend(
    svg: &mut String,
    content_w: i32,
    legend_y: i32,
    legend_h: i32,
    lines: &[String],
) {
    let _ = writeln!(
        svg,
        "  <rect class=\"legend-bg\" x=\"{PAD}\" y=\"{legend_y}\" width=\"{content_w}\" height=\"{legend_h}\" rx=\"8\"/>"
    );
    let x = PAD + 14;
    if lines.len() <= 1 {
        let ly = legend_y + legend_h / 2;
        let text = lines.first().map_or("", String::as_str);
        let _ = writeln!(
            svg,
            "  <text class=\"legend-text\" x=\"{x}\" y=\"{ly}\" dominant-baseline=\"central\">{}</text>",
            xml_escape(text)
        );
        return;
    }
    let first_y = legend_y + 10 + LEGEND_LINE_H / 2;
    let _ = write!(
        svg,
        "  <text class=\"legend-text\" x=\"{x}\" y=\"{first_y}\" dominant-baseline=\"central\">"
    );
    for (i, line) in lines.iter().enumerate() {
        let dy = if i == 0 { 0 } else { LEGEND_LINE_H };
        let _ = write!(
            svg,
            "<tspan x=\"{x}\" dy=\"{dy}\">{}</tspan>",
            xml_escape(line)
        );
    }
    svg.push_str("</text>\n");
}
