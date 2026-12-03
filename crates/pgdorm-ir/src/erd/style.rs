use std::collections::HashMap;

use crate::schema::{ColumnDef, TableDef};

pub(super) const MIN_CARD_W: i32 = 264;
pub(super) const MAX_CARD_W: i32 = 384;
pub(super) const HEADER_H: i32 = 36;
pub(super) const ROW_H: i32 = 26;
pub(super) const PK_DIVIDER_H: i32 = 7;
pub(super) const FOOTER_LINE_H: i32 = 18;
pub(super) const BASE_GAP_X: i32 = 104;
pub(super) const TRACK_STEP: i32 = 14;
pub(super) const H_LANE_STEP: i32 = 20;
pub(super) const BASE_GAP_Y: i32 = 34;
pub(super) const CORNER_R: i32 = 6;
pub(super) const PAD: i32 = 28;
pub(super) const LEGEND_H: i32 = 42;
pub(super) const LOOKUP_STRIP_GAP: i32 = 40;
pub(super) const LOOKUP_COLS: usize = 4;

pub(super) struct FooterEntry {
    pub(super) display: String,
    pub(super) full: String,
}

pub(super) const EMPTY_ERD_SVG: &str = "\
<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"200\" height=\"40\" \
role=\"img\" aria-label=\"Empty PostgreSQL Schema ERD\">\
<title>Empty PostgreSQL Schema ERD</title></svg>\n";

pub(super) const SVG_STYLE: &str = r##"    <style>
      :root {
        --erd-bg: #f8fafc;
        --erd-card: #ffffff;
        --erd-stroke: #cbd5e1;
        --erd-header: #1e293b;
        --erd-header-lookup: #334155;
        --erd-title: #f8fafc;
        --erd-schema: #94a3b8;
        --erd-row-alt: #f8fafc;
        --erd-col: #0f172a;
        --erd-type: #475569;
        --erd-footer-bg: #f1f5f9;
        --erd-footer-line: #e2e8f0;
        --erd-footer-text: #334155;
        --erd-fk: #0284c7;
        --erd-fk-pill: #f0f9ff;
        --erd-fk-pill-stroke: #bae6fd;
        --erd-fk-label: #0369a1;
        --erd-ref-bg: #ede9fe;
        --erd-ref-fg: #5b21b6;
        --erd-strip-text: #475569;
        --erd-focus: #d97706;
      }
      @media (prefers-color-scheme: dark) {
        :root {
          --erd-bg: #0f172a;
          --erd-card: #1e293b;
          --erd-stroke: #334155;
          --erd-header: #0b1120;
          --erd-header-lookup: #172554;
          --erd-title: #f1f5f9;
          --erd-schema: #94a3b8;
          --erd-row-alt: #162032;
          --erd-col: #f1f5f9;
          --erd-type: #94a3b8;
          --erd-footer-bg: #0f172a;
          --erd-footer-line: #334155;
          --erd-footer-text: #cbd5e1;
          --erd-fk: #38bdf8;
          --erd-fk-pill: #0c2340;
          --erd-fk-pill-stroke: #0369a1;
          --erd-fk-label: #7dd3fc;
          --erd-ref-bg: #2e1065;
          --erd-ref-fg: #ddd6fe;
          --erd-strip-text: #94a3b8;
          --erd-focus: #fbbf24;
        }
      }
      .bg { fill: var(--erd-bg, #f8fafc); }
      .card-fill { fill: var(--erd-card, #ffffff); }
      .card-stroke { fill: none; stroke: var(--erd-stroke, #cbd5e1); stroke-width: 1.25; }
      .card-focus { fill: none; stroke: var(--erd-focus, #d97706); stroke-width: 2.5; }
      .ghost { opacity: 0.5; }
      .ghost .card-stroke { stroke-dasharray: 5 4; }
      .header { fill: var(--erd-header, #1e293b); }
      .header-lookup { fill: var(--erd-header-lookup, #334155); }
      .title { font: 600 13.5px -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; fill: var(--erd-title, #f8fafc); }
      .schema-tag { font: 500 10.5px ui-monospace, SFMono-Regular, Menlo, monospace; fill: var(--erd-schema, #94a3b8); }
      .row-alt { fill: var(--erd-row-alt, #f8fafc); }
      .col-name { font: 500 12px ui-monospace, SFMono-Regular, Menlo, monospace; fill: var(--erd-col, #0f172a); }
      .col-type { font: 400 11px ui-monospace, SFMono-Regular, Menlo, monospace; fill: var(--erd-type, #475569); }
      .badge-text { font: 700 9px -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }
      .ref-pill { fill: var(--erd-ref-bg, #ede9fe); }
      .ref-text { font: 600 10px ui-monospace, SFMono-Regular, Menlo, monospace; fill: var(--erd-ref-fg, #5b21b6); }
      .footer-bg { fill: var(--erd-footer-bg, #f1f5f9); }
      .footer-line { stroke: var(--erd-footer-line, #e2e8f0); stroke-width: 1; }
      .footer-text { font: 400 10px ui-monospace, SFMono-Regular, Menlo, monospace; fill: var(--erd-footer-text, #334155); }
      .fk-halo { fill: none; stroke: var(--erd-bg, #f8fafc); stroke-width: 5.5; stroke-linecap: round; stroke-linejoin: round; }
      .fk-line { fill: none; stroke: var(--erd-fk, #0284c7); stroke-width: 1.65; stroke-linecap: round; stroke-linejoin: round; }
      .fk-line--nullable { stroke-dasharray: 5 3.5; }
      .fk-opt { fill: var(--erd-bg, #f8fafc); stroke: var(--erd-fk, #0284c7); stroke-width: 1.65; }
      .fk-pill { fill: var(--erd-fk-pill, #f0f9ff); stroke: var(--erd-fk-pill-stroke, #bae6fd); stroke-width: 1; }
      .fk-label { font: 600 9.5px ui-monospace, SFMono-Regular, Menlo, monospace; fill: var(--erd-fk-label, #0369a1); }
      .strip-title { font: 700 11px -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; letter-spacing: 0.06em; text-transform: uppercase; fill: var(--erd-strip-text, #475569); }
      .legend-bg { fill: var(--erd-footer-bg, #f1f5f9); stroke: var(--erd-stroke, #cbd5e1); stroke-width: 1; }
      .legend-text { font: 500 11px -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; fill: var(--erd-footer-text, #334155); }
    </style>
"##;

pub(super) fn schema_hash_hex(tables: &[TableDef]) -> String {
    let mut h: u32 = 0x811c_9dc5;
    for t in tables {
        for b in t.schema.as_deref().unwrap_or("").as_bytes() {
            h ^= u32::from(*b);
            h = h.wrapping_mul(0x0100_0193);
        }
        h ^= 0x2e;
        h = h.wrapping_mul(0x0100_0193);
        for b in t.name.as_bytes() {
            h ^= u32::from(*b);
            h = h.wrapping_mul(0x0100_0193);
        }
        h ^= 0x3b;
        h = h.wrapping_mul(0x0100_0193);
    }
    format!("{h:08x}")
}

pub(super) fn is_pk_like_col(t: &TableDef, col: &ColumnDef) -> bool {
    col.primary_key
        || t.temporal_constraints
            .iter()
            .any(|tc| tc.is_primary_key && tc.columns.iter().any(|c| c == &col.name))
}

pub(super) fn is_fk_col(t: &TableDef, col: &ColumnDef) -> bool {
    t.foreign_keys
        .iter()
        .any(|fk| fk.columns.iter().any(|c| c == &col.name))
}

pub(super) fn pk_split_index(t: &TableDef) -> Option<usize> {
    let lead = t
        .columns
        .iter()
        .take_while(|c| is_pk_like_col(t, c))
        .count();
    if lead > 0 && lead < t.columns.len() {
        Some(lead)
    } else {
        None
    }
}

pub(super) fn xml_escape(s: &str) -> String {
    s.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
}

fn truncate_chars(s: &str, max_chars: usize) -> String {
    if s.chars().count() > max_chars {
        let head: String = s.chars().take(max_chars.saturating_sub(1)).collect();
        format!("{head}…")
    } else {
        s.to_string()
    }
}

pub(super) fn collect_footers(t: &TableDef, card_w: i32) -> Vec<FooterEntry> {
    let max_chars = (((card_w - 24).max(160)) / 6) as usize;
    let push = |out: &mut Vec<FooterEntry>, raw: String| {
        let display = truncate_chars(&raw, max_chars);
        out.push(FooterEntry { display, full: raw });
    };
    let mut footers = Vec::new();
    for tc in &t.temporal_constraints {
        let kind = if tc.is_primary_key { "PK" } else { "UQ" };
        let mut cols = tc.columns.clone();
        cols.push(format!("{} WITHOUT OVERLAPS", tc.range_column));
        push(&mut footers, format!("{kind} ({})", cols.join(", ")));
    }
    if let Some(p) = &t.partition_by {
        push(
            &mut footers,
            format!(
                "PARTITION BY {} ({})",
                p.strategy.as_sql(),
                p.columns.join(", ")
            ),
        );
    }
    for uq in &t.unique_constraints {
        let line = match &uq.name {
            Some(name) => format!("UQ {name} ({})", uq.columns.join(", ")),
            None => format!("UQ ({})", uq.columns.join(", ")),
        };
        push(&mut footers, line);
    }
    for chk in &t.checks {
        let clean = chk.expr_sql.replace('"', "");
        let line = match &chk.name {
            Some(name) => format!("CHECK {name}: {clean}"),
            None => format!("CHECK ({clean})"),
        };
        push(&mut footers, line);
    }
    for idx in t.resolved_indexes() {
        let prefix = if idx.unique { "UQ" } else { "IDX" };
        push(
            &mut footers,
            format!("{prefix} {} ({})", idx.name, idx.columns.join(", ")),
        );
    }
    footers
}

pub(super) fn estimate_card_width(t: &TableDef, lookup_badges: &HashMap<&str, &str>) -> i32 {
    let mut col_max = MIN_CARD_W.max((t.name.len() as i32) * 8 + 84);
    for c in &t.columns {
        let ty_len = c.pg_type.sql_name().len() + usize::from(c.nullable);
        let lookup_extra = lookup_badges
            .get(c.name.as_str())
            .map_or(0, |target| (target.len() as i32) * 6 + 26);
        let gutter = if is_pk_like_col(t, c) && is_fk_col(t, c) {
            66
        } else {
            48
        };
        let row_w =
            gutter + (c.name.len() as i32) * 7 + 20 + (ty_len as i32) * 7 + lookup_extra + 16;
        col_max = col_max.max(row_w);
    }
    let raw_footers = collect_footers(t, MAX_CARD_W);
    let mut footer_want = 0;
    for f in &raw_footers {
        footer_want = footer_want.max(26 + (f.full.chars().count() as i32) * 6);
    }
    col_max.max(footer_want.min(MAX_CARD_W))
}
