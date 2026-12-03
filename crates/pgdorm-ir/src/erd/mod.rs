//! Pure-Rust SVG Entity-Relationship Diagram generator directly from `pgdorm-ir` `TableDef`s.
//!
//! Uses a deterministic layered left-to-right Sugiyama-lite layout with barycenter crossing
//! minimization, collapses `*_type` lookup foreign keys into crisp column badges plus a
//! dedicated Lookup Types strip, fixes crow's-foot cardinality + optionality markers, supports
//! light/dark theming via CSS custom properties + `prefers-color-scheme`, namespaces SVG IDs,
//! and emits `<title>`/`<desc>` accessibility metadata.

mod cards;
mod connectors;
mod focus;
mod graph;
mod layout;
mod metrics;
mod style;

use std::collections::HashSet;
use std::fmt::Write;

use crate::schema::TableDef;

use cards::{render_card, render_defs, render_legend};
use connectors::{render_fk_connectors, render_fk_labels};
use focus::{excerpt, Emphasis};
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
        "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 {total_w} {total_h}\" \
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

    // Draw table cards first so connectors & labels can route crisply over channel gaps.
    for card in &layout.layouts {
        render_card(&mut svg, card, id_prefix, emphasis.role(card.table));
    }

    let fk_labels = render_fk_connectors(&mut svg, layout);
    render_fk_labels(&mut svg, &fk_labels);
    render_legend(&mut svg, layout.content_w, layout.legend_y);

    svg.push_str("</svg>\n");
    svg
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{ColumnDef, ForeignKeyDef, PgType, ReferentialAction};

    fn col(name: &str, pg_type: PgType, pk: bool, nullable: bool) -> ColumnDef {
        ColumnDef {
            name: name.into(),
            pg_type,
            nullable,
            primary_key: pk,
            unique: false,
            identity: pk,
            is_discriminator: false,
            default_sql: None,
            generated: None,
        }
    }

    fn sample_tables() -> Vec<TableDef> {
        let species_type = TableDef {
            schema: None,
            name: "species_type".into(),
            columns: vec![
                col("species_type_id", PgType::Int4, true, false),
                col("code", PgType::Text, false, false),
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
        let users = TableDef {
            schema: None,
            name: "users".into(),
            columns: vec![
                col("id", PgType::Int8, true, false),
                col("species_type_id", PgType::Int4, false, false),
                col(
                    "balance",
                    PgType::Numeric {
                        precision: Some(12),
                        scale: Some(2),
                    },
                    false,
                    false,
                ),
            ],
            pk_order: vec![],
            foreign_keys: vec![ForeignKeyDef {
                name: None,
                columns: vec!["species_type_id".into()],
                ref_schema: None,
                ref_table: "species_type".into(),
                ref_columns: vec!["species_type_id".into()],
                on_delete: Some(ReferentialAction::Restrict),
                auto_index: true,
                deferrable: false,
                initially_deferred: false,
            }],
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
                col("id", PgType::Int8, true, false),
                col("author_id", PgType::Int8, false, true),
            ],
            foreign_keys: vec![ForeignKeyDef {
                name: None,
                columns: vec!["author_id".into()],
                ref_schema: None,
                ref_table: "users".into(),
                ref_columns: vec!["id".into()],
                on_delete: Some(ReferentialAction::Cascade),
                auto_index: true,
                deferrable: false,
                initially_deferred: false,
            }],
            pk_order: vec![],
            unique_constraints: vec![],
            indexes: vec![],
            temporal_constraints: vec![],
            checks: vec![],
            partition_by: None,
            temp_mode: None,
        };
        vec![species_type, users, posts]
    }

    #[test]
    fn generates_layered_theme_aware_svg_with_lookup_badges_and_fixed_crows_foot() {
        let svg = to_svg_erd(&sample_tables());
        assert!(svg.starts_with("<svg "));
        assert!(svg.ends_with("</svg>\n"));
        assert!(svg.contains("<title>PostgreSQL Schema ERD</title>"));
        assert!(svg.contains(
            "<desc>2 entity table(s), 1 lookup type table(s), and 2 foreign key(s).</desc>"
        ));
        assert!(svg.contains("prefers-color-scheme: dark"));
        assert!(svg.contains("-clip-0\""));
        assert!(svg.contains("-shadow\""));
        assert!(svg.contains("→ species_type"));
        assert!(svg.contains("Lookup Type Tables (*_type)"));
        assert!(svg.contains("NUMERIC(12, 2)"));
        assert!(svg.contains(&crate::auto_ix_ident(
            "posts",
            &["author_id"],
            &[],
            false,
            Some("\"author_id\" IS NOT NULL")
        )));
        assert!(svg.contains("1:N · cascade"));
        assert!(svg.contains("class=\"fk-opt\""));
        assert!(svg.contains("Legend:"));
        assert_eq!(svg, to_svg_erd(&sample_tables()));
    }

    #[test]
    fn focus_excerpt_highlights_new_tables_and_ghosts_neighbours() {
        let svg = to_svg_erd_focus(&sample_tables(), &["posts".to_string()]);
        assert!(svg.contains("<title>PostgreSQL Schema ERD excerpt: posts</title>"));
        assert!(svg.contains("class=\"card-focus\""));
        assert!(svg.contains("class=\"ghost\""));
        assert!(svg.contains(">NEW<"));
        // The ghost `users` card keeps its key but drops unrelated columns.
        assert!(!svg.contains(">balance<"));
        assert_eq!(
            svg,
            to_svg_erd_focus(&sample_tables(), &["posts".to_string()])
        );
    }

    #[test]
    fn focus_excerpt_omits_unrelated_tables_and_falls_back_when_empty() {
        let svg = to_svg_erd_focus(&sample_tables(), &["species_type".to_string()]);
        assert!(svg.contains(">users<"));
        assert!(!svg.contains(">posts<"));
        assert_eq!(
            to_svg_erd_focus(&sample_tables(), &[]),
            to_svg_erd(&sample_tables())
        );
        assert!(to_svg_erd_focus(&sample_tables(), &["nope".to_string()]).contains("Empty"));
    }

    #[test]
    fn empty_erd_has_accessible_role_and_title() {
        let svg = to_svg_erd(&[]);
        assert!(svg.contains("role=\"img\""));
        assert!(svg.contains("<title>Empty PostgreSQL Schema ERD</title>"));
    }
}
