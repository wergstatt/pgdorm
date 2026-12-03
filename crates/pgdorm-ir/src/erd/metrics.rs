use std::collections::HashMap;

use crate::schema::TableDef;

use super::layout::CardLayout;
use super::style::{
    collect_footers, estimate_card_width, pk_split_index, FooterEntry, FOOTER_LINE_H, HEADER_H,
    LOOKUP_COLS, LOOKUP_STRIP_GAP, PAD, PK_DIVIDER_H, ROW_H,
};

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
        let w = estimate_card_width(t, &lookup_badges[i]);
        let f = collect_footers(t, w);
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
