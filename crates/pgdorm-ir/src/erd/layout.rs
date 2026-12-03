use std::collections::{HashMap, HashSet};

use crate::schema::TableDef;

use super::graph::{build_layered_graph, is_lookup_table, EntityEdge, LayerSlot, TableIndex};
use super::metrics::{compute_card_metrics, compute_col_y, place_lookup_strip, CardMetrics};
use super::style::{
    FooterEntry, BASE_GAP_X, BASE_GAP_Y, HEADER_H, H_LANE_STEP, LEGEND_H, MIN_CARD_W, PAD,
    PK_DIVIDER_H, ROW_H, TRACK_STEP,
};

#[derive(Clone, Copy, Debug)]
pub(super) struct GutterSpan {
    pub(super) left: i32,
    pub(super) right: i32,
}

pub(super) struct CardLayout<'a> {
    pub(super) idx: usize,
    pub(super) rank: usize,
    pub(super) table: &'a TableDef,
    pub(super) x: i32,
    pub(super) y: i32,
    pub(super) w: i32,
    pub(super) h: i32,
    pub(super) pk_divider_y: Option<i32>,
    pub(super) is_lookup: bool,
    pub(super) col_y: HashMap<&'a str, i32>,
    pub(super) lookup_badges: HashMap<&'a str, &'a str>,
    pub(super) footers: Vec<FooterEntry>,
}

pub(super) struct ErdLayout<'a> {
    pub(super) index: TableIndex<'a>,
    pub(super) lookup_set: HashSet<usize>,
    pub(super) layouts: Vec<CardLayout<'a>>,
    pub(super) glob_to_layout: HashMap<usize, usize>,
    pub(super) gutters: Vec<GutterSpan>,
    pub(super) dummy_y: HashMap<(usize, usize), i32>,
    pub(super) fk_edge_ids: HashMap<(usize, usize), usize>,
    pub(super) top_corridor_y: i32,
    pub(super) bottom_corridor_y: i32,
    pub(super) lookup_strip_top: Option<i32>,
    pub(super) content_w: i32,
    pub(super) total_w: i32,
    pub(super) legend_y: i32,
    pub(super) total_h: i32,
    pub(super) n_entities: usize,
    pub(super) n_lookups: usize,
    pub(super) total_fks: usize,
}

fn compute_gutter_widths(
    n_ranks: usize,
    ranks: &[usize],
    edges: &[EntityEdge],
    self_fk_counts: &[usize],
) -> Vec<i32> {
    let mut counts = vec![0usize; n_ranks + 1];
    for (loc, &sc) in self_fk_counts.iter().enumerate() {
        if sc > 0 && loc < ranks.len() {
            counts[ranks[loc] + 1] += sc;
        }
    }
    for e in edges {
        let (ru, rv) = (ranks[e.parent], ranks[e.child]);
        if ru == rv {
            counts[ru + 1] += 1;
        } else {
            let (lo, hi) = (ru.min(rv), ru.max(rv));
            for slot in counts.iter_mut().take(hi + 1).skip(lo + 1) {
                *slot += 1;
            }
        }
    }
    (0..=n_ranks)
        .map(|g| {
            let c = counts[g] as i32;
            if g == 0 {
                if c > 0 {
                    36 + c * TRACK_STEP
                } else {
                    16
                }
            } else if g == n_ranks {
                if c > 0 {
                    56 + c * TRACK_STEP
                } else {
                    16
                }
            } else {
                BASE_GAP_X.max(68 + c * TRACK_STEP)
            }
        })
        .collect()
}

fn slot_height(slot: LayerSlot, entity_indices: &[usize], heights: &[i32]) -> i32 {
    match slot {
        LayerSlot::Real(loc) => heights[entity_indices[loc]],
        LayerSlot::Dummy(_) => H_LANE_STEP,
    }
}

fn build_gutters_and_rank_x(
    layer_widths: &[i32],
    gutter_widths: &[i32],
) -> (Vec<GutterSpan>, Vec<i32>, i32) {
    let mut gutters = Vec::with_capacity(layer_widths.len() + 1);
    let mut rank_x = Vec::with_capacity(layer_widths.len());
    let mut cur_x = PAD;
    for (r, &lw) in layer_widths.iter().enumerate() {
        let gw = gutter_widths[r];
        gutters.push(GutterSpan {
            left: cur_x,
            right: cur_x + gw,
        });
        cur_x += gw;
        rank_x.push(cur_x);
        cur_x += lw;
    }
    if !layer_widths.is_empty() {
        let gw = gutter_widths[layer_widths.len()];
        gutters.push(GutterSpan {
            left: cur_x,
            right: cur_x + gw,
        });
        cur_x += gw;
    }
    (gutters, rank_x, (cur_x - PAD).max(0))
}

struct Placement<'a> {
    layouts: Vec<CardLayout<'a>>,
    glob_to_layout: HashMap<usize, usize>,
    gutters: Vec<GutterSpan>,
    dummy_y: HashMap<(usize, usize), i32>,
    top_corridor_y: i32,
    bottom_corridor_y: i32,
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
    layers: &[Vec<LayerSlot>],
    gutter_widths: &[i32],
    metrics: &mut CardMetrics<'a>,
) -> Placement<'a> {
    let layer_widths: Vec<i32> = layers
        .iter()
        .map(|layer| {
            layer
                .iter()
                .filter_map(|s| match *s {
                    LayerSlot::Real(loc) => Some(metrics.widths[entity_indices[loc]]),
                    LayerSlot::Dummy(_) => None,
                })
                .max()
                .unwrap_or(MIN_CARD_W)
        })
        .collect();
    let layer_heights: Vec<i32> = layers
        .iter()
        .map(|layer| {
            let sum: i32 = layer
                .iter()
                .map(|&s| slot_height(s, entity_indices, &metrics.heights))
                .sum();
            sum + ((layer.len() as i32) - 1).max(0) * BASE_GAP_Y
        })
        .collect();

    let (top_band, bottom_band) = (20, 20);
    let core_h = layer_heights.iter().copied().max().unwrap_or(0);
    let entity_area_h = top_band + core_h + bottom_band;
    let (gutters, rank_x, entity_area_w) = build_gutters_and_rank_x(&layer_widths, gutter_widths);

    let mut layouts = Vec::with_capacity(tables.len());
    let mut glob_to_layout = HashMap::with_capacity(tables.len());
    let mut dummy_y = HashMap::new();

    for (r, layer) in layers.iter().enumerate() {
        let mut cur_y = PAD + top_band + (core_h - layer_heights[r]) / 2;
        for &slot in layer {
            match slot {
                LayerSlot::Real(loc) => {
                    let glob = entity_indices[loc];
                    let t = &tables[glob];
                    let split = metrics.splits[glob];
                    let pk_div_y =
                        split.map(|s| cur_y + HEADER_H + (s as i32) * ROW_H + PK_DIVIDER_H / 2);
                    glob_to_layout.insert(glob, layouts.len());
                    layouts.push(CardLayout {
                        idx: glob,
                        rank: r,
                        table: t,
                        x: rank_x[r],
                        y: cur_y,
                        w: metrics.widths[glob],
                        h: metrics.heights[glob],
                        pk_divider_y: pk_div_y,
                        is_lookup: false,
                        col_y: compute_col_y(t, cur_y, split),
                        lookup_badges: std::mem::take(&mut metrics.lookup_badges[glob]),
                        footers: std::mem::take(&mut metrics.footers[glob]),
                    });
                    cur_y += metrics.heights[glob] + BASE_GAP_Y;
                }
                LayerSlot::Dummy(edge_id) => {
                    dummy_y.insert((edge_id, r), cur_y + H_LANE_STEP / 2);
                    cur_y += H_LANE_STEP + BASE_GAP_Y;
                }
            }
        }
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
        gutters,
        dummy_y,
        top_corridor_y: PAD + top_band / 2,
        bottom_corridor_y: PAD + top_band + core_h + bottom_band / 2,
        entity_area_w,
        entity_area_h,
        lookup_strip_top,
        lookup_area_w,
        lookup_area_h,
    }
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
    let mut entity_edges: Vec<EntityEdge> = Vec::new();
    let mut fk_edge_ids: HashMap<(usize, usize), usize> = HashMap::new();
    let mut self_fk_counts = vec![0usize; entity_indices.len()];

    for (child_glob, t) in tables.iter().enumerate() {
        for (fk_idx, fk) in t.foreign_keys.iter().enumerate() {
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
                if p_loc == c_loc {
                    self_fk_counts[c_loc] += 1;
                } else {
                    let edge_id = entity_edges.len();
                    entity_edges.push(EntityEdge {
                        id: edge_id,
                        parent: p_loc,
                        child: c_loc,
                    });
                    fk_edge_ids.insert((child_glob, fk_idx), edge_id);
                }
            }
        }
    }

    let mut metrics = compute_card_metrics(tables, all_lookup_badges);
    let lg = build_layered_graph(entity_indices.len(), &entity_edges, tables, &entity_indices);
    let gutter_widths =
        compute_gutter_widths(lg.layers.len(), &lg.ranks, &entity_edges, &self_fk_counts);
    let p = place_cards(
        tables,
        &entity_indices,
        &lookup_indices,
        &lg.layers,
        &gutter_widths,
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
        gutters: p.gutters,
        dummy_y: p.dummy_y,
        fk_edge_ids,
        top_corridor_y: p.top_corridor_y,
        bottom_corridor_y: p.bottom_corridor_y,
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
