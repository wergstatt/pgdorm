use std::collections::{HashMap, HashSet};

use pgdorm_ir::schema::{ForeignKeyDef, TableDef};

use super::style::is_pk_like_col;

type TableKey<'a> = (Option<&'a str>, &'a str);

pub(super) struct TableIndex<'a> {
    by_key: HashMap<TableKey<'a>, usize>,
    by_name: HashMap<&'a str, usize>,
}

impl<'a> TableIndex<'a> {
    pub(super) fn new(tables: &'a [TableDef]) -> Self {
        let mut by_key = HashMap::with_capacity(tables.len());
        let mut by_name = HashMap::with_capacity(tables.len());
        for (i, t) in tables.iter().enumerate() {
            by_key.insert((t.schema.as_deref(), t.name.as_str()), i);
            by_name.entry(t.name.as_str()).or_insert(i);
        }
        Self { by_key, by_name }
    }

    pub(super) fn resolve_fk_target(&self, t: &TableDef, fk: &ForeignKeyDef) -> Option<usize> {
        let schema = fk.ref_schema.as_deref().or(t.schema.as_deref());
        self.by_key
            .get(&(schema, fk.ref_table.as_str()))
            .or_else(|| self.by_key.get(&(None, fk.ref_table.as_str())))
            .or_else(|| self.by_name.get(fk.ref_table.as_str()))
            .copied()
    }
}

pub(super) fn is_lookup_table(t: &TableDef) -> bool {
    t.name.ends_with("_type") && t.foreign_keys.is_empty()
}

#[derive(Clone, Copy, Debug)]
pub(super) struct EntityEdge {
    pub(super) id: usize,
    pub(super) parent: usize,
    pub(super) child: usize,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum LayerSlot {
    Real(usize),
    Dummy(usize),
}

pub(super) struct LayeredGraph {
    pub(super) ranks: Vec<usize>,
    pub(super) layers: Vec<Vec<LayerSlot>>,
}

/// Assign longest-path left-to-right ranks, breaking cycles deterministically and tightening slack.
pub(super) fn assign_ranks(n: usize, edges: &[EntityEdge]) -> Vec<usize> {
    if n == 0 {
        return Vec::new();
    }
    let mut adj: Vec<Vec<usize>> = vec![Vec::new(); n];
    for e in edges {
        if e.parent != e.child && !adj[e.parent].contains(&e.child) {
            adj[e.parent].push(e.child);
        }
    }
    for list in &mut adj {
        list.sort_unstable();
    }

    let mut color = vec![0u8; n];
    let mut dag_edges: Vec<(usize, usize)> = Vec::new();
    fn dfs(u: usize, adj: &[Vec<usize>], color: &mut [u8], dag_edges: &mut Vec<(usize, usize)>) {
        color[u] = 1;
        for &v in &adj[u] {
            if color[v] == 1 {
                continue;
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

    tighten_slack_ranks(n, &dag_edges, &mut rank);
    normalize_ranks(&mut rank);
    rank
}

/// Pull nodes with more outgoing than incoming DAG edges rightward toward their nearest child.
fn tighten_slack_ranks(n: usize, dag_edges: &[(usize, usize)], rank: &mut [usize]) {
    let mut in_deg = vec![0usize; n];
    let mut out_children: Vec<Vec<usize>> = vec![Vec::new(); n];
    for &(u, v) in dag_edges {
        in_deg[v] += 1;
        out_children[u].push(v);
    }
    for _ in 0..n {
        let mut moved = false;
        for u in 0..n {
            if out_children[u].len() <= in_deg[u] || out_children[u].is_empty() {
                continue;
            }
            let min_child = out_children[u]
                .iter()
                .map(|&v| rank[v])
                .min()
                .unwrap_or(rank[u] + 1);
            if min_child > rank[u] + 1 {
                rank[u] = min_child - 1;
                moved = true;
            }
        }
        if !moved {
            break;
        }
    }
}

fn normalize_ranks(rank: &mut [usize]) {
    let Some(min_r) = rank.iter().copied().min() else {
        return;
    };
    if min_r > 0 {
        for r in rank.iter_mut() {
            *r -= min_r;
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum NodeKey<'a> {
    Real(&'a str, usize),
    Dummy(&'a str, &'a str, usize),
}

impl<'a> NodeKey<'a> {
    fn id(self) -> usize {
        match self {
            Self::Real(_, id) | Self::Dummy(_, _, id) => id,
        }
    }

    fn name_bytes(self) -> impl Iterator<Item = u8> + use<'a> {
        let (a, sep, b) = match self {
            Self::Real(name, _) => (name, "", ""),
            Self::Dummy(p, c, _) => (p, "~", c),
        };
        a.as_bytes()
            .iter()
            .copied()
            .chain(sep.as_bytes().iter().copied())
            .chain(b.as_bytes().iter().copied())
    }
}

impl Ord for NodeKey<'_> {
    fn cmp(&self, other: &Self) -> std::cmp::Ordering {
        self.name_bytes()
            .cmp(other.name_bytes())
            .then_with(|| self.id().cmp(&other.id()))
    }
}

impl PartialOrd for NodeKey<'_> {
    fn partial_cmp(&self, other: &Self) -> Option<std::cmp::Ordering> {
        Some(self.cmp(other))
    }
}

/// Expand multi-rank edges with dummy slots and minimize crossings via barycenter + adjacent swaps.
pub(super) fn build_layered_graph(
    n_entities: usize,
    edges: &[EntityEdge],
    tables: &[TableDef],
    entity_indices: &[usize],
) -> LayeredGraph {
    let ranks = assign_ranks(n_entities, edges);
    if n_entities == 0 {
        return LayeredGraph {
            ranks,
            layers: Vec::new(),
        };
    }
    let max_rank = ranks.iter().copied().max().unwrap_or(0);
    let mut node_ranks = ranks.clone();
    let mut node_slots: Vec<LayerSlot> = (0..n_entities).map(LayerSlot::Real).collect();
    let mut node_keys: Vec<NodeKey<'_>> = (0..n_entities)
        .map(|loc| NodeKey::Real(&tables[entity_indices[loc]].name, loc))
        .collect();
    let mut unit_edges: Vec<(usize, usize)> = Vec::new();

    for e in edges {
        if e.parent == e.child {
            continue;
        }
        let (ru, rv) = (ranks[e.parent], ranks[e.child]);
        let (left_node, right_node, r_min, r_max) = if ru <= rv {
            (e.parent, e.child, ru, rv)
        } else {
            (e.child, e.parent, rv, ru)
        };
        if r_max == r_min {
            continue;
        }
        let mut prev = left_node;
        for r in (r_min + 1)..r_max {
            let d_idx = node_slots.len();
            node_ranks.push(r);
            node_slots.push(LayerSlot::Dummy(e.id));
            node_keys.push(NodeKey::Dummy(
                &tables[entity_indices[e.parent]].name,
                &tables[entity_indices[e.child]].name,
                e.id,
            ));
            unit_edges.push((prev, d_idx));
            prev = d_idx;
        }
        unit_edges.push((prev, right_node));
    }

    let layers = minimize_crossings(
        node_slots.len(),
        max_rank,
        &node_ranks,
        &unit_edges,
        &node_keys,
        &node_slots,
    );
    LayeredGraph { ranks, layers }
}

fn minimize_crossings(
    n_nodes: usize,
    max_rank: usize,
    node_ranks: &[usize],
    unit_edges: &[(usize, usize)],
    node_keys: &[NodeKey<'_>],
    node_slots: &[LayerSlot],
) -> Vec<Vec<LayerSlot>> {
    let mut layers: Vec<Vec<usize>> = vec![Vec::new(); max_rank + 1];
    for (node, &r) in node_ranks.iter().enumerate() {
        layers[r].push(node);
    }
    for layer in &mut layers {
        layer.sort_by(|&a, &b| node_keys[a].cmp(&node_keys[b]));
    }

    let mut left_nb: Vec<Vec<usize>> = vec![Vec::new(); n_nodes];
    let mut right_nb: Vec<Vec<usize>> = vec![Vec::new(); n_nodes];
    for &(u, v) in unit_edges {
        right_nb[u].push(v);
        left_nb[v].push(u);
    }

    let mut pos = vec![0usize; n_nodes];
    for _sweep in 0..24 {
        for r in 0..layers.len() {
            update_positions(&layers[r], &mut pos);
            if r + 1 < layers.len() {
                sort_by_barycenter(&mut layers[r + 1], &left_nb, &pos, node_keys);
                adjacent_swap_pass(&mut layers[r + 1], &left_nb, &mut pos);
            }
        }
        for r in (0..layers.len()).rev() {
            update_positions(&layers[r], &mut pos);
            if r > 0 {
                sort_by_barycenter(&mut layers[r - 1], &right_nb, &pos, node_keys);
                adjacent_swap_pass(&mut layers[r - 1], &right_nb, &mut pos);
            }
        }
    }

    layers
        .into_iter()
        .map(|layer| layer.into_iter().map(|n| node_slots[n]).collect())
        .collect()
}

fn update_positions(layer: &[usize], pos: &mut [usize]) {
    for (idx, &node) in layer.iter().enumerate() {
        pos[node] = idx;
    }
}

fn sort_by_barycenter(
    layer: &mut [usize],
    neighbors: &[Vec<usize>],
    pos: &[usize],
    node_keys: &[NodeKey<'_>],
) {
    layer.sort_by(|&a, &b| {
        let ba = mean_pos(&neighbors[a], pos);
        let bb = mean_pos(&neighbors[b], pos);
        ba.total_cmp(&bb)
            .then_with(|| node_keys[a].cmp(&node_keys[b]))
    });
}

fn mean_pos(nbs: &[usize], pos: &[usize]) -> f64 {
    if nbs.is_empty() {
        f64::INFINITY
    } else {
        let sum: usize = nbs.iter().map(|&nb| pos[nb]).sum();
        (sum as f64) / (nbs.len() as f64)
    }
}

fn adjacent_swap_pass(layer: &mut [usize], neighbors: &[Vec<usize>], pos: &mut [usize]) {
    if layer.len() < 2 {
        return;
    }
    for i in 0..(layer.len() - 1) {
        let (u, v) = (layer[i], layer[i + 1]);
        let uv = pair_crossings(&neighbors[u], &neighbors[v], pos);
        let vu = pair_crossings(&neighbors[v], &neighbors[u], pos);
        if vu < uv {
            layer.swap(i, i + 1);
            pos[layer[i]] = i;
            pos[layer[i + 1]] = i + 1;
        }
    }
}

fn pair_crossings(upper_nbs: &[usize], lower_nbs: &[usize], pos: &[usize]) -> usize {
    let mut c = 0usize;
    for &nu in upper_nbs {
        for &nl in lower_nbs {
            if pos[nu] > pos[nl] {
                c += 1;
            }
        }
    }
    c
}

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

fn fk_points_to(
    index: &TableIndex<'_>,
    owner: &TableDef,
    fk: &ForeignKeyDef,
    target: usize,
) -> bool {
    index.resolve_fk_target(owner, fk) == Some(target)
}

fn touches_idx(index: &TableIndex<'_>, tables: &[TableDef], a_idx: usize, b_idx: usize) -> bool {
    let (a, b) = (&tables[a_idx], &tables[b_idx]);
    a.foreign_keys
        .iter()
        .any(|fk| fk_points_to(index, a, fk, b_idx))
        || b.foreign_keys
            .iter()
            .any(|fk| fk_points_to(index, b, fk, a_idx))
}

/// Trim a neighbour to its key columns, columns referenced by focus FKs, and FKs into focus.
fn ghost_of(
    index: &TableIndex<'_>,
    tables: &[TableDef],
    t_idx: usize,
    focus_set: &HashSet<usize>,
) -> TableDef {
    let t = &tables[t_idx];
    let fks: Vec<_> = t
        .foreign_keys
        .iter()
        .filter(|fk| {
            index
                .resolve_fk_target(t, fk)
                .is_some_and(|tgt| focus_set.contains(&tgt))
        })
        .cloned()
        .collect();
    let keep_fk_col = |name: &str| fks.iter().any(|fk| fk.columns.iter().any(|c| c == name));
    let keep_ref_col = |name: &str| {
        focus_set.iter().any(|&fi| {
            let f = &tables[fi];
            f.foreign_keys.iter().any(|fk| {
                fk_points_to(index, f, fk, t_idx) && fk.ref_columns.iter().any(|c| c == name)
            })
        })
    };
    let columns = t
        .columns
        .iter()
        .filter(|c| is_pk_like_col(t, c) || keep_fk_col(&c.name) || keep_ref_col(&c.name))
        .cloned()
        .collect();
    TableDef {
        columns,
        foreign_keys: fks,
        unique_constraints: vec![],
        indexes: vec![],
        checks: vec![],
        temporal_constraints: vec![],
        excludes: vec![],
        ..t.clone()
    }
}

/// Select focus tables (in full) plus one-hop neighbours (as ghosts), preserving input order.
/// Lookup (`*_type`) neighbours stay whole: they render as badges and in the lookup strip.
pub(super) fn excerpt(tables: &[TableDef], focus: &HashSet<String>) -> Vec<TableDef> {
    let index = TableIndex::new(tables);
    let focus_set: HashSet<usize> = tables
        .iter()
        .enumerate()
        .filter(|(_, t)| focus.contains(&t.name))
        .map(|(i, _)| i)
        .collect();
    tables
        .iter()
        .enumerate()
        .filter_map(|(i, t)| {
            if focus_set.contains(&i) {
                Some(t.clone())
            } else if focus_set
                .iter()
                .any(|&fi| touches_idx(&index, tables, fi, i))
            {
                Some(if is_lookup_table(t) {
                    t.clone()
                } else {
                    ghost_of(&index, tables, i, &focus_set)
                })
            } else {
                None
            }
        })
        .collect()
}
