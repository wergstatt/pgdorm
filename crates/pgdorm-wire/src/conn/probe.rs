//! Interleaved `SAVEPOINT _pgdorm_cov` coverage-probe pipeline execution with suffix recovery.

use pgdorm_compiler::{CompiledQuery, ProbeTiming};
use pgdorm_ir::Value;

use crate::conn::pipeline::{
    is_drop_table_sql, is_read_only_select_sql, BatchBufs, PipelineResponses, PreparedBind,
};
use crate::conn::PgConn;
use crate::error::WireError;
use crate::observer::{ExecutedStmt, FlushHooks, FlushSummary};
use crate::row::QueryResult;
use crate::tx::control_query;

const COV_SAVEPOINT: &str = "SAVEPOINT _pgdorm_cov";
const COV_RELEASE: &str = "RELEASE SAVEPOINT _pgdorm_cov";
const COV_ROLLBACK_TO: &str = "ROLLBACK TO SAVEPOINT _pgdorm_cov";

/// Wire-level coverage probe specification attached to a `ProbedQuery`.
#[derive(Debug, Clone)]
pub struct ProbeSpec {
    pub probe_query: CompiledQuery,
    pub timing: ProbeTiming,
    pub needs_attempted_count: bool,
    pub has_row_lock: bool,
}

/// One user statement paired with its optional wire coverage probe.
#[derive(Debug, Clone)]
pub struct ProbedQuery {
    pub query: CompiledQuery,
    pub probe: Option<ProbeSpec>,
}

/// Raw wire outcome of a statement's coverage probe.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum WireProbeOutcome {
    Hits {
        sql_hits: Vec<bool>,
        attempted_rows: Option<u64>,
    },
    Error(String),
    Skipped,
}

/// Completed per-item coverage probe outcome salvaged before a later pipeline error.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CompletedProbe {
    pub user_idx: usize,
    pub rows_affected: Option<u64>,
    pub outcome: WireProbeOutcome,
}

/// Error from a probed pipeline carrying any earlier completed probe outcomes so callers can
/// flush partial coverage before propagating the PostgreSQL or transport error.
#[derive(Debug)]
pub struct ProbedPipelineError {
    pub error: WireError,
    pub completed_probes: Vec<CompletedProbe>,
    pub(crate) failed_user_idx: Option<usize>,
}

impl From<WireError> for ProbedPipelineError {
    fn from(error: WireError) -> Self {
        Self {
            error,
            completed_probes: Vec::new(),
            failed_user_idx: None,
        }
    }
}

/// Classification of every physical wire slot in an interleaved probed pipeline.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SlotKind {
    /// Standalone coverage wrapper (`BEGIN`, `search_path`, `statement_timeout`, `COMMIT`) — hidden from traces/counters.
    WrapperControl,
    /// User-visible transaction control (`PgTx` lazy `BEGIN` / `local_settings` / `COMMIT`).
    VisibleControl,
    ProbeSavepoint {
        user_idx: usize,
    },
    ProbeExec {
        user_idx: usize,
        is_before: bool,
        needs_attempted_count: bool,
    },
    ProbeRelease {
        user_idx: usize,
    },
    UserExec {
        user_idx: usize,
    },
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum ProbeSkipMode {
    None,
    One(usize),
    All,
}

pub(crate) struct WireSlot {
    pub(crate) query: CompiledQuery,
    pub(crate) kind: SlotKind,
    pub(crate) force_unnamed: bool,
}

impl SlotKind {
    pub(crate) const fn is_visible(self) -> bool {
        matches!(self, Self::VisibleControl | Self::UserExec { .. })
    }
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

/// Build the interleaved wire slots for `items[start_idx..]` with optional wrapper/preamble/commit.
pub(crate) fn build_interleaved_slots(
    prefix: Vec<(CompiledQuery, SlotKind)>,
    items: &[ProbedQuery],
    start_idx: usize,
    skip_mode: ProbeSkipMode,
    suffix: Vec<(CompiledQuery, SlotKind)>,
) -> Vec<WireSlot> {
    let mut slots = Vec::with_capacity(prefix.len() + items.len() * 4 + suffix.len());
    for (q, kind) in prefix {
        slots.push(WireSlot {
            query: q,
            kind,
            force_unnamed: false,
        });
    }
    for (user_idx, item) in items.iter().enumerate().skip(start_idx) {
        let active_probe = match skip_mode {
            ProbeSkipMode::All => None,
            ProbeSkipMode::One(idx) if idx == user_idx => None,
            _ => item.probe.as_ref(),
        };
        match active_probe {
            Some(p) if p.timing == ProbeTiming::BeforeMain => {
                push_probe_triplet(&mut slots, user_idx, true, p);
                push_user_exec_slots(&mut slots, item, user_idx);
            }
            Some(p) => {
                push_user_exec_slots(&mut slots, item, user_idx);
                push_probe_triplet(&mut slots, user_idx, false, p);
            }
            None => {
                push_user_exec_slots(&mut slots, item, user_idx);
            }
        }
    }
    for (q, kind) in suffix {
        slots.push(WireSlot {
            query: q,
            kind,
            force_unnamed: false,
        });
    }
    slots
}

fn push_user_exec_slots(slots: &mut Vec<WireSlot>, item: &ProbedQuery, user_idx: usize) {
    let timeout_ms = item.query.statement_timeout_ms;
    if let Some(ms) = timeout_ms {
        slots.push(WireSlot {
            query: crate::tx::save_and_set_local_statement_timeout_query(ms),
            kind: SlotKind::VisibleControl,
            force_unnamed: false,
        });
    }
    slots.push(WireSlot {
        query: item.query.clone(),
        kind: SlotKind::UserExec { user_idx },
        force_unnamed: false,
    });
    if timeout_ms.is_some() {
        slots.push(WireSlot {
            query: crate::tx::restore_local_statement_timeout_query(),
            kind: SlotKind::VisibleControl,
            force_unnamed: false,
        });
    }
}

fn push_probe_triplet(slots: &mut Vec<WireSlot>, user_idx: usize, is_before: bool, p: &ProbeSpec) {
    slots.push(WireSlot {
        query: control_query(COV_SAVEPOINT.to_owned()),
        kind: SlotKind::ProbeSavepoint { user_idx },
        force_unnamed: true,
    });
    slots.push(WireSlot {
        query: p.probe_query.clone(),
        kind: SlotKind::ProbeExec {
            user_idx,
            is_before,
            needs_attempted_count: p.needs_attempted_count,
        },
        force_unnamed: true,
    });
    slots.push(WireSlot {
        query: control_query(COV_RELEASE.to_owned()),
        kind: SlotKind::ProbeRelease { user_idx },
        force_unnamed: true,
    });
}

struct FlushMetrics {
    visible_stmts: Vec<ExecutedStmt>,
    visible_stmt_count: u64,
    visible_hits: u64,
    bytes_sent: usize,
    bytes_recv: usize,
    wall_us: u64,
}

impl FlushMetrics {
    fn new() -> Self {
        Self {
            visible_stmts: Vec::new(),
            visible_stmt_count: 0,
            visible_hits: 0,
            bytes_sent: 0,
            bytes_recv: 0,
            wall_us: 0,
        }
    }
}

struct RawSlotFlush {
    pending: Vec<PreparedBind>,
    results: Vec<QueryResult>,
    pg_err: Option<(usize, WireError)>,
    bytes_sent: usize,
    bytes_recv: usize,
    wall_us: u64,
}

impl PgConn {
    /// Execute a single read-only coverage probe wrapped in `SAVEPOINT _pgdorm_cov` silently
    /// (zero trace / counter / `stmt_cache` impact), optionally prefixed by transaction preamble.
    pub(crate) async fn run_silent_savepoint_probe(
        &mut self,
        prefix: &[CompiledQuery],
        probe: &ProbeSpec,
    ) -> Result<WireProbeOutcome, WireError> {
        if self.tx_status == b'E' && prefix.is_empty() {
            return Ok(WireProbeOutcome::Skipped);
        }
        let mut slots = Vec::with_capacity(prefix.len() + 3);
        for q in prefix {
            slots.push(WireSlot {
                query: q.clone(),
                kind: SlotKind::WrapperControl,
                force_unnamed: true,
            });
        }
        let probe_slot_idx = slots.len() + 1;
        slots.push(WireSlot {
            query: control_query(COV_SAVEPOINT.to_owned()),
            kind: SlotKind::ProbeSavepoint { user_idx: 0 },
            force_unnamed: true,
        });
        slots.push(WireSlot {
            query: probe.probe_query.clone(),
            kind: SlotKind::ProbeExec {
                user_idx: 0,
                is_before: true,
                needs_attempted_count: probe.needs_attempted_count,
            },
            force_unnamed: true,
        });
        slots.push(WireSlot {
            query: control_query(COV_RELEASE.to_owned()),
            kind: SlotKind::ProbeRelease { user_idx: 0 },
            force_unnamed: true,
        });
        let flush = self.flush_wire_slots(&slots).await?;
        match flush.pg_err {
            None => match flush.results.get(probe_slot_idx) {
                Some(res) => Ok(decode_probe_result(res, probe.needs_attempted_count)
                    .unwrap_or_else(|e| WireProbeOutcome::Error(e.to_string()))),
                None => Ok(WireProbeOutcome::Error(
                    "coverage probe returned no result".to_owned(),
                )),
            },
            Some((err_idx, err)) => {
                if err_idx == probe_slot_idx {
                    self.recover_cov_savepoint().await?;
                    Ok(WireProbeOutcome::Error(err.to_string()))
                } else {
                    Err(err)
                }
            }
        }
    }

    async fn recover_cov_savepoint(&mut self) -> Result<(), WireError> {
        let recovery = [
            control_query(COV_ROLLBACK_TO.to_owned()),
            control_query(COV_RELEASE.to_owned()),
        ];
        self.query_pipeline(&recovery, &FlushHooks::default())
            .await?;
        Ok(())
    }

    /// Execute an interleaved probed pipeline with self-healing `SAVEPOINT _pgdorm_cov`
    /// suffix recovery and complete `pool.trace()` / `PoolCounters` / `stmt_cache` invisibility.
    pub async fn query_pipeline_with_probes(
        &mut self,
        prefix: Vec<(CompiledQuery, SlotKind)>,
        items: &[ProbedQuery],
        suffix: Vec<(CompiledQuery, SlotKind)>,
        hooks: &FlushHooks,
        rollback_wrapper_on_err: bool,
    ) -> Result<Vec<(QueryResult, WireProbeOutcome)>, ProbedPipelineError> {
        if items.is_empty() && prefix.is_empty() && suffix.is_empty() {
            return Ok(Vec::new());
        }
        for item in items {
            self.check_query_capabilities(&item.query)?;
        }

        let mut user_results: Vec<Option<QueryResult>> = vec![None; items.len()];
        let mut probe_outcomes: Vec<WireProbeOutcome> =
            vec![WireProbeOutcome::Skipped; items.len()];
        let mut metrics = FlushMetrics::new();

        let mut cur_prefix = prefix;
        let mut start_idx = 0usize;
        let mut skip_mode = if self.tx_status == b'E' && cur_prefix.is_empty() {
            ProbeSkipMode::All
        } else {
            ProbeSkipMode::None
        };

        loop {
            let slots = build_interleaved_slots(
                std::mem::take(&mut cur_prefix),
                items,
                start_idx,
                skip_mode,
                suffix.clone(),
            );
            let flush = self.flush_wire_slots(&slots).await?;
            metrics.bytes_sent += flush.bytes_sent;
            metrics.bytes_recv += flush.bytes_recv;
            metrics.wall_us += flush.wall_us;

            let completed_count = flush.results.len();
            collect_completed_slots(
                &slots,
                &flush.pending,
                flush.results,
                completed_count,
                &mut user_results,
                &mut probe_outcomes,
                &mut metrics,
            );

            let Some((err_idx, mut err)) = flush.pg_err else {
                break;
            };

            let failed_kind = slots.get(err_idx).map(|s| s.kind);
            if let Some(SlotKind::ProbeExec {
                user_idx,
                is_before,
                ..
            }) = failed_kind
            {
                probe_outcomes[user_idx] = WireProbeOutcome::Error(err.to_string());
                if let Err(rec_err) = self.recover_cov_savepoint().await {
                    let pe = ProbedPipelineError {
                        error: rec_err,
                        completed_probes: collect_completed_probes(&user_results, probe_outcomes),
                        failed_user_idx: None,
                    };
                    return Err(self
                        .finish_probed_error(pe, rollback_wrapper_on_err, hooks, &metrics)
                        .await);
                }
                (start_idx, skip_mode) = if is_before {
                    (user_idx, ProbeSkipMode::One(user_idx))
                } else {
                    (user_idx + 1, ProbeSkipMode::None)
                };
                if start_idx >= items.len() && cur_prefix.is_empty() && suffix.is_empty() {
                    break;
                }
                continue;
            }

            let failed_user_idx = record_and_remap_failed_slots(
                &mut err,
                failed_kind,
                items,
                &slots[err_idx..],
                &flush.pending[err_idx..],
                &mut metrics,
            );
            let pe = ProbedPipelineError {
                error: err,
                completed_probes: collect_completed_probes(&user_results, probe_outcomes),
                failed_user_idx,
            };
            return Err(self
                .finish_probed_error(pe, rollback_wrapper_on_err, hooks, &metrics)
                .await);
        }

        if items.iter().any(|it| is_drop_table_sql(&it.query.sql)) {
            self.clear_temp_initialized();
        }
        emit_probed_hooks(hooks, &metrics, None);
        let out = user_results
            .into_iter()
            .zip(probe_outcomes)
            .map(|(r, p)| (r.unwrap_or_default(), p))
            .collect();
        Ok(out)
    }

    async fn finish_probed_error(
        &mut self,
        pe: ProbedPipelineError,
        rollback_wrapper_on_err: bool,
        hooks: &FlushHooks,
        metrics: &FlushMetrics,
    ) -> ProbedPipelineError {
        if rollback_wrapper_on_err && (self.tx_status == b'E' || self.tx_status == b'T') {
            let _ = self.execute_simple("ROLLBACK").await;
        }
        emit_probed_hooks(hooks, metrics, Some(&pe.error));
        pe
    }

    async fn flush_wire_slots(&mut self, slots: &[WireSlot]) -> Result<RawSlotFlush, WireError> {
        self.drain_pending_reply().await?;
        let mut pending: Vec<PreparedBind> = Vec::with_capacity(slots.len());
        let mut bufs = BatchBufs::with_capacity(2048);
        for slot in slots {
            match self.prepare_and_bind(&slot.query, slot.force_unnamed, &mut bufs) {
                Ok(prep) => pending.push(prep),
                Err(err) => {
                    self.rollback_batch_evictions(bufs);
                    return Err(err);
                }
            }
        }
        self.assemble_pipeline_write_buf(&bufs)?;

        let bytes_sent = self.write_buf.len();
        let recv_before = self.bytes_read_counter;
        let started = std::time::Instant::now();
        self.flush_write().await?;

        let PipelineResponses {
            results,
            parsed_stmts,
            newly_described,
            pg_err,
        } = self.read_pipeline_responses(&pending).await?;
        self.reconcile_parsed_statements(&pending, &parsed_stmts, &newly_described);
        let wall_us = started.elapsed().as_micros() as u64;
        let bytes_recv = self.bytes_read_counter.saturating_sub(recv_before);
        let visible_ran = slots
            .iter()
            .take(results.len())
            .filter(|s| s.kind.is_visible())
            .count() as u64;
        self.queries_executed = self.queries_executed.saturating_add(visible_ran);

        let err_with_idx = pg_err.map(|e| (results.len(), e));
        Ok(RawSlotFlush {
            pending,
            results,
            pg_err: err_with_idx,
            bytes_sent,
            bytes_recv,
            wall_us,
        })
    }
}

fn collect_completed_slots(
    slots: &[WireSlot],
    pending: &[PreparedBind],
    results: Vec<QueryResult>,
    completed_count: usize,
    user_results: &mut [Option<QueryResult>],
    probe_outcomes: &mut [WireProbeOutcome],
    metrics: &mut FlushMetrics,
) {
    for (i, res) in results.into_iter().take(completed_count).enumerate() {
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

fn record_and_remap_failed_slots(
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

fn collect_completed_probes(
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

fn emit_probed_hooks(hooks: &FlushHooks, metrics: &FlushMetrics, err: Option<&WireError>) {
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
