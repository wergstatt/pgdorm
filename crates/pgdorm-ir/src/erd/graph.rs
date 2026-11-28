use std::collections::HashMap;

use crate::schema::{ForeignKeyDef, TableDef};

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

/// Assign longest-path left-to-right ranks for `entity_indices`, breaking cycles greedily.
pub(super) fn assign_ranks(entity_indices: &[usize], edges: &[(usize, usize)]) -> Vec<usize> {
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
    rank
}

/// Order nodes inside each rank using 16 deterministic barycenter sweeps to minimize crossings.
pub(super) fn order_layers(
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
        for r in 0..layers.len() {
            for (idx, &node) in layers[r].iter().enumerate() {
                pos[node] = idx;
            }
            if r + 1 < layers.len() {
                layers[r + 1].sort_by(|&a, &b| {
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
        for r in (0..layers.len()).rev() {
            for (idx, &node) in layers[r].iter().enumerate() {
                pos[node] = idx;
            }
            if r > 0 {
                layers[r - 1].sort_by(|&a, &b| {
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
