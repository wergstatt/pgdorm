//! Probe result decoding, standalone BEGIN selection, metrics, and partial-error salvaging.

use pgdorm_compiler::ProbeTiming;
use pgdorm_ir::Value;

use crate::conn::pipeline::{is_read_only_select_sql, PreparedBind};
use crate::conn::probe::{CompletedProbe, ProbedQuery, SlotKind, WireProbeOutcome, WireSlot};
use crate::error::WireError;
use crate::observer::{ExecutedStmt, FlushHooks, FlushSummary};
use crate::row::QueryResult;

pub(super) struct FlushMetrics {
    pub(super) visible_stmts: Vec<ExecutedStmt>,
    pub(super) visible_stmt_count: u64,
    pub(super) visible_hits: u64,
    pub(super) bytes_sent: usize,
    pub(super) bytes_recv: usize,
    pub(super) wall_us: u64,
}

impl FlushMetrics {
    pub(super) fn new() -> Self {
        Self {
            visible_stmts: Vec::new(),
            visible_stmt_count: 0,
            visible_hits: 0,
            bytes_sent: 0,
            bytes_recv: 0,
            wall_us: 0,
        }
    }

    pub(super) fn record_transport(&mut self, flush: &RawSlotFlush) {
        self.bytes_sent += flush.bytes_sent;
        self.bytes_recv += flush.bytes_recv;
        self.wall_us += flush.wall_us;
    }
}

pub(super) struct RawSlotFlush {
    pub(super) pending: Vec<PreparedBind>,
    pub(super) results: Vec<QueryResult>,
    pub(super) pg_err: Option<(usize, WireError)>,
    pub(super) bytes_sent: usize,
    pub(super) bytes_recv: usize,
    pub(super) wall_us: u64,
}

/// Decode a 1-row coverage probe result (`bool[]` or `(bool[], int8)`).
pub fn decode_probe_result(
    res: &QueryResult,
    needs_attempted_count: bool,
) -> Result<WireProbeOutcome, WireError> {
    let Some(row) = res.rows.first() else {
        return Err(WireError::Protocol(
            "coverage probe returned 0 rows".to_owned(),
        ));
    };
    let sql_hits = match row.decode_col(0)? {
        Value::Array(_, elems) => elems
            .into_iter()
            .map(|v| matches!(v, Value::Bool(true)))
            .collect(),
        Value::Null => Vec::new(),
        other => {
            return Err(WireError::Codec(format!(
                "expected bool[] from coverage probe, got {other:?}"
            )));
        }
    };
    let attempted_rows = if needs_attempted_count {
        match row.decode_col(1)? {
            Value::Int8(n) => Some(n.max(0) as u64),
            Value::Int4(n) => Some(i64::from(n).max(0) as u64),
            other => {
                return Err(WireError::Codec(format!(
                    "expected int8 attempted_rows from coverage probe, got {other:?}"
                )));
            }
        }
    } else {
        None
    };
    Ok(WireProbeOutcome::Hits {
        sql_hits,
        attempted_rows,
    })
}

/// Choose standalone wrapper `BEGIN` SQL: `REPEATABLE READ READ ONLY` only when every item
/// has a compiler-verified unlocked read-only probe, plain `BEGIN` (`READ COMMITTED`) whenever
/// any item has DML, row locks, or no probe (unprobeable/branchless statements may lock or write).
pub(crate) fn standalone_begin_sql(items: &[ProbedQuery]) -> &'static str {
    let pure_read = !items.is_empty()
        && items.iter().all(|item| {
            let probe_ok = item
                .probe
                .as_ref()
                .is_some_and(|p| p.timing == ProbeTiming::ReadOnly && !p.has_row_lock);
            probe_ok && is_read_only_select_sql(&item.query.sql)
        });
    if pure_read {
        "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY"
    } else {
        "BEGIN"
    }
}

pub(super) struct CompletedSlotInput<'a> {
    pub(super) slots: &'a [WireSlot],
    pub(super) pending: &'a [PreparedBind],
    pub(super) results: Vec<QueryResult>,
}

pub(super) struct CompletedSlotOut<'a> {
    pub(super) user_results: &'a mut [Option<QueryResult>],
    pub(super) probe_outcomes: &'a mut [WireProbeOutcome],
    pub(super) metrics: &'a mut FlushMetrics,
}

pub(super) fn collect_completed_slots(input: CompletedSlotInput<'_>, out: CompletedSlotOut<'_>) {
    let CompletedSlotInput {
        slots,
        pending,
        results,
    } = input;
    let CompletedSlotOut {
        user_results,
        probe_outcomes,
        metrics,
    } = out;
    for (i, res) in results.into_iter().enumerate() {
        let slot = &slots[i];
        let prep = &pending[i];
        if slot.kind.is_visible() {
            metrics.visible_stmt_count += 1;
            if !prep.need_parse {
                metrics.visible_hits += 1;
            }
            metrics.visible_stmts.push(ExecutedStmt {
                sql: prep.sql.clone(),
                op_tag: prep.op_tag.clone(),
                shape_hash: prep.shape_hash,
                prepared_hit: !prep.need_parse,
                rows: res.rows.len(),
                rows_affected: res.rows_affected,
            });
        }
        match slot.kind {
            SlotKind::UserExec { user_idx } => {
                if let Some(target) = user_results.get_mut(user_idx) {
                    *target = Some(res);
                }
            }
            SlotKind::ProbeExec {
                user_idx,
                needs_attempted_count,
                ..
            } => {
                if let Some(target) = probe_outcomes.get_mut(user_idx) {
                    *target = decode_probe_result(&res, needs_attempted_count)
                        .unwrap_or_else(|e| WireProbeOutcome::Error(e.to_string()));
                }
            }
            SlotKind::WrapperControl
            | SlotKind::VisibleControl
            | SlotKind::ProbeSavepoint { .. }
            | SlotKind::ProbeRelease { .. } => {}
        }
    }
}

fn record_failed_visible_slot(slot: &WireSlot, prep: &PreparedBind, metrics: &mut FlushMetrics) {
    if slot.kind.is_visible() {
        metrics.visible_stmt_count += 1;
        if !prep.need_parse {
            metrics.visible_hits += 1;
        }
        metrics.visible_stmts.push(ExecutedStmt {
            sql: prep.sql.clone(),
            op_tag: prep.op_tag.clone(),
            shape_hash: prep.shape_hash,
            prepared_hit: !prep.need_parse,
            rows: 0,
            rows_affected: 0,
        });
    }
}

pub(super) fn record_and_remap_failed_slots(
    err: &mut WireError,
    failed_kind: Option<SlotKind>,
    items: &[ProbedQuery],
    tail_slots: &[WireSlot],
    tail_pending: &[PreparedBind],
    metrics: &mut FlushMetrics,
) -> Option<usize> {
    for (slot, prep) in tail_slots.iter().zip(tail_pending) {
        record_failed_visible_slot(slot, prep, metrics);
    }
    remap_probed_error_index(err, failed_kind, items)
}

fn remap_probed_error_index(
    err: &mut WireError,
    failed_kind: Option<SlotKind>,
    items: &[ProbedQuery],
) -> Option<usize> {
    let failed_user_idx = match failed_kind {
        Some(
            SlotKind::UserExec { user_idx }
            | SlotKind::ProbeSavepoint { user_idx }
            | SlotKind::ProbeRelease { user_idx },
        ) => Some(user_idx),
        _ => None,
    };
    let WireError::Postgres(ref mut pg) = err else {
        return failed_user_idx;
    };
    match failed_kind {
        Some(SlotKind::UserExec { user_idx }) => {
            pg.stmt_index = (items.len() > 1).then_some(user_idx);
        }
        Some(SlotKind::ProbeSavepoint { user_idx } | SlotKind::ProbeRelease { user_idx }) => {
            pg.stmt_index = (items.len() > 1).then_some(user_idx);
            if let Some(item) = items.get(user_idx) {
                pg.sql = Some(item.query.sql.clone());
                pg.op_tag = item.query.op_tag.clone();
            }
        }
        Some(SlotKind::VisibleControl | SlotKind::WrapperControl) => {
            pg.stmt_index = None;
        }
        _ => {}
    }
    failed_user_idx
}

pub(super) fn collect_completed_probes(
    user_results: &[Option<QueryResult>],
    probe_outcomes: Vec<WireProbeOutcome>,
) -> Vec<CompletedProbe> {
    user_results
        .iter()
        .zip(probe_outcomes)
        .enumerate()
        .filter_map(|(user_idx, (res, outcome))| {
            if res.is_some() || !matches!(outcome, WireProbeOutcome::Skipped) {
                Some(CompletedProbe {
                    user_idx,
                    rows_affected: res.as_ref().map(|r| r.rows_affected),
                    outcome,
                })
            } else {
                None
            }
        })
        .collect()
}

pub(super) fn check_commit_rolled_back(
    suffix: &[(pgdorm_compiler::CompiledQuery, SlotKind)],
    flush: &RawSlotFlush,
) -> Result<(), super::ProbedPipelineError> {
    if flush.pg_err.is_none()
        && suffix.last().is_some_and(|(q, _)| q.sql == "COMMIT")
        && flush.results.last().is_some_and(|r| r.rolled_back)
    {
        return Err(WireError::TransactionAborted(
            "COMMIT rolled back an aborted transaction; wrap recoverable errors in tx.savepoint()"
                .into(),
        )
        .into());
    }
    Ok(())
}

pub(super) fn zip_probed_results(
    user_results: Vec<Option<QueryResult>>,
    probe_outcomes: Vec<WireProbeOutcome>,
) -> Vec<(QueryResult, WireProbeOutcome)> {
    user_results
        .into_iter()
        .zip(probe_outcomes)
        .map(|(r, p)| (r.unwrap_or_default(), p))
        .collect()
}

pub(super) fn emit_probed_hooks(
    hooks: &FlushHooks,
    metrics: &FlushMetrics,
    err: Option<&WireError>,
) {
    hooks.emit_result(
        FlushSummary {
            stmt_count: metrics.visible_stmt_count,
            hits: metrics.visible_hits,
            bytes_sent: metrics.bytes_sent,
            bytes_recv: metrics.bytes_recv,
            wall_us: metrics.wall_us,
            err,
        },
        || metrics.visible_stmts.clone(),
    );
}
