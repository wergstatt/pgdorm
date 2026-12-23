use std::collections::HashMap;

use pgdorm_ir::schema::{ColumnDef, TableDef};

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

#[derive(Clone, Copy, PartialEq, Eq)]
pub(super) enum BadgeKind {
    Pk,
    Fk,
    Dsc,
    Gen,
    Tmp,
    Uk,
}

impl BadgeKind {
    pub(super) fn label(self) -> &'static str {
        match self {
            Self::Pk => "PK",
            Self::Fk => "FK",
            Self::Dsc => "DSC",
            Self::Gen => "GEN",
            Self::Tmp => "TMP",
            Self::Uk => "UK",
        }
    }

    pub(super) fn bg_cls(self) -> &'static str {
        match self {
            Self::Pk => "b-pk-bg",
            Self::Fk => "b-fk-bg",
            Self::Dsc => "b-dsc-bg",
            Self::Gen => "b-gen-bg",
            Self::Tmp => "b-tmp-bg",
            Self::Uk => "b-uk-bg",
        }
    }

    pub(super) fn fg_cls(self) -> &'static str {
        match self {
            Self::Pk => "b-pk-fg",
            Self::Fk => "b-fk-fg",
            Self::Dsc => "b-dsc-fg",
            Self::Gen => "b-gen-fg",
            Self::Tmp => "b-tmp-fg",
            Self::Uk => "b-uk-fg",
        }
    }
}

pub(super) const EMPTY_ERD_SVG: &str = "\
<svg class=\"pgdorm-erd\" xmlns=\"http://www.w3.org/2000/svg\" width=\"200\" height=\"40\" \
role=\"img\" aria-label=\"Empty PostgreSQL Schema ERD\">\
<title>Empty PostgreSQL Schema ERD</title></svg>\n";

pub(super) const SVG_STYLE: &str = r##"    <style>
      .pgdorm-erd {
        --erd-bg: #f8f4ec; --erd-card: #fffdf8; --erd-stroke: #ddd4c4;
        --erd-header: #efe9dc; --erd-header-lookup: #f3edf8; --erd-header-focus: #fbf1d9;
        --erd-accent: #1e508c; --erd-accent-lookup: #7b4b94; --erd-focus: #c88a1e;
        --erd-title: #1e1915; --erd-icon: #61564c; --erd-tag-bg: #e4dccb; --erd-schema: #362f29;
        --erd-row-alt: #f5f0e6; --erd-col: #1e1915; --erd-col-null: #362f29; --erd-type: #61564c;
        --erd-footer-bg: #f1ebe0; --erd-footer-line: #ddd4c4; --erd-footer-text: #362f29;
        --erd-fk: #1e508c; --erd-fk-pill: #e6eef8; --erd-fk-pill-stroke: #8bb0d8; --erd-fk-label: #163b68;
        --erd-ref-bg: #f0e8f7; --erd-ref-fg: #58316d; --erd-strip-text: #362f29;
        --erd-pk-bg: #fbf1d9; --erd-pk-fg: #7f5109;
        --erd-fkb-bg: #e6eef8; --erd-fkb-fg: #163b68;
        --erd-dsc-bg: #f0e8f7; --erd-dsc-fg: #58316d;
        --erd-gen-bg: #e3f2ed; --erd-gen-fg: #146352;
        --erd-tmp-bg: #faebe6; --erd-tmp-fg: #8f341e;
        --erd-uk-bg: #f9ece3; --erd-uk-fg: #7e3714;
      }
      @media (prefers-color-scheme: dark) {
        .pgdorm-erd {
          --erd-bg: #161311; --erd-card: #1f1b18; --erd-stroke: #3a332d;
          --erd-header: #28231f; --erd-header-lookup: #2c2432; --erd-header-focus: #342919;
          --erd-accent: #7eb2e6; --erd-accent-lookup: #c29be0; --erd-focus: #e5b24c;
          --erd-title: #f5efe4; --erd-icon: #a69b8d; --erd-tag-bg: #332c26; --erd-schema: #d9d0c3;
          --erd-row-alt: #24201c; --erd-col: #f5efe4; --erd-col-null: #d9d0c3; --erd-type: #a69b8d;
          --erd-footer-bg: #1a1613; --erd-footer-line: #342d27; --erd-footer-text: #d9d0c3;
          --erd-fk: #7eb2e6; --erd-fk-pill: #1a2a3d; --erd-fk-pill-stroke: #4674a6; --erd-fk-label: #bcd8f5;
          --erd-ref-bg: #32243d; --erd-ref-fg: #e2ccf5; --erd-strip-text: #d9d0c3;
          --erd-pk-bg: #3d2c12; --erd-pk-fg: #f3ce7a;
          --erd-fkb-bg: #1a2a3d; --erd-fkb-fg: #bcd8f5;
          --erd-dsc-bg: #32243d; --erd-dsc-fg: #e2ccf5;
          --erd-gen-bg: #123028; --erd-gen-fg: #8ae2c8;
          --erd-tmp-bg: #3b2019; --erd-tmp-fg: #f3b3a0;
          --erd-uk-bg: #3b2416; --erd-uk-fg: #f2be91;
        }
      }
      .pgdorm-erd .bg { fill: var(--erd-bg, #f8f4ec); }
      .pgdorm-erd .card-fill { fill: var(--erd-card, #fffdf8); }
      .pgdorm-erd .card-stroke { fill: none; stroke: var(--erd-stroke, #ddd4c4); stroke-width: 1.15; }
      .pgdorm-erd .card-focus { fill: none; stroke: var(--erd-focus, #c88a1e); stroke-width: 2.2; }
      .pgdorm-erd .ghost { opacity: 0.52; }
      .pgdorm-erd .ghost .card-stroke { stroke-dasharray: 5 4; }
      .pgdorm-erd .header { fill: var(--erd-header, #efe9dc); }
      .pgdorm-erd .header-lookup { fill: var(--erd-header-lookup, #f3edf8); }
      .pgdorm-erd .header-focus { fill: var(--erd-header-focus, #fbf1d9); }
      .pgdorm-erd .accent { fill: var(--erd-accent, #1e508c); }
      .pgdorm-erd .accent-lookup { fill: var(--erd-accent-lookup, #7b4b94); }
      .pgdorm-erd .accent-focus { fill: var(--erd-focus, #c88a1e); }
      .pgdorm-erd .tbl-icon { fill: none; stroke: var(--erd-icon, #61564c); stroke-width: 1.25; }
      .pgdorm-erd .title { font: 600 13px "Source Sans 3", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; fill: var(--erd-title, #1e1915); }
      .pgdorm-erd .tag-pill { fill: var(--erd-tag-bg, #e4dccb); }
      .pgdorm-erd .schema-tag { font: 600 9.5px "JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, monospace; fill: var(--erd-schema, #362f29); }
      .pgdorm-erd .row-alt { fill: var(--erd-row-alt, #f5f0e6); }
      .pgdorm-erd .col-name { font: 600 12px "JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, monospace; fill: var(--erd-col, #1e1915); }
      .pgdorm-erd .col-name-null { font: 400 12px "JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, monospace; fill: var(--erd-col-null, #362f29); }
      .pgdorm-erd .col-type { font: 400 11px "JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, monospace; fill: var(--erd-type, #61564c); }
      .pgdorm-erd .badge-text { font: 700 8.5px "Source Sans 3", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }
      .pgdorm-erd .b-pk-bg { fill: var(--erd-pk-bg, #fbf1d9); } .pgdorm-erd .b-pk-fg { fill: var(--erd-pk-fg, #7f5109); }
      .pgdorm-erd .b-fk-bg { fill: var(--erd-fkb-bg, #e6eef8); } .pgdorm-erd .b-fk-fg { fill: var(--erd-fkb-fg, #163b68); }
      .pgdorm-erd .b-dsc-bg { fill: var(--erd-dsc-bg, #f0e8f7); } .pgdorm-erd .b-dsc-fg { fill: var(--erd-dsc-fg, #58316d); }
      .pgdorm-erd .b-gen-bg { fill: var(--erd-gen-bg, #e3f2ed); } .pgdorm-erd .b-gen-fg { fill: var(--erd-gen-fg, #146352); }
      .pgdorm-erd .b-tmp-bg { fill: var(--erd-tmp-bg, #faebe6); } .pgdorm-erd .b-tmp-fg { fill: var(--erd-tmp-fg, #8f341e); }
      .pgdorm-erd .b-uk-bg { fill: var(--erd-uk-bg, #f9ece3); } .pgdorm-erd .b-uk-fg { fill: var(--erd-uk-fg, #7e3714); }
      .pgdorm-erd .ref-pill { fill: var(--erd-ref-bg, #f0e8f7); }
      .pgdorm-erd .ref-text { font: 600 10px "JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, monospace; fill: var(--erd-ref-fg, #58316d); }
      .pgdorm-erd .footer-bg { fill: var(--erd-footer-bg, #f1ebe0); }
      .pgdorm-erd .footer-line { stroke: var(--erd-footer-line, #ddd4c4); stroke-width: 1; }
      .pgdorm-erd .footer-text { font: 400 10px "JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, monospace; fill: var(--erd-footer-text, #362f29); }
      .pgdorm-erd .fk-halo { fill: none; stroke: var(--erd-bg, #f8f4ec); stroke-width: 5.5; stroke-linecap: round; stroke-linejoin: round; }
      .pgdorm-erd .fk-line { fill: none; stroke: var(--erd-fk, #1e508c); stroke-width: 1.6; stroke-linecap: round; stroke-linejoin: round; }
      .pgdorm-erd .fk-line--nullable { stroke-dasharray: 5 3.5; }
      .pgdorm-erd .fk-opt { fill: var(--erd-bg, #f8f4ec); stroke: var(--erd-fk, #1e508c); stroke-width: 1.6; }
      .pgdorm-erd .fk-pill { fill: var(--erd-fk-pill, #e6eef8); stroke: var(--erd-fk-pill-stroke, #8bb0d8); stroke-width: 1; }
      .pgdorm-erd .fk-label { font: 600 9.5px "JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, monospace; fill: var(--erd-fk-label, #163b68); }
      .pgdorm-erd .strip-title { font: 700 11px "Source Sans 3", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; letter-spacing: 0.06em; text-transform: uppercase; fill: var(--erd-strip-text, #362f29); }
      .pgdorm-erd .legend-bg { fill: var(--erd-footer-bg, #f1ebe0); stroke: var(--erd-stroke, #ddd4c4); stroke-width: 1; }
      .pgdorm-erd .legend-text { font: 500 11px "Source Sans 3", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; fill: var(--erd-footer-text, #362f29); }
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

pub(super) fn column_badges(t: &TableDef, col: &ColumnDef) -> [Option<BadgeKind>; 2] {
    let is_pk = is_pk_like_col(t, col);
    let is_fk = is_fk_col(t, col);
    let is_tmp = t
        .temporal_constraints
        .iter()
        .any(|tc| tc.range_column == col.name)
        || t.foreign_keys
            .iter()
            .any(|fk| fk.period && fk.columns.last().is_some_and(|c| c == &col.name));
    let primary = if is_pk {
        Some(BadgeKind::Pk)
    } else if col.is_discriminator {
        Some(BadgeKind::Dsc)
    } else if col.generated.is_some() {
        Some(BadgeKind::Gen)
    } else if is_tmp {
        Some(BadgeKind::Tmp)
    } else if col.unique {
        Some(BadgeKind::Uk)
    } else {
        None
    };
    let fk_badge = is_fk.then_some(BadgeKind::Fk);
    match (primary, fk_badge) {
        (Some(p), Some(f)) => [Some(p), Some(f)],
        (Some(p), None) => [Some(p), None],
        (None, Some(f)) => [Some(f), None],
        (None, None) => [None, None],
    }
}

pub(super) fn card_col_x_offset(t: &TableDef) -> i32 {
    if t.columns.iter().any(|c| column_badges(t, c)[1].is_some()) {
        70
    } else {
        46
    }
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

pub(super) fn format_period_cols(cols: &[String], period: bool) -> String {
    if !period || cols.is_empty() {
        return cols.join(", ");
    }
    let last = cols.len() - 1;
    cols.iter()
        .enumerate()
        .map(|(i, c)| {
            if i == last {
                format!("PERIOD {c}")
            } else {
                c.clone()
            }
        })
        .collect::<Vec<_>>()
        .join(", ")
}

pub(super) fn collect_raw_footers(t: &TableDef) -> Vec<String> {
    let mut footers = Vec::new();
    for tc in &t.temporal_constraints {
        let kind = if tc.is_primary_key { "PK" } else { "UQ" };
        let mut cols = tc.columns.clone();
        cols.push(format!("{} WITHOUT OVERLAPS", tc.range_column));
        footers.push(format!("{kind} ({})", cols.join(", ")));
    }
    for fk in &t.foreign_keys {
        if fk.period && !fk.columns.is_empty() {
            let cols = format_period_cols(&fk.columns, true);
            let rcols = format_period_cols(&fk.ref_columns, true);
            footers.push(format!("FK ({cols}) → {} ({rcols})", fk.ref_table));
        }
    }
    for ex in &t.excludes {
        let elems: Vec<String> = ex
            .elements
            .iter()
            .map(|(col, op)| format!("{col} WITH {op}"))
            .collect();
        let where_part = ex
            .where_sql
            .as_deref()
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map_or_else(String::new, |w| format!(" WHERE ({})", w.replace('"', "")));
        let line = if ex.name.is_empty() {
            format!(
                "EXCLUDE USING {} ({}){where_part}",
                ex.using.as_sql(),
                elems.join(", ")
            )
        } else {
            format!(
                "EXCLUDE {} USING {} ({}){where_part}",
                ex.name,
                ex.using.as_sql(),
                elems.join(", ")
            )
        };
        footers.push(line);
    }
    if !t.external_partition {
        if let Some(p) = &t.partition_by {
            footers.push(format!(
                "PARTITION BY {} ({})",
                p.strategy.as_sql(),
                p.columns.join(", ")
            ));
        }
    }
    for uq in &t.unique_constraints {
        let line = match &uq.name {
            Some(name) => format!("UQ {name} ({})", uq.columns.join(", ")),
            None => format!("UQ ({})", uq.columns.join(", ")),
        };
        footers.push(line);
    }
    for chk in &t.checks {
        let clean = chk.expr_sql.replace('"', "");
        let line = match &chk.name {
            Some(name) => format!("CHECK {name}: {clean}"),
            None => format!("CHECK ({clean})"),
        };
        footers.push(line);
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

pub(super) fn finalize_footers(raw: Vec<String>, card_w: i32) -> Vec<FooterEntry> {
    let max_chars = (((card_w - 24).max(160)) / 6) as usize;
    raw.into_iter()
        .map(|full| {
            let display = truncate_chars(&full, max_chars);
            FooterEntry { display, full }
        })
        .collect()
}

pub(super) fn estimate_card_width(
    t: &TableDef,
    lookup_badges: &HashMap<&str, &str>,
    raw_footers: &[String],
) -> i32 {
    let gutter = card_col_x_offset(t);
    let mut col_max = MIN_CARD_W.max((t.name.len() as i32) * 8 + 96);
    for c in &t.columns {
        let ty_len = c.pg_type.sql_name().len() + usize::from(c.nullable);
        let lookup_extra = lookup_badges
            .get(c.name.as_str())
            .map_or(0, |target| (target.len() as i32) * 7 + 30);
        let row_w =
            gutter + (c.name.len() as i32) * 8 + 24 + (ty_len as i32) * 7 + lookup_extra + 16;
        col_max = col_max.max(row_w);
    }
    let mut footer_want = 0;
    for full in raw_footers {
        footer_want = footer_want.max(26 + (full.chars().count() as i32) * 6);
    }
    col_max.max(footer_want.min(MAX_CARD_W))
}
