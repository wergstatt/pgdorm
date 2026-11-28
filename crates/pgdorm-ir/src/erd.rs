//! Pure-Rust SVG Entity-Relationship Diagram generator directly from `pgdorm-ir` `TableDef`s.
//!
//! Uses a deterministic layered left-to-right Sugiyama-lite layout with barycenter crossing
//! minimization, collapses `*_type` lookup foreign keys into crisp column badges plus a
//! dedicated Lookup Types strip, fixes crow's-foot cardinality + optionality markers, supports
//! light/dark theming via CSS custom properties + `prefers-color-scheme`, namespaces SVG IDs,
//! and emits `<title>`/`<desc>` accessibility metadata.

use std::collections::{HashMap, HashSet};
use std::fmt::Write;

use crate::schema::{ForeignKeyDef, TableDef};

const MIN_CARD_W: i32 = 290;
const HEADER_H: i32 = 38;
const ROW_H: i32 = 28;
const FOOTER_LINE_H: i32 = 19;
const GAP_X: i32 = 136;
const GAP_Y: i32 = 44;
const PAD: i32 = 28;
const LEGEND_H: i32 = 44;
const LOOKUP_STRIP_GAP: i32 = 40;
const LOOKUP_COLS: usize = 4;

type TableKey<'a> = (Option<&'a str>, &'a str);

struct CardLayout<'a> {
    idx: usize,
    table: &'a TableDef,
    x: i32,
    y: i32,
    w: i32,
    h: i32,
    is_lookup: bool,
    col_y: HashMap<&'a str, i32>,
    lookup_badges: HashMap<&'a str, &'a str>,
    footers: Vec<String>,
}

struct FkLabel {
    x: i32,
    y: i32,
    text: String,
}

fn table_key(t: &TableDef) -> TableKey<'_> {
    (t.schema.as_deref(), t.name.as_str())
}

fn is_lookup_table(t: &TableDef) -> bool {
    t.name.ends_with("_type") && t.foreign_keys.is_empty()
}

fn schema_hash_hex(tables: &[TableDef]) -> String {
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

fn collect_footers(t: &TableDef) -> Vec<String> {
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

fn estimate_card_width(
    t: &TableDef,
    footers: &[String],
    lookup_badges: &HashMap<&str, &str>,
) -> i32 {
    let mut w = MIN_CARD_W;
    let title_w = (t.name.len() as i32) * 9 + 64;
    w = w.max(title_w);

    for c in &t.columns {
        let mut ty_len = c.pg_type.sql_name().len();
        if c.nullable {
            ty_len += 1;
        }
        let lookup_extra = lookup_badges
            .get(c.name.as_str())
            .map_or(0, |target| (target.len() as i32) * 7 + 26);
        let row_w = 54 + (c.name.len() as i32) * 8 + 20 + (ty_len as i32) * 7 + lookup_extra + 16;
        w = w.max(row_w);
    }

    for f in footers {
        let fw = 28 + (f.len() as i32) * 7;
        w = w.max(fw);
    }
    w
}

/// Assign longest-path left-to-right ranks for `entity_indices`, breaking any cycles greedily.
fn assign_ranks(
    entity_indices: &[usize],
    edges: &[(usize, usize)], // (parent_local_idx, child_local_idx)
) -> Vec<usize> {
    let n = entity_indices.len();
    let mut adj: Vec<Vec<usize>> = vec![Vec::new(); n];
    for &(u, v) in edges {
        if u != v && !adj[u].contains(&v) {
            adj[u].push(v);
        }
    }
    for list in &mut adj {
        list.sort_unstable();
    }

    // Break cycles via deterministic DFS back-edge filtering.
    let mut color = vec![0u8; n]; // 0=unvisited, 1=visiting, 2=done
    let mut dag_edges: Vec<(usize, usize)> = Vec::new();
    fn dfs(u: usize, adj: &[Vec<usize>], color: &mut [u8], dag_edges: &mut Vec<(usize, usize)>) {
        color[u] = 1;
        for &v in &adj[u] {
            if color[v] == 1 {
                continue; // back-edge breaks cycle
            }
            dag_edges.push((u, v));
            if color[v] == 0 {
                dfs(v, adj, color, dag_edges);
            }
        }
        color[u] = 2;
    }
    for u in 0..n {
        if color[u] == 0 {
            dfs(u, &adj, &mut color, &mut dag_edges);
        }
    }

    // Longest-path rank relaxation on the DAG.
    let mut rank = vec![0usize; n];
    for _ in 0..n {
        let mut changed = false;
        for &(u, v) in &dag_edges {
            if rank[v] < rank[u] + 1 {
                rank[v] = rank[u] + 1;
                changed = true;
            }
        }
        if !changed {
            break;
        }
    }
    rank
}

/// Order nodes inside each rank using 16 deterministic barycenter sweeps to minimize crossings.
fn order_layers(
    n_entities: usize,
    ranks: &[usize],
    edges: &[(usize, usize)],
    tables: &[TableDef],
    entity_indices: &[usize],
) -> Vec<Vec<usize>> {
    let max_rank = ranks.iter().copied().max().unwrap_or(0);
    let mut layers: Vec<Vec<usize>> = vec![Vec::new(); max_rank + 1];
    for (local, &r) in ranks.iter().enumerate() {
        layers[r].push(local);
    }
    for layer in &mut layers {
        layer.sort_by(|&a, &b| {
            tables[entity_indices[a]]
                .name
                .cmp(&tables[entity_indices[b]].name)
        });
    }

    let mut parents: Vec<Vec<usize>> = vec![Vec::new(); n_entities];
    let mut children: Vec<Vec<usize>> = vec![Vec::new(); n_entities];
    for &(u, v) in edges {
        if u != v {
            children[u].push(v);
            parents[v].push(u);
        }
    }

    let mut pos = vec![0usize; n_entities];
    for _sweep in 0..16 {
        // Forward sweep (left -> right)
        for r in 0..layers.len() {
            for (idx, &node) in layers[r].iter().enumerate() {
                pos[node] = idx;
            }
            if r + 1 < layers.len() {
                let next_layer = &mut layers[r + 1];
                next_layer.sort_by(|&a, &b| {
                    let ba = barycenter(&parents[a], &pos, r, ranks);
                    let bb = barycenter(&parents[b], &pos, r, ranks);
                    ba.total_cmp(&bb).then_with(|| {
                        tables[entity_indices[a]]
                            .name
                            .cmp(&tables[entity_indices[b]].name)
                    })
                });
            }
        }
        // Backward sweep (right -> left)
        for r in (0..layers.len()).rev() {
            for (idx, &node) in layers[r].iter().enumerate() {
                pos[node] = idx;
            }
            if r > 0 {
                let prev_layer = &mut layers[r - 1];
                prev_layer.sort_by(|&a, &b| {
                    let ba = barycenter(&children[a], &pos, r, ranks);
                    let bb = barycenter(&children[b], &pos, r, ranks);
                    ba.total_cmp(&bb).then_with(|| {
                        tables[entity_indices[a]]
                            .name
                            .cmp(&tables[entity_indices[b]].name)
                    })
                });
            }
        }
    }

    layers
}

fn barycenter(neighbors: &[usize], pos: &[usize], target_rank: usize, ranks: &[usize]) -> f64 {
    let mut sum = 0.0;
    let mut count = 0usize;
    for &nb in neighbors {
        if ranks[nb] == target_rank {
            sum += pos[nb] as f64;
            count += 1;
        }
    }
    if count == 0 {
        f64::INFINITY
    } else {
        sum / (count as f64)
    }
}

/// Render a deterministic, visually crisp, theme-aware SVG ERD for `tables`.
pub fn to_svg_erd(tables: &[TableDef]) -> String {
    if tables.is_empty() {
        return String::from(
            "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"200\" height=\"40\" \
role=\"img\" aria-label=\"Empty PostgreSQL Schema ERD\"><title>Empty PostgreSQL Schema ERD</title></svg>\n",
        );
    }

    let id_prefix = format!("erd-{}", schema_hash_hex(tables));

    // Index tables by (schema, name) and fallback name-only lookup.
    let mut by_key: HashMap<TableKey<'_>, usize> = HashMap::with_capacity(tables.len());
    let mut by_name: HashMap<&str, usize> = HashMap::with_capacity(tables.len());
    for (i, t) in tables.iter().enumerate() {
        by_key.insert(table_key(t), i);
        by_name.entry(t.name.as_str()).or_insert(i);
    }

    let resolve_fk_target = |t: &TableDef, fk: &ForeignKeyDef| -> Option<usize> {
        let schema = fk.ref_schema.as_deref().or(t.schema.as_deref());
        by_key
            .get(&(schema, fk.ref_table.as_str()))
            .or_else(|| by_key.get(&(None, fk.ref_table.as_str())))
            .or_else(|| by_name.get(fk.ref_table.as_str()))
            .copied()
    };

    // Identify *_type lookup tables that are referenced as targets (only collapse if non-lookup entities exist).
    let has_entities = tables.iter().any(|t| !is_lookup_table(t));
    let lookup_set: HashSet<usize> = if has_entities {
        tables
            .iter()
            .enumerate()
            .filter(|(_, t)| is_lookup_table(t))
            .map(|(i, _)| i)
            .collect()
    } else {
        HashSet::new()
    };

    let entity_indices: Vec<usize> = (0..tables.len())
        .filter(|i| !lookup_set.contains(i))
        .collect();
    let lookup_indices: Vec<usize> = (0..tables.len())
        .filter(|i| lookup_set.contains(i))
        .collect();

    let entity_local: HashMap<usize, usize> = entity_indices
        .iter()
        .enumerate()
        .map(|(loc, &glob)| (glob, loc))
        .collect();

    // Collect lookup badges per table and entity->entity directed edges (parent -> child).
    let mut all_lookup_badges: Vec<HashMap<&str, &str>> = vec![HashMap::new(); tables.len()];
    let mut entity_edges: Vec<(usize, usize)> = Vec::new();
    for (child_glob, t) in tables.iter().enumerate() {
        for fk in &t.foreign_keys {
            let Some(parent_glob) = resolve_fk_target(t, fk) else {
                continue;
            };
            if lookup_set.contains(&parent_glob) {
                for col in &fk.columns {
                    all_lookup_badges[child_glob]
                        .insert(col.as_str(), tables[parent_glob].name.as_str());
                }
            } else if let (Some(&p_loc), Some(&c_loc)) = (
                entity_local.get(&parent_glob),
                entity_local.get(&child_glob),
            ) {
                if p_loc != c_loc {
                    entity_edges.push((p_loc, c_loc));
                }
            }
        }
    }

    // Compute card dimensions.
    let mut widths = Vec::with_capacity(tables.len());
    let mut heights = Vec::with_capacity(tables.len());
    let mut footer_lists = Vec::with_capacity(tables.len());
    for (i, t) in tables.iter().enumerate() {
        let footers = collect_footers(t);
        let footer_h = if footers.is_empty() {
            0
        } else {
            14 + (footers.len() as i32) * FOOTER_LINE_H
        };
        widths.push(estimate_card_width(t, &footers, &all_lookup_badges[i]));
        heights.push(HEADER_H + (t.columns.len() as i32) * ROW_H + footer_h);
        footer_lists.push(footers);
    }

    // Layered LR layout for entity tables.
    let ranks = assign_ranks(&entity_indices, &entity_edges);
    let layers = order_layers(
        entity_indices.len(),
        &ranks,
        &entity_edges,
        tables,
        &entity_indices,
    );

    let layer_widths: Vec<i32> = layers
        .iter()
        .map(|layer| {
            layer
                .iter()
                .map(|&loc| widths[entity_indices[loc]])
                .max()
                .unwrap_or(MIN_CARD_W)
        })
        .collect();
    let layer_heights: Vec<i32> = layers
        .iter()
        .map(|layer| {
            let sum: i32 = layer.iter().map(|&loc| heights[entity_indices[loc]]).sum();
            let gaps = ((layer.len() as i32) - 1).max(0) * GAP_Y;
            sum + gaps
        })
        .collect();

    let entity_area_h = layer_heights.iter().copied().max().unwrap_or(0);
    let entity_area_w =
        layer_widths.iter().sum::<i32>() + ((layer_widths.len() as i32) - 1).max(0) * GAP_X;

    let mut layouts: Vec<CardLayout<'_>> = Vec::with_capacity(tables.len());
    let mut glob_to_layout: HashMap<usize, usize> = HashMap::with_capacity(tables.len());

    let mut cur_x = PAD;
    for (r, layer) in layers.iter().enumerate() {
        let lh = layer_heights[r];
        let mut cur_y = PAD + (entity_area_h - lh) / 2;
        for &loc in layer {
            let glob = entity_indices[loc];
            let t = &tables[glob];
            let mut col_y = HashMap::new();
            for (ci, c) in t.columns.iter().enumerate() {
                col_y.insert(
                    c.name.as_str(),
                    cur_y + HEADER_H + (ci as i32) * ROW_H + ROW_H / 2,
                );
            }
            let layout_idx = layouts.len();
            glob_to_layout.insert(glob, layout_idx);
            layouts.push(CardLayout {
                idx: glob,
                table: t,
                x: cur_x,
                y: cur_y,
                w: widths[glob],
                h: heights[glob],
                is_lookup: false,
                col_y,
                lookup_badges: std::mem::take(&mut all_lookup_badges[glob]),
                footers: std::mem::take(&mut footer_lists[glob]),
            });
            cur_y += heights[glob] + GAP_Y;
        }
        cur_x += layer_widths[r] + GAP_X;
    }

    // Place *_type lookup tables in a clean horizontal strip below entity tables.
    let mut lookup_strip_top: Option<i32> = None;
    let mut lookup_area_w = 0i32;
    let mut lookup_area_h = 0i32;
    if !lookup_indices.is_empty() {
        let strip_y = PAD + entity_area_h + LOOKUP_STRIP_GAP;
        lookup_strip_top = Some(strip_y);
        let strip_card_start_y = strip_y + 28;
        let n_cols = lookup_indices.len().min(LOOKUP_COLS);
        let mut col_w = vec![0i32; n_cols];
        for (i, &glob) in lookup_indices.iter().enumerate() {
            let c = i % LOOKUP_COLS;
            col_w[c] = col_w[c].max(widths[glob]);
        }
        let mut col_x = Vec::with_capacity(n_cols);
        let mut lx = PAD;
        for &cw in &col_w {
            col_x.push(lx);
            lx += cw + 32;
        }
        lookup_area_w = col_w.iter().sum::<i32>() + ((n_cols as i32) - 1).max(0) * 32;

        let mut cur_y = strip_card_start_y;
        for chunk in lookup_indices.chunks(LOOKUP_COLS) {
            let row_h = chunk
                .iter()
                .map(|&glob| heights[glob])
                .max()
                .unwrap_or(HEADER_H);
            for (ci, &glob) in chunk.iter().enumerate() {
                let t = &tables[glob];
                let x = col_x[ci];
                let y = cur_y;
                let mut col_y = HashMap::new();
                for (col_i, c) in t.columns.iter().enumerate() {
                    col_y.insert(
                        c.name.as_str(),
                        y + HEADER_H + (col_i as i32) * ROW_H + ROW_H / 2,
                    );
                }
                let layout_idx = layouts.len();
                glob_to_layout.insert(glob, layout_idx);
                layouts.push(CardLayout {
                    idx: glob,
                    table: t,
                    x,
                    y,
                    w: widths[glob],
                    h: heights[glob],
                    is_lookup: true,
                    col_y,
                    lookup_badges: std::mem::take(&mut all_lookup_badges[glob]),
                    footers: std::mem::take(&mut footer_lists[glob]),
                });
            }
            cur_y += row_h + 24;
        }
        lookup_area_h = cur_y - strip_y - 24;
    }

    let content_w = entity_area_w.max(lookup_area_w).max(620);
    let total_w = PAD * 2 + content_w;
    let body_bottom = if let Some(sy) = lookup_strip_top {
        sy + lookup_area_h
    } else {
        PAD + entity_area_h
    };
    let legend_y = body_bottom + 24;
    let total_h = legend_y + LEGEND_H + PAD / 2;

    let n_entities = entity_indices.len();
    let n_lookups = lookup_indices.len();
    let total_fks: usize = tables.iter().map(|t| t.foreign_keys.len()).sum();

    let mut svg = String::with_capacity(8192);
    let _ = writeln!(
        svg,
        "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 {total_w} {total_h}\" \
width=\"{total_w}\" height=\"{total_h}\" role=\"img\" aria-label=\"PostgreSQL Schema ERD\">"
    );
    let _ = writeln!(svg, "  <title>PostgreSQL Schema ERD</title>");
    let _ = writeln!(
        svg,
        "  <desc>{n_entities} entity table(s), {n_lookups} lookup type table(s), and {total_fks} foreign key(s).</desc>"
    );
    svg.push_str("  <defs>\n");
    let _ = writeln!(
        svg,
        "    <filter id=\"{id_prefix}-shadow\" x=\"-6%\" y=\"-6%\" width=\"112%\" height=\"116%\">\n      \
<feDropShadow dx=\"0\" dy=\"2\" stdDeviation=\"3.5\" flood-color=\"#0f172a\" flood-opacity=\"0.10\"/>\n    </filter>"
    );
    svg.push_str(
        r##"    <style>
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
        }
      }
      .bg { fill: var(--erd-bg); }
      .card-fill { fill: var(--erd-card); }
      .card-stroke { fill: none; stroke: var(--erd-stroke); stroke-width: 1.25; }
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
"##,
    );

    for card in &layouts {
        let _ = writeln!(
            svg,
            "    <clipPath id=\"{id_prefix}-clip-{}\"><rect x=\"{}\" y=\"{}\" width=\"{}\" height=\"{}\" rx=\"10\"/></clipPath>",
            card.idx, card.x, card.y, card.w, card.h
        );
    }
    svg.push_str("  </defs>\n");
    let _ = writeln!(
        svg,
        "  <rect class=\"bg\" x=\"0\" y=\"0\" width=\"{total_w}\" height=\"{total_h}\" rx=\"12\"/>"
    );

    if let Some(sy) = lookup_strip_top {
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
    for card in &layouts {
        let x = card.x;
        let y = card.y;
        let w = card.w;
        let h = card.h;

        let _ = writeln!(svg, "  <g filter=\"url(#{id_prefix}-shadow)\">");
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

        if !card.footers.is_empty() {
            let fy = y + HEADER_H + (card.table.columns.len() as i32) * ROW_H;
            let fh = h - (fy - y);
            let _ = writeln!(
                svg,
                "      <rect class=\"footer-bg\" x=\"{x}\" y=\"{fy}\" width=\"{w}\" height=\"{fh}\"/>"
            );
            let _ = writeln!(
                svg,
                "      <line class=\"footer-line\" x1=\"{x}\" y1=\"{fy}\" x2=\"{}\" y2=\"{fy}\"/>",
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

    // Draw entity-to-entity FK connectors with staggered channel tracks & fixed crow's foot!
    let mut fk_labels: Vec<FkLabel> = Vec::new();
    let mut channel_slot: HashMap<(i32, i32), i32> = HashMap::new();

    for child in &layouts {
        for fk in &child.table.foreign_keys {
            let Some(parent_glob) = resolve_fk_target(child.table, fk) else {
                continue;
            };
            if lookup_set.contains(&parent_glob) {
                continue; // Rendered cleanly as an inline column badge.
            }
            let Some(&parent_layout_idx) = glob_to_layout.get(&parent_glob) else {
                continue;
            };
            let parent = &layouts[parent_layout_idx];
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

            let (x1, x2, dir1, dir2, mid_x, lx, ly) = if parent.x + parent.w < child.x {
                // Standard LR edge: parent on left, child on right.
                let sx = child.x;
                let tx = parent.x + parent.w;
                let slot = channel_slot.entry((tx, sx)).or_insert(0);
                let offset = ((*slot % 5) - 2) * 14;
                *slot += 1;
                let mx = (sx + tx) / 2 + offset;
                (sx, tx, -1, 1, mx, mx, (y1 + y2) / 2)
            } else if child.x + child.w < parent.x {
                // Reverse edge: child on left, parent on right.
                let sx = child.x + child.w;
                let tx = parent.x;
                let slot = channel_slot.entry((sx, tx)).or_insert(0);
                let offset = ((*slot % 5) - 2) * 14;
                *slot += 1;
                let mx = (sx + tx) / 2 + offset;
                (sx, tx, 1, -1, mx, mx, (y1 + y2) / 2)
            } else {
                // Same-rank or self-referencing edge: loop cleanly on the right side.
                let sx = child.x + child.w;
                let tx = parent.x + parent.w;
                let slot = channel_slot.entry((sx, sx)).or_insert(0);
                let mx = sx.max(tx) + 46 + (*slot * 14);
                *slot += 1;
                (sx, tx, 1, 1, mx, mx, (y1 + y2) / 2)
            };

            // Anchor secondary composite FK columns with neat stub connectors.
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

            // Child end (x1, y1): fixed crow's foot flaring INTO the child card, or `|` for 1:1.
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

            // Parent end (x2, y2): mandatory "one" tick (`|`), or `|` + `○` if optional.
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

    // Draw crisp FK pill labels on top.
    for lbl in &fk_labels {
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

    // Compact legend bar at the bottom.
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

    svg.push_str("</svg>\n");
    svg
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

    #[test]
    fn generates_layered_theme_aware_svg_with_lookup_badges_and_fixed_crows_foot() {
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
            }],
            pk_order: vec![],
            unique_constraints: vec![],
            indexes: vec![],
            temporal_constraints: vec![],
            checks: vec![],
            partition_by: None,
            temp_mode: None,
        };

        let svg = to_svg_erd(&[species_type, users, posts]);
        assert!(svg.starts_with("<svg "));
        assert!(svg.ends_with("</svg>\n"));
        // Accessibility & theme tokens
        assert!(svg.contains("<title>PostgreSQL Schema ERD</title>"));
        assert!(svg.contains(
            "<desc>2 entity table(s), 1 lookup type table(s), and 2 foreign key(s).</desc>"
        ));
        assert!(svg.contains("prefers-color-scheme: dark"));
        // Namespaced clip/filter IDs
        assert!(svg.contains("-clip-0\""));
        assert!(svg.contains("-shadow\""));
        // Lookup badge rendered inline instead of spaghetti edge
        assert!(svg.contains("→ species_type"));
        assert!(svg.contains("Lookup Type Tables (*_type)"));
        // Real PG types, auto-FK index, cardinality label, optionality circle, legend
        assert!(svg.contains("NUMERIC(12, 2)"));
        assert!(svg.contains("idx_posts_author_id"));
        assert!(svg.contains("1:N · cascade"));
        assert!(svg.contains("class=\"fk-opt\""));
        assert!(svg.contains("Legend:"));
        // Determinism: identical call produces byte-identical SVG
        let svg2 = to_svg_erd(&[
            TableDef {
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
            },
            TableDef {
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
                }],
                unique_constraints: vec![],
                indexes: vec![],
                temporal_constraints: vec![],
                checks: vec![],
                partition_by: None,
                temp_mode: None,
            },
            TableDef {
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
                }],
                pk_order: vec![],
                unique_constraints: vec![],
                indexes: vec![],
                temporal_constraints: vec![],
                checks: vec![],
                partition_by: None,
                temp_mode: None,
            },
        ]);
        assert_eq!(svg, svg2);
    }

    #[test]
    fn empty_erd_has_accessible_role_and_title() {
        let svg = to_svg_erd(&[]);
        assert!(svg.contains("role=\"img\""));
        assert!(svg.contains("<title>Empty PostgreSQL Schema ERD</title>"));
    }
}
