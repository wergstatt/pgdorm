//! ERD excerpts: draw a few *focus* tables in full and their one-hop FK neighbours as
//! muted "ghost" cards (key columns only), so a tutorial step shows what is new and where
//! it attaches without redrawing the whole schema.

use std::collections::HashSet;

use crate::schema::TableDef;

use super::graph::is_lookup_table;

/// How a card is drawn.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(super) enum CardRole {
    Normal,
    Focus,
    Ghost,
}

/// Focus table names; empty means "draw everything normally".
pub(super) struct Emphasis {
    pub(super) focus: HashSet<String>,
}

impl Emphasis {
    pub(super) fn none() -> Self {
        Self {
            focus: HashSet::new(),
        }
    }

    pub(super) fn role(&self, table: &TableDef) -> CardRole {
        if self.focus.is_empty() {
            CardRole::Normal
        } else if self.focus.contains(&table.name) {
            CardRole::Focus
        } else {
            CardRole::Ghost
        }
    }
}

fn touches(a: &TableDef, b: &TableDef) -> bool {
    a.foreign_keys.iter().any(|fk| fk.ref_table == b.name)
        || b.foreign_keys.iter().any(|fk| fk.ref_table == a.name)
}

/// Trim a neighbour to its key columns and to the FKs that point into the focus set.
fn ghost_of(t: &TableDef, focus: &HashSet<String>) -> TableDef {
    let fks: Vec<_> = t
        .foreign_keys
        .iter()
        .filter(|fk| focus.contains(&fk.ref_table))
        .cloned()
        .collect();
    let keep = |name: &str| fks.iter().any(|fk| fk.columns.iter().any(|c| c == name));
    let columns = t
        .columns
        .iter()
        .filter(|c| c.primary_key || keep(&c.name))
        .cloned()
        .collect();
    TableDef {
        columns,
        foreign_keys: fks,
        unique_constraints: vec![],
        indexes: vec![],
        checks: vec![],
        temporal_constraints: vec![],
        ..t.clone()
    }
}

/// Select focus tables (in full) plus one-hop neighbours (as ghosts), preserving input order.
/// Lookup (`*_type`) neighbours stay whole: they render as badges and in the lookup strip.
pub(super) fn excerpt(tables: &[TableDef], focus: &HashSet<String>) -> Vec<TableDef> {
    let focus_tables: Vec<&TableDef> = tables.iter().filter(|t| focus.contains(&t.name)).collect();
    tables
        .iter()
        .filter_map(|t| {
            if focus.contains(&t.name) {
                Some(t.clone())
            } else if focus_tables.iter().any(|f| touches(f, t)) {
                Some(if is_lookup_table(t) {
                    t.clone()
                } else {
                    ghost_of(t, focus)
                })
            } else {
                None
            }
        })
        .collect()
}
