//! Pure-Rust SVG Entity-Relationship Diagram generator directly from `pgdorm-ir` `TableDef`s.
//!
//! Uses Sugiyama layering with virtual dummy-node crossing minimization, dynamic gutter sizing,
//! orthogonal Manhattan column-to-column routing with zero card crossings, `*_type` lookup
//! badges + dedicated Lookup Types strip, light/dark theming with hex fallbacks, and `<title>`
//! accessibility tooltips.
#![cfg_attr(test, allow(clippy::unwrap_used))]

mod cards;
mod connectors;
mod graph;
mod layout;
mod routing;
mod style;
#[cfg(test)]
mod tests;

use std::collections::HashSet;
use std::fmt::Write;

use pgdorm_ir::schema::TableDef;

use cards::{render_card, render_defs, render_legend};
use connectors::{render_fk_connectors, render_fk_labels};
use graph::{excerpt, Emphasis};
use layout::{build_layout, ErdLayout};
use style::{schema_hash_hex, EMPTY_ERD_SVG, PAD};

/// Render a deterministic, visually crisp, theme-aware SVG ERD for `tables`.
pub fn to_svg_erd(tables: &[TableDef]) -> String {
    if tables.is_empty() {
        return String::from(EMPTY_ERD_SVG);
    }
    let id_prefix = format!("erd-{}", schema_hash_hex(tables));
    let erd_layout = build_layout(tables);
    render_svg(&erd_layout, &id_prefix, &Emphasis::none())
}

/// Render an ERD *excerpt*: `focus` tables in full and highlighted, their one-hop FK
/// neighbours as muted key-only ghost cards, everything else omitted. An empty `focus`
/// renders the whole schema like [`to_svg_erd`].
pub fn to_svg_erd_focus(tables: &[TableDef], focus: &[String]) -> String {
    if focus.is_empty() {
        return to_svg_erd(tables);
    }
    let emphasis = Emphasis {
        focus: focus.iter().cloned().collect::<HashSet<_>>(),
    };
    let subset = excerpt(tables, &emphasis.focus);
    if subset.is_empty() {
        return String::from(EMPTY_ERD_SVG);
    }
    let id_prefix = format!("erd-{}", schema_hash_hex(&subset));
    let erd_layout = build_layout(&subset);
    render_svg(&erd_layout, &id_prefix, &emphasis)
}

fn render_title(svg: &mut String, layout: &ErdLayout<'_>, emphasis: &Emphasis) {
    let mut focus: Vec<&str> = emphasis.focus.iter().map(String::as_str).collect();
    focus.sort_unstable();
    let title = if focus.is_empty() {
        String::from("PostgreSQL Schema ERD")
    } else {
        format!("PostgreSQL Schema ERD excerpt: {}", focus.join(", "))
    };
    let _ = writeln!(svg, "  <title>{}</title>", style::xml_escape(&title));
    let ghosts = if focus.is_empty() {
        String::new()
    } else {
        format!(
            " Highlighted: {}; neighbouring tables are shown faded with key columns only.",
            focus.join(", ")
        )
    };
    let _ = writeln!(
        svg,
        "  <desc>{} entity table(s), {} lookup type table(s), and {} foreign key(s).{}</desc>",
        layout.n_entities,
        layout.n_lookups,
        layout.total_fks,
        style::xml_escape(&ghosts)
    );
}

fn render_svg(layout: &ErdLayout<'_>, id_prefix: &str, emphasis: &Emphasis) -> String {
    let mut svg = String::with_capacity(8192);
    let (total_w, total_h) = (layout.total_w, layout.total_h);

    let _ = writeln!(
        svg,
        "<svg class=\"pgdorm-erd\" xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 {total_w} {total_h}\" \
width=\"{total_w}\" height=\"{total_h}\" role=\"img\" aria-label=\"PostgreSQL Schema ERD\">"
    );
    render_title(&mut svg, layout, emphasis);

    render_defs(&mut svg, layout, id_prefix);
    let _ = writeln!(
        svg,
        "  <rect class=\"bg\" x=\"0\" y=\"0\" width=\"{total_w}\" height=\"{total_h}\" rx=\"12\"/>"
    );

    if let Some(sy) = layout.lookup_strip_top {
        let _ = writeln!(
            svg,
            "  <line class=\"footer-line\" x1=\"{PAD}\" y1=\"{}\" x2=\"{}\" y2=\"{}\"/>",
            sy - 14,
            total_w - PAD,
            sy - 14
        );
        let _ = writeln!(
            svg,
            "  <text class=\"strip-title\" x=\"{PAD}\" y=\"{}\">Lookup Type Tables (*_type) — referenced via inline column badges</text>",
            sy + 8
        );
    }

    for card in &layout.layouts {
        render_card(&mut svg, card, id_prefix, emphasis.role(card.table));
    }

    let fk_chips = render_fk_connectors(&mut svg, layout);
    render_fk_labels(&mut svg, &fk_chips);
    render_legend(
        &mut svg,
        layout.content_w,
        layout.legend_y,
        layout.legend_h,
        &layout.legend_lines,
    );

    svg.push_str("</svg>\n");
    svg
}
