use std::collections::HashMap;

use crate::schema::TableDef;

pub(super) const MIN_CARD_W: i32 = 290;
pub(super) const HEADER_H: i32 = 38;
pub(super) const ROW_H: i32 = 28;
pub(super) const FOOTER_LINE_H: i32 = 19;
pub(super) const GAP_X: i32 = 136;
pub(super) const GAP_Y: i32 = 44;
pub(super) const PAD: i32 = 28;
pub(super) const LEGEND_H: i32 = 44;
pub(super) const LOOKUP_STRIP_GAP: i32 = 40;
pub(super) const LOOKUP_COLS: usize = 4;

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
      .bg { fill: var(--erd-bg); }
      .card-fill { fill: var(--erd-card); }
      .card-stroke { fill: none; stroke: var(--erd-stroke); stroke-width: 1.25; }
      .card-focus { fill: none; stroke: var(--erd-focus); stroke-width: 2.5; }
      .ghost { opacity: 0.5; }
      .ghost .card-stroke { stroke-dasharray: 5 4; }
      .header { fill: var(--erd-header); }
      .header-lookup { fill: var(--erd-header-lookup); }
      .title { font: 600 13.5px -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; fill: var(--erd-title); }
      .schema-tag { font: 500 10.5px ui-monospace, SFMono-Regular, Menlo, monospace; fill: var(--erd-schema); }
      .row-alt { fill: var(--erd-row-alt); }
      .col-name { font: 500 12px ui-monospace, SFMono-Regular, Menlo, monospace; fill: var(--erd-col); }
      .col-type { font: 400 11px ui-monospace, SFMono-Regular, Menlo, monospace; fill: var(--erd-type); }
      .badge-text { font: 700 9px -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }
      .ref-pill { fill: var(--erd-ref-bg); }
      .ref-text { font: 600 10px ui-monospace, SFMono-Regular, Menlo, monospace; fill: var(--erd-ref-fg); }
      .footer-bg { fill: var(--erd-footer-bg); }
      .footer-line { stroke: var(--erd-footer-line); stroke-width: 1; }
      .footer-text { font: 400 10px ui-monospace, SFMono-Regular, Menlo, monospace; fill: var(--erd-footer-text); }
      .fk-line { fill: none; stroke: var(--erd-fk); stroke-width: 1.75; stroke-linecap: round; stroke-linejoin: round; }
      .fk-opt { fill: var(--erd-bg); stroke: var(--erd-fk); stroke-width: 1.75; }
      .fk-pill { fill: var(--erd-fk-pill); stroke: var(--erd-fk-pill-stroke); stroke-width: 1; }
      .fk-label { font: 600 10px ui-monospace, SFMono-Regular, Menlo, monospace; fill: var(--erd-fk-label); }
      .strip-title { font: 700 11px -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; letter-spacing: 0.06em; text-transform: uppercase; fill: var(--erd-strip-text); }
      .legend-bg { fill: var(--erd-footer-bg); stroke: var(--erd-stroke); stroke-width: 1; }
      .legend-text { font: 500 11px -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; fill: var(--erd-footer-text); }
    </style>
"##;

pub(super) fn schema_hash_hex(tables: &[TableDef]) -> String {
    // Deterministic 32-bit FNV-1a hash so multiple ERDs on one HTML page never clash on IDs.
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

pub(super) fn format_check_expr(expr: &str) -> String {
    let clean = expr.replace('"', "");
    if clean.chars().count() > 74 {
        let truncated: String = clean.chars().take(73).collect();
        format!("{truncated}…")
    } else {
        clean
    }
}

pub(super) fn xml_escape(s: &str) -> String {
    s.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
}

pub(super) fn collect_footers(t: &TableDef) -> Vec<String> {
    let mut footers = Vec::new();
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
    footers
}

pub(super) fn estimate_card_width(
    t: &TableDef,
    footers: &[String],
    lookup_badges: &HashMap<&str, &str>,
) -> i32 {
    let mut w = MIN_CARD_W.max((t.name.len() as i32) * 9 + 64);
    for c in &t.columns {
        let ty_len = c.pg_type.sql_name().len() + usize::from(c.nullable);
        let lookup_extra = lookup_badges
            .get(c.name.as_str())
            .map_or(0, |target| (target.len() as i32) * 7 + 26);
        let row_w = 54 + (c.name.len() as i32) * 8 + 20 + (ty_len as i32) * 7 + lookup_extra + 16;
        w = w.max(row_w);
    }
    for f in footers {
        w = w.max(28 + (f.len() as i32) * 7);
    }
    w
}
