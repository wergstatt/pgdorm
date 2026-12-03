use std::collections::HashMap;

use crate::schema::{ForeignKeyDef, ReferentialAction, TableDef};

use super::layout::{CardLayout, ErdLayout};
use super::style::HEADER_H;

pub(super) struct PendingFk<'a> {
    pub(super) fk_idx: usize,
    pub(super) fk: &'a ForeignKeyDef,
    pub(super) child_idx: usize,
    pub(super) parent_idx: usize,
    pub(super) dir_p: i32,
    pub(super) dir_c: i32,
    pub(super) parent_col: &'a str,
    pub(super) child_col: &'a str,
    pub(super) raw_py: i32,
    pub(super) raw_cy: i32,
    pub(super) py: i32,
    pub(super) cy: i32,
}

pub(super) fn collect_pending_fks<'a>(layout: &'a ErdLayout<'a>) -> Vec<PendingFk<'a>> {
    let mut pending = Vec::new();
    for (child_idx, child) in layout.layouts.iter().enumerate() {
        for (fk_idx, fk) in child.table.foreign_keys.iter().enumerate() {
            let Some(parent_glob) = layout.index.resolve_fk_target(child.table, fk) else {
                continue;
            };
            if layout.lookup_set.contains(&parent_glob) {
                continue;
            }
            let Some(&parent_idx) = layout.glob_to_layout.get(&parent_glob) else {
                continue;
            };
            let parent = &layout.layouts[parent_idx];
            let (dir_p, dir_c) = if parent.rank < child.rank {
                (1, -1)
            } else if parent.rank > child.rank {
                (-1, 1)
            } else {
                (1, 1)
            };
            let child_col = fk.columns.first().map_or("", String::as_str);
            let parent_col = fk.ref_columns.first().map_or("", String::as_str);
            let raw_cy = *child.col_y.get(child_col).unwrap_or(&(child.y + HEADER_H));
            let raw_py = *parent
                .col_y
                .get(parent_col)
                .unwrap_or(&(parent.y + HEADER_H));
            pending.push(PendingFk {
                fk_idx,
                fk,
                child_idx,
                parent_idx,
                dir_p,
                dir_c,
                parent_col,
                child_col,
                raw_py,
                raw_cy,
                py: raw_py,
                cy: raw_cy,
            });
        }
    }
    pending.sort_by_key(|p| {
        let dy = p.raw_cy - p.raw_py;
        let nest_key = if dy <= 0 {
            (0, p.raw_cy)
        } else {
            (1, -p.raw_cy)
        };
        (
            layout.layouts[p.parent_idx].rank,
            nest_key,
            p.raw_py,
            p.child_idx,
            p.fk_idx,
        )
    });
    pending
}

type PortGroupKey<'a> = (usize, i32, &'a str);
type PortAttachment = (usize, bool, i32, i32);

pub(super) fn fan_column_ports<'a>(layout: &ErdLayout<'a>, pending: &mut [PendingFk<'a>]) {
    let mut groups: HashMap<PortGroupKey<'a>, Vec<PortAttachment>> = HashMap::new();
    for (ei, p) in pending.iter().enumerate() {
        let child = &layout.layouts[p.child_idx];
        let parent = &layout.layouts[p.parent_idx];
        groups
            .entry((p.parent_idx, p.dir_p, p.parent_col))
            .or_default()
            .push((ei, true, p.raw_cy, child.x));
        groups
            .entry((p.child_idx, p.dir_c, p.child_col))
            .or_default()
            .push((ei, false, p.raw_py, parent.x));
    }
    for items in groups.values_mut() {
        if items.len() <= 1 {
            continue;
        }
        items.sort_by_key(|&(ei, is_p, opp_y, opp_x)| (opp_y, opp_x, ei, !is_p));
        let k = items.len() as i32;
        let span = ((k - 1) * 4).min(14);
        for (slot, &(ei, is_parent, _, _)) in items.iter().enumerate() {
            let offset = -span / 2 + (slot as i32) * span / (k - 1);
            if is_parent {
                pending[ei].py = pending[ei].raw_py + offset;
            } else {
                pending[ei].cy = pending[ei].raw_cy + offset;
            }
        }
    }
}

pub(super) fn extra_col_ys(card: &CardLayout<'_>, cols: &[String]) -> Vec<i32> {
    cols.iter()
        .skip(1)
        .filter_map(|c| card.col_y.get(c.as_str()).copied())
        .collect()
}

pub(super) fn action_chip(act: &ReferentialAction) -> Option<&'static str> {
    match act {
        ReferentialAction::NoAction => None,
        ReferentialAction::Cascade => Some("CASCADE"),
        ReferentialAction::Restrict => Some("RESTRICT"),
        ReferentialAction::SetNull(_) => Some("SET NULL"),
        ReferentialAction::SetDefault => Some("SET DEFAULT"),
    }
}

pub(super) fn format_tooltip(
    child: &TableDef,
    parent: &TableDef,
    fk: &ForeignKeyDef,
    is_1_to_1: bool,
    is_nullable: bool,
) -> String {
    let card = if is_1_to_1 { "1:1" } else { "1:N" };
    let null_str = if is_nullable { ", nullable" } else { "" };
    let del_str = fk
        .on_delete
        .as_ref()
        .map_or_else(String::new, |a| format!(", ON DELETE {}", a.to_sql()));
    format!(
        "{}.{} → {}.{} ({card}{null_str}{del_str})",
        child.name,
        fk.columns.join(", "),
        parent.name,
        fk.ref_columns.join(", ")
    )
}

pub(super) fn is_one_to_one_fk(table: &TableDef, fk: &ForeignKeyDef) -> bool {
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
