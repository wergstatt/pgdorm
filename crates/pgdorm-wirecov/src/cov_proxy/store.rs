//! Thread-safe SQL coverage store and telemetry counters for `WireCoverageProxy`.

use std::collections::HashMap;
use std::sync::atomic::{AtomicU64, Ordering};

use parking_lot::RwLock;
use pgdorm_compiler::{ProbeTiming, SqlBranchSpec};

/// Live counters exposed by `WireCoverageProxy::stats()`.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct ProxyStats {
    pub connections_accepted: u64,
    pub connections_active: u64,
    pub queries_observed: u64,
    pub queries_probed: u64,
    pub queries_skipped: u64,
    pub ddl_statements_seen: u64,
    pub ddl_refreshes: u64,
    pub copy_out_unwrapped: u64,
    pub copy_in_passthrough: u64,
    pub excluded_catalog_queries: u64,
    pub probe_errors: u64,
}

/// Immutable per-shape coverage snapshot returned by `WireCoverageProxy::snapshot()`.
#[derive(Debug, Clone)]
pub struct ProxyQuerySnapshot {
    pub shape_hash: u64,
    pub sql: String,
    pub op_tag: Option<String>,
    pub branches: Vec<SqlBranchSpec>,
    pub hit_counts: Vec<u64>,
    pub executions: u64,
    pub unprobeable_reason: Option<String>,
    pub probe_errors: Vec<String>,
    pub probe_sql: Option<String>,
    pub probe_timing: Option<ProbeTiming>,
    pub sample_raw_sql: Option<String>,
}

struct StoredQuery {
    shape_hash: u64,
    sql: String,
    op_tag: Option<String>,
    branches: Vec<SqlBranchSpec>,
    hit_counts: Vec<u64>,
    executions: u64,
    unprobeable_reason: Option<String>,
    probe_errors: Vec<String>,
    probe_sql: Option<String>,
    probe_timing: Option<ProbeTiming>,
    sample_raw_sql: Option<String>,
}

impl StoredQuery {
    fn to_snapshot(&self) -> ProxyQuerySnapshot {
        ProxyQuerySnapshot {
            shape_hash: self.shape_hash,
            sql: self.sql.clone(),
            op_tag: self.op_tag.clone(),
            branches: self.branches.clone(),
            hit_counts: self.hit_counts.clone(),
            executions: self.executions,
            unprobeable_reason: self.unprobeable_reason.clone(),
            probe_errors: self.probe_errors.clone(),
            probe_sql: self.probe_sql.clone(),
            probe_timing: self.probe_timing,
            sample_raw_sql: self.sample_raw_sql.clone(),
        }
    }
}

/// Input metadata for recording a probed or branchless query execution.
pub(crate) struct ProbedRecord<'a> {
    pub(crate) shape_hash: u64,
    pub(crate) sql: &'a str,
    pub(crate) op_tag: Option<&'a str>,
    pub(crate) branches: &'a [SqlBranchSpec],
    pub(crate) hits: &'a [bool],
    pub(crate) probe_error: Option<&'a str>,
    pub(crate) probe_sql: Option<&'a str>,
    pub(crate) probe_timing: Option<ProbeTiming>,
    pub(crate) raw_sql: &'a str,
}

/// Input metadata for recording an unprobeable query shape.
pub(crate) struct UnprobeableRecord<'a> {
    pub(crate) shape_hash: u64,
    pub(crate) sql: &'a str,
    pub(crate) op_tag: Option<&'a str>,
    pub(crate) reason: &'a str,
    pub(crate) raw_sql: &'a str,
}

pub(crate) struct CoverageStore {
    entries: RwLock<HashMap<u64, StoredQuery>>,
    connections_accepted: AtomicU64,
    connections_active: AtomicU64,
    queries_observed: AtomicU64,
    queries_probed: AtomicU64,
    queries_skipped: AtomicU64,
    ddl_statements_seen: AtomicU64,
    ddl_refreshes: AtomicU64,
    copy_out_unwrapped: AtomicU64,
    copy_in_passthrough: AtomicU64,
    excluded_catalog_queries: AtomicU64,
    probe_errors: AtomicU64,
}

impl CoverageStore {
    pub(crate) fn new() -> Self {
        Self {
            entries: RwLock::new(HashMap::new()),
            connections_accepted: AtomicU64::new(0),
            connections_active: AtomicU64::new(0),
            queries_observed: AtomicU64::new(0),
            queries_probed: AtomicU64::new(0),
            queries_skipped: AtomicU64::new(0),
            ddl_statements_seen: AtomicU64::new(0),
            ddl_refreshes: AtomicU64::new(0),
            copy_out_unwrapped: AtomicU64::new(0),
            copy_in_passthrough: AtomicU64::new(0),
            excluded_catalog_queries: AtomicU64::new(0),
            probe_errors: AtomicU64::new(0),
        }
    }

    pub(crate) fn on_conn_open(&self) {
        self.connections_accepted.fetch_add(1, Ordering::Relaxed);
        self.connections_active.fetch_add(1, Ordering::Relaxed);
    }

    pub(crate) fn on_conn_close(&self) {
        self.connections_active.fetch_sub(1, Ordering::Relaxed);
    }

    pub(crate) fn inc_ddl_seen(&self) {
        self.ddl_statements_seen.fetch_add(1, Ordering::Relaxed);
    }

    pub(crate) fn inc_ddl_refresh(&self) {
        self.ddl_refreshes.fetch_add(1, Ordering::Relaxed);
    }

    pub(crate) fn inc_copy_out_unwrapped(&self) {
        self.copy_out_unwrapped.fetch_add(1, Ordering::Relaxed);
    }

    pub(crate) fn inc_copy_in_passthrough(&self) {
        self.copy_in_passthrough.fetch_add(1, Ordering::Relaxed);
    }

    pub(crate) fn inc_excluded_catalog(&self) {
        self.excluded_catalog_queries
            .fetch_add(1, Ordering::Relaxed);
    }

    pub(crate) fn record_probed(&self, rec: ProbedRecord<'_>) {
        self.queries_observed.fetch_add(1, Ordering::Relaxed);
        self.queries_probed.fetch_add(1, Ordering::Relaxed);
        if rec.probe_error.is_some() {
            self.probe_errors.fetch_add(1, Ordering::Relaxed);
        }
        let mut map = self.entries.write();
        let entry = map.entry(rec.shape_hash).or_insert_with(|| StoredQuery {
            shape_hash: rec.shape_hash,
            sql: rec.sql.to_owned(),
            op_tag: rec.op_tag.map(str::to_owned),
            branches: rec.branches.to_vec(),
            hit_counts: vec![0; rec.branches.len()],
            executions: 0,
            unprobeable_reason: None,
            probe_errors: Vec::new(),
            probe_sql: rec.probe_sql.map(str::to_owned),
            probe_timing: rec.probe_timing,
            sample_raw_sql: Some(rec.raw_sql.to_owned()),
        });
        entry.executions = entry.executions.saturating_add(1);
        merge_opt_str(&mut entry.op_tag, rec.op_tag);
        if entry.probe_sql.is_none() {
            entry.probe_sql = rec.probe_sql.map(str::to_owned);
        }
        if entry.probe_timing.is_none() {
            entry.probe_timing = rec.probe_timing;
        }
        // Apply hit counts directly when catalogs match, or align by branch_id after DDL shifts.
        if entry.branches.len() == rec.branches.len() {
            for (idx, &hit) in rec.hits.iter().enumerate() {
                if hit {
                    if let Some(slot) = entry.hit_counts.get_mut(idx) {
                        *slot = slot.saturating_add(1);
                    }
                }
            }
        } else {
            for (spec, &hit) in rec.branches.iter().zip(rec.hits.iter()) {
                if hit {
                    if let Some(pos) = entry
                        .branches
                        .iter()
                        .position(|b| b.branch_id == spec.branch_id)
                    {
                        if let Some(slot) = entry.hit_counts.get_mut(pos) {
                            *slot = slot.saturating_add(1);
                        }
                    }
                }
            }
        }
        if let Some(err) = rec.probe_error {
            if !entry.probe_errors.iter().any(|existing| existing == err) {
                entry.probe_errors.push(err.to_owned());
                entry.probe_errors.sort();
            }
        }
    }

    pub(crate) fn record_unprobeable(&self, rec: UnprobeableRecord<'_>) {
        self.queries_observed.fetch_add(1, Ordering::Relaxed);
        self.queries_skipped.fetch_add(1, Ordering::Relaxed);
        let mut map = self.entries.write();
        let entry = map.entry(rec.shape_hash).or_insert_with(|| StoredQuery {
            shape_hash: rec.shape_hash,
            sql: rec.sql.to_owned(),
            op_tag: rec.op_tag.map(str::to_owned),
            branches: Vec::new(),
            hit_counts: Vec::new(),
            executions: 0,
            unprobeable_reason: Some(rec.reason.to_owned()),
            probe_errors: Vec::new(),
            probe_sql: None,
            probe_timing: None,
            sample_raw_sql: Some(rec.raw_sql.to_owned()),
        });
        entry.executions = entry.executions.saturating_add(1);
        merge_opt_str(&mut entry.op_tag, rec.op_tag);
    }

    pub(crate) fn snapshot(&self) -> Vec<ProxyQuerySnapshot> {
        let map = self.entries.read();
        let mut out: Vec<ProxyQuerySnapshot> = map.values().map(StoredQuery::to_snapshot).collect();
        out.sort_by_key(|q| q.shape_hash);
        out
    }

    pub(crate) fn stats(&self) -> ProxyStats {
        ProxyStats {
            connections_accepted: self.connections_accepted.load(Ordering::Relaxed),
            connections_active: self.connections_active.load(Ordering::Relaxed),
            queries_observed: self.queries_observed.load(Ordering::Relaxed),
            queries_probed: self.queries_probed.load(Ordering::Relaxed),
            queries_skipped: self.queries_skipped.load(Ordering::Relaxed),
            ddl_statements_seen: self.ddl_statements_seen.load(Ordering::Relaxed),
            ddl_refreshes: self.ddl_refreshes.load(Ordering::Relaxed),
            copy_out_unwrapped: self.copy_out_unwrapped.load(Ordering::Relaxed),
            copy_in_passthrough: self.copy_in_passthrough.load(Ordering::Relaxed),
            excluded_catalog_queries: self.excluded_catalog_queries.load(Ordering::Relaxed),
            probe_errors: self.probe_errors.load(Ordering::Relaxed),
        }
    }

    pub(crate) fn reset(&self) {
        self.entries.write().clear();
        self.queries_observed.store(0, Ordering::Relaxed);
        self.queries_probed.store(0, Ordering::Relaxed);
        self.queries_skipped.store(0, Ordering::Relaxed);
        self.ddl_statements_seen.store(0, Ordering::Relaxed);
        self.ddl_refreshes.store(0, Ordering::Relaxed);
        self.copy_out_unwrapped.store(0, Ordering::Relaxed);
        self.copy_in_passthrough.store(0, Ordering::Relaxed);
        self.excluded_catalog_queries.store(0, Ordering::Relaxed);
        self.probe_errors.store(0, Ordering::Relaxed);
    }
}

fn merge_opt_str(target: &mut Option<String>, incoming: Option<&str>) {
    let Some(val) = incoming else {
        return;
    };
    match target {
        None => *target = Some(val.to_owned()),
        Some(existing) if val < existing.as_str() => *existing = val.to_owned(),
        Some(_) => {}
    }
}

/// Deterministic SipHash-2-4 shape hash for skipped/unparseable SQL strings.
pub(crate) fn hash_raw_sql(sql: &str) -> u64 {
    pgdorm_compiler::compile_raw(sql.to_owned(), Vec::new(), Vec::new(), false).shape_hash
}

#[cfg(test)]
mod tests {
    use pgdorm_compiler::SqlBranchKind;

    use super::*;

    fn spec(index: usize, id: &str, outcome: &str) -> SqlBranchSpec {
        SqlBranchSpec {
            index,
            branch_id: id.into(),
            kind: SqlBranchKind::WherePredicate,
            outcome: outcome.into(),
            sql_fragment: "x = $1".into(),
            description: outcome.into(),
            decision_id: 1,
        }
    }

    #[test]
    fn record_probed_aligns_hits_by_branch_id_when_schema_ddl_changes_branch_count() {
        let store = CoverageStore::new();
        let b3 = vec![
            spec(0, "where:0:true", "true"),
            spec(1, "where:0:false", "false"),
            spec(2, "where:0:unknown", "unknown"),
        ];
        store.record_probed(ProbedRecord {
            shape_hash: 42,
            sql: "SELECT 1 FROM t WHERE x = $1",
            op_tag: None,
            branches: &b3,
            hits: &[true, false, false],
            probe_error: None,
            probe_sql: None,
            probe_timing: Some(ProbeTiming::ReadOnly),
            raw_sql: "SELECT 1 FROM t WHERE x = 1",
        });
        let b2 = vec![
            spec(0, "where:0:true", "true"),
            spec(1, "where:0:false", "false"),
        ];
        store.record_probed(ProbedRecord {
            shape_hash: 42,
            sql: "SELECT 1 FROM t WHERE x = $1",
            op_tag: None,
            branches: &b2,
            hits: &[false, true],
            probe_error: None,
            probe_sql: None,
            probe_timing: Some(ProbeTiming::ReadOnly),
            raw_sql: "SELECT 1 FROM t WHERE x = 2",
        });
        let snap = store.snapshot();
        assert_eq!(snap.len(), 1);
        assert_eq!(snap[0].executions, 2);
        assert_eq!(snap[0].hit_counts, vec![1, 1, 0]);
    }
}
