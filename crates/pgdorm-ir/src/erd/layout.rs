use std::collections::{HashMap, HashSet};

use crate::schema::TableDef;

use super::graph::{assign_ranks, is_lookup_table, order_layers, TableIndex};
use super::style::{
    collect_footers, estimate_card_width, FOOTER_LINE_H, GAP_X, GAP_Y, HEADER_H, LEGEND_H,
    LOOKUP_COLS, LOOKUP_STRIP_GAP, MIN_CARD_W, PAD, ROW_H,
};

pub(super) struct CardLayout<'a> {
    pub(super) idx: usize,
    pub(super) table: &'a TableDef,
    pub(super) x: i32,
    pub(super) y: i32,
    pub(super) w: i32,
    pub(super) h: i32,
    pub(super) is_lookup: bool,
    pub(super) col_y: HashMap<&'a str, i32>,
    pub(super) lookup_badges: HashMap<&'a str, &'a str>,
    pub(super) footers: Vec<String>,
}

pub(super) struct ErdLayout<'a> {
    pub(super) index: TableIndex<'a>,
    pub(super) lookup_set: HashSet<usize>,
    pub(super) layouts: Vec<CardLayout<'a>>,
    pub(super) glob_to_layout: HashMap<usize, usize>,
    pub(super) lookup_strip_top: Option<i32>,
    pub(super) content_w: i32,
    pub(super) total_w: i32,
    pub(super) legend_y: i32,
    pub(super) total_h: i32,
    pub(super) n_entities: usize,
    pub(super) n_lookups: usize,
    pub(super) total_fks: usize,
}

fn compute_col_y(t: &TableDef, card_y: i32) -> HashMap<&str, i32> {
    t.columns
        .iter()
        .enumerate()
        .map(|(ci, c)| {
            (
                c.name.as_str(),
                card_y + HEADER_H + (ci as i32) * ROW_H + ROW_H / 2,
            )
        })
        .collect()
}

struct CardMetrics<'a> {
    widths: Vec<i32>,
    heights: Vec<i32>,
    footers: Vec<Vec<String>>,
    lookup_badges: Vec<HashMap<&'a str, &'a str>>,
}

fn compute_card_metrics<'a>(
    tables: &'a [TableDef],
    lookup_badges: Vec<HashMap<&'a str, &'a str>>,
) -> CardMetrics<'a> {
    let mut widths = Vec::with_capacity(tables.len());
    let mut heights = Vec::with_capacity(tables.len());
    let mut footers = Vec::with_capacity(tables.len());
    for (i, t) in tables.iter().enumerate() {
        let f = collect_footers(t);
        let footer_h = if f.is_empty() {
            0
        } else {
            14 + (f.len() as i32) * FOOTER_LINE_H
        };
        widths.push(estimate_card_width(t, &f, &lookup_badges[i]));
        heights.push(HEADER_H + (t.columns.len() as i32) * ROW_H + footer_h);
        footers.push(f);
    }
    CardMetrics {
        widths,
        heights,
        footers,
        lookup_badges,
    }
}

struct Placement<'a> {
    layouts: Vec<CardLayout<'a>>,
    glob_to_layout: HashMap<usize, usize>,
    entity_area_w: i32,
    entity_area_h: i32,
    lookup_strip_top: Option<i32>,
    lookup_area_w: i32,
    lookup_area_h: i32,
}

fn place_cards<'a>(
    tables: &'a [TableDef],
    entity_indices: &[usize],
    lookup_indices: &[usize],
    layers: &[Vec<usize>],
    metrics: &mut CardMetrics<'a>,
) -> Placement<'a> {
    let layer_widths: Vec<i32> = layers
        .iter()
        .map(|layer| {
            layer
                .iter()
                .map(|&loc| metrics.widths[entity_indices[loc]])
                .max()
                .unwrap_or(MIN_CARD_W)
        })
        .collect();
    let layer_heights: Vec<i32> = layers
        .iter()
        .map(|layer| {
            let sum: i32 = layer
                .iter()
                .map(|&loc| metrics.heights[entity_indices[loc]])
                .sum();
            sum + ((layer.len() as i32) - 1).max(0) * GAP_Y
        })
        .collect();

    let entity_area_h = layer_heights.iter().copied().max().unwrap_or(0);
    let entity_area_w =
        layer_widths.iter().sum::<i32>() + ((layer_widths.len() as i32) - 1).max(0) * GAP_X;

    let mut layouts = Vec::with_capacity(tables.len());
    let mut glob_to_layout = HashMap::with_capacity(tables.len());

    let mut cur_x = PAD;
    for (r, layer) in layers.iter().enumerate() {
        let mut cur_y = PAD + (entity_area_h - layer_heights[r]) / 2;
        for &loc in layer {
            let glob = entity_indices[loc];
            let t = &tables[glob];
            glob_to_layout.insert(glob, layouts.len());
            layouts.push(CardLayout {
                idx: glob,
                table: t,
                x: cur_x,
                y: cur_y,
                w: metrics.widths[glob],
                h: metrics.heights[glob],
                is_lookup: false,
                col_y: compute_col_y(t, cur_y),
                lookup_badges: std::mem::take(&mut metrics.lookup_badges[glob]),
                footers: std::mem::take(&mut metrics.footers[glob]),
            });
            cur_y += metrics.heights[glob] + GAP_Y;
        }
        cur_x += layer_widths[r] + GAP_X;
    }

    let (lookup_strip_top, lookup_area_w, lookup_area_h) = place_lookup_strip(
        tables,
        lookup_indices,
        entity_area_h,
        metrics,
        &mut layouts,
        &mut glob_to_layout,
    );

    Placement {
        layouts,
        glob_to_layout,
        entity_area_w,
        entity_area_h,
        lookup_strip_top,
        lookup_area_w,
        lookup_area_h,
    }
}

fn place_lookup_strip<'a>(
    tables: &'a [TableDef],
    lookup_indices: &[usize],
    entity_area_h: i32,
    metrics: &mut CardMetrics<'a>,
    layouts: &mut Vec<CardLayout<'a>>,
    glob_to_layout: &mut HashMap<usize, usize>,
) -> (Option<i32>, i32, i32) {
    if lookup_indices.is_empty() {
        return (None, 0, 0);
    }
    let strip_y = PAD + entity_area_h + LOOKUP_STRIP_GAP;
    let n_cols = lookup_indices.len().min(LOOKUP_COLS);
    let mut col_w = vec![0i32; n_cols];
    for (i, &glob) in lookup_indices.iter().enumerate() {
        let c = i % LOOKUP_COLS;
        col_w[c] = col_w[c].max(metrics.widths[glob]);
    }
    let mut col_x = Vec::with_capacity(n_cols);
    let mut lx = PAD;
    for &cw in &col_w {
        col_x.push(lx);
        lx += cw + 32;
    }
    let lookup_area_w = col_w.iter().sum::<i32>() + ((n_cols as i32) - 1).max(0) * 32;

    let mut cur_y = strip_y + 28;
    for chunk in lookup_indices.chunks(LOOKUP_COLS) {
        let row_h = chunk
            .iter()
            .map(|&glob| metrics.heights[glob])
            .max()
            .unwrap_or(HEADER_H);
        for (ci, &glob) in chunk.iter().enumerate() {
            let t = &tables[glob];
            let (x, y) = (col_x[ci], cur_y);
            glob_to_layout.insert(glob, layouts.len());
            layouts.push(CardLayout {
                idx: glob,
                table: t,
                x,
                y,
                w: metrics.widths[glob],
                h: metrics.heights[glob],
                is_lookup: true,
                col_y: compute_col_y(t, y),
                lookup_badges: std::mem::take(&mut metrics.lookup_badges[glob]),
                footers: std::mem::take(&mut metrics.footers[glob]),
            });
        }
        cur_y += row_h + 24;
    }
    (Some(strip_y), lookup_area_w, cur_y - strip_y - 24)
}

pub(super) fn build_layout(tables: &[TableDef]) -> ErdLayout<'_> {
    let index = TableIndex::new(tables);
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

    let mut all_lookup_badges: Vec<HashMap<&str, &str>> = vec![HashMap::new(); tables.len()];
    let mut entity_edges: Vec<(usize, usize)> = Vec::new();
    for (child_glob, t) in tables.iter().enumerate() {
        for fk in &t.foreign_keys {
            let Some(parent_glob) = index.resolve_fk_target(t, fk) else {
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

    let mut metrics = compute_card_metrics(tables, all_lookup_badges);
    let ranks = assign_ranks(&entity_indices, &entity_edges);
    let layers = order_layers(
        entity_indices.len(),
        &ranks,
        &entity_edges,
        tables,
        &entity_indices,
    );
    let p = place_cards(
        tables,
        &entity_indices,
        &lookup_indices,
        &layers,
        &mut metrics,
    );

    let content_w = p.entity_area_w.max(p.lookup_area_w).max(620);
    let total_w = PAD * 2 + content_w;
    let body_bottom = p
        .lookup_strip_top
        .map_or(PAD + p.entity_area_h, |sy| sy + p.lookup_area_h);
    let legend_y = body_bottom + 24;
    let total_h = legend_y + LEGEND_H + PAD / 2;

    ErdLayout {
        index,
        lookup_set,
        layouts: p.layouts,
        glob_to_layout: p.glob_to_layout,
        lookup_strip_top: p.lookup_strip_top,
        content_w,
        total_w,
        legend_y,
        total_h,
        n_entities: entity_indices.len(),
        n_lookups: lookup_indices.len(),
        total_fks: tables.iter().map(|t| t.foreign_keys.len()).sum(),
    }
}
