use std::collections::{HashMap, HashSet};

use pgdorm_ir::schema::TableDef;

use super::cards::{legend_height, wrap_legend_lines};
use super::graph::{build_layered_graph, is_lookup_table, EntityEdge, LayerSlot, TableIndex};
use super::style::{
    collect_raw_footers, estimate_card_width, finalize_footers, pk_split_index, FooterEntry,
    BASE_GAP_X, BASE_GAP_Y, FOOTER_LINE_H, HEADER_H, H_LANE_STEP, LOOKUP_COLS, LOOKUP_STRIP_GAP,
    MIN_CARD_W, PAD, PK_DIVIDER_H, ROW_H, TRACK_STEP,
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

#[derive(Clone, Copy, Debug)]
pub(super) struct ResolvedFk {
    pub(super) child_glob: usize,
    pub(super) fk_idx: usize,
    pub(super) parent_glob: usize,
    pub(super) edge_id: Option<usize>,
}

pub(super) struct ErdLayout<'a> {
    pub(super) layouts: Vec<CardLayout<'a>>,
    pub(super) glob_to_layout: HashMap<usize, usize>,
    pub(super) gutters: Vec<GutterSpan>,
    pub(super) dummy_y: HashMap<(usize, usize), i32>,
    pub(super) resolved_fks: Vec<ResolvedFk>,
    pub(super) top_corridor_y: i32,
    pub(super) bottom_corridor_y: i32,
    pub(super) lookup_strip_top: Option<i32>,
    pub(super) content_w: i32,
    pub(super) total_w: i32,
    pub(super) legend_y: i32,
    pub(super) legend_h: i32,
    pub(super) legend_lines: Vec<String>,
    pub(super) total_h: i32,
    pub(super) n_entities: usize,
    pub(super) n_lookups: usize,
    pub(super) total_fks: usize,
}

pub(super) fn count_gutter_spans(
    n_gutters: usize,
    rank_pairs: impl IntoIterator<Item = (usize, usize)>,
) -> Vec<usize> {
    let mut counts = vec![0usize; n_gutters];
    for (r1, r2) in rank_pairs {
        if r1 == r2 {
            if let Some(slot) = counts.get_mut(r1 + 1) {
                *slot += 1;
            }
        } else {
            let (lo, hi) = (r1.min(r2), r1.max(r2));
            for slot in counts.iter_mut().take(hi + 1).skip(lo + 1) {
                *slot += 1;
            }
        }
    }
    counts
}

fn compute_gutter_widths(
    n_ranks: usize,
    ranks: &[usize],
    edges: &[EntityEdge],
    self_fk_counts: &[usize],
) -> Vec<i32> {
    let mut counts = count_gutter_spans(
        n_ranks + 1,
        edges.iter().map(|e| (ranks[e.parent], ranks[e.child])),
    );
    for (loc, &sc) in self_fk_counts.iter().enumerate() {
        if sc > 0 && loc < ranks.len() {
            counts[ranks[loc] + 1] += sc;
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

struct FkGraph<'a> {
    lookup_badges: Vec<HashMap<&'a str, &'a str>>,
    entity_edges: Vec<EntityEdge>,
    resolved_fks: Vec<ResolvedFk>,
    self_fk_counts: Vec<usize>,
}

fn collect_fk_graph<'a>(
    tables: &'a [TableDef],
    index: &TableIndex<'a>,
    lookup_set: &HashSet<usize>,
    entity_indices: &[usize],
) -> FkGraph<'a> {
    let entity_local: HashMap<usize, usize> = entity_indices
        .iter()
        .enumerate()
        .map(|(loc, &glob)| (glob, loc))
        .collect();
    let mut lookup_badges: Vec<HashMap<&str, &str>> = vec![HashMap::new(); tables.len()];
    let mut entity_edges = Vec::new();
    let mut resolved_fks = Vec::new();
    let mut self_fk_counts = vec![0usize; entity_indices.len()];

    for (child_glob, t) in tables.iter().enumerate() {
        for (fk_idx, fk) in t.foreign_keys.iter().enumerate() {
            let Some(parent_glob) = index.resolve_fk_target(t, fk) else {
                continue;
            };
            if lookup_set.contains(&parent_glob) {
                for col in &fk.columns {
                    lookup_badges[child_glob]
                        .insert(col.as_str(), tables[parent_glob].name.as_str());
                }
            } else if let (Some(&p_loc), Some(&c_loc)) = (
                entity_local.get(&parent_glob),
                entity_local.get(&child_glob),
            ) {
                let edge_id = if p_loc == c_loc {
                    self_fk_counts[c_loc] += 1;
                    None
                } else {
                    let eid = entity_edges.len();
                    entity_edges.push(EntityEdge {
                        id: eid,
                        parent: p_loc,
                        child: c_loc,
                    });
                    Some(eid)
                };
                resolved_fks.push(ResolvedFk {
                    child_glob,
                    fk_idx,
                    parent_glob,
                    edge_id,
                });
            }
        }
    }
    FkGraph {
        lookup_badges,
        entity_edges,
        resolved_fks,
        self_fk_counts,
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
    let fk_graph = collect_fk_graph(tables, &index, &lookup_set, &entity_indices);

    let mut metrics = compute_card_metrics(tables, fk_graph.lookup_badges);
    let lg = build_layered_graph(
        entity_indices.len(),
        &fk_graph.entity_edges,
        tables,
        &entity_indices,
    );
    let gutter_widths = compute_gutter_widths(
        lg.layers.len(),
        &lg.ranks,
        &fk_graph.entity_edges,
        &fk_graph.self_fk_counts,
    );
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
    let legend_lines = wrap_legend_lines(content_w);
    let legend_h = legend_height(legend_lines.len());
    let total_h = legend_y + legend_h + PAD / 2;

    ErdLayout {
        layouts: p.layouts,
        glob_to_layout: p.glob_to_layout,
        gutters: p.gutters,
        dummy_y: p.dummy_y,
        resolved_fks: fk_graph.resolved_fks,
        top_corridor_y: p.top_corridor_y,
        bottom_corridor_y: p.bottom_corridor_y,
        lookup_strip_top: p.lookup_strip_top,
        content_w,
        total_w,
        legend_y,
        legend_h,
        legend_lines,
        total_h,
        n_entities: entity_indices.len(),
        n_lookups: lookup_indices.len(),
        total_fks: tables.iter().map(|t| t.foreign_keys.len()).sum(),
    }
}

pub(super) struct CardMetrics<'a> {
    pub(super) widths: Vec<i32>,
    pub(super) heights: Vec<i32>,
    pub(super) splits: Vec<Option<usize>>,
    pub(super) footers: Vec<Vec<FooterEntry>>,
    pub(super) lookup_badges: Vec<HashMap<&'a str, &'a str>>,
}

pub(super) fn compute_col_y(t: &TableDef, card_y: i32, split: Option<usize>) -> HashMap<&str, i32> {
    t.columns
        .iter()
        .enumerate()
        .map(|(ci, c)| {
            let extra = if split.is_some_and(|s| ci >= s) {
                PK_DIVIDER_H
            } else {
                0
            };
            (
                c.name.as_str(),
                card_y + HEADER_H + (ci as i32) * ROW_H + extra + ROW_H / 2,
            )
        })
        .collect()
}

pub(super) fn compute_card_metrics<'a>(
    tables: &'a [TableDef],
    lookup_badges: Vec<HashMap<&'a str, &'a str>>,
) -> CardMetrics<'a> {
    let mut widths = Vec::with_capacity(tables.len());
    let mut heights = Vec::with_capacity(tables.len());
    let mut splits = Vec::with_capacity(tables.len());
    let mut footers = Vec::with_capacity(tables.len());
    for (i, t) in tables.iter().enumerate() {
        let raw_footers = collect_raw_footers(t);
        let w = estimate_card_width(t, &lookup_badges[i], &raw_footers);
        let f = finalize_footers(raw_footers, w);
        let split = pk_split_index(t);
        let div_h = if split.is_some() { PK_DIVIDER_H } else { 0 };
        let footer_h = if f.is_empty() {
            0
        } else {
            12 + (f.len() as i32) * FOOTER_LINE_H
        };
        widths.push(w);
        heights.push(HEADER_H + (t.columns.len() as i32) * ROW_H + div_h + footer_h);
        splits.push(split);
        footers.push(f);
    }
    CardMetrics {
        widths,
        heights,
        splits,
        footers,
        lookup_badges,
    }
}

pub(super) fn place_lookup_strip<'a>(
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
        lx += cw + 28;
    }
    let lookup_area_w = col_w.iter().sum::<i32>() + ((n_cols as i32) - 1).max(0) * 28;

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
            let split = metrics.splits[glob];
            let pk_div_y = split.map(|s| y + HEADER_H + (s as i32) * ROW_H + PK_DIVIDER_H / 2);
            glob_to_layout.insert(glob, layouts.len());
            layouts.push(CardLayout {
                idx: glob,
                rank: 0,
                table: t,
                x,
                y,
                w: metrics.widths[glob],
                h: metrics.heights[glob],
                pk_divider_y: pk_div_y,
                is_lookup: true,
                col_y: compute_col_y(t, y, split),
                lookup_badges: std::mem::take(&mut metrics.lookup_badges[glob]),
                footers: std::mem::take(&mut metrics.footers[glob]),
            });
        }
        cur_y += row_h + 22;
    }
    (Some(strip_y), lookup_area_w, cur_y - strip_y - 22)
}
