//! Transaction timeout helpers, savepoints, in-tx `EXPLAIN`, DDL, commit, and rollback.

use pgdorm_compiler::CompiledQuery;
use pgdorm_ir::{PgType, Value};

use crate::conn::probe::{ProbedPipelineError, ProbedQuery, SlotKind, WireProbeOutcome};
use crate::error::WireError;
use crate::observer::TraceRecorder;
use crate::pool::retry_unknown_oid_selects;
use crate::row::QueryResult;
use crate::tx::{control_query, ExplainOptions, PgTx, TxInFlightGuard};

pub(crate) fn set_local_setting_query(key: String, val: String) -> CompiledQuery {
    CompiledQuery {
        sql: "SELECT set_config($1, $2, true)".to_string(),
        shape_hash: 0x5E7_C0AF_1600_0001,
        param_types: vec![PgType::Text, PgType::Text],
        params: vec![Value::Text(key), Value::Text(val)],
        param_slots: Vec::new(),
        is_safe_to_cache_prepared: true,
        requires_pg19: false,
        temp_init_key: None,
        op_tag: None,
        result_formats: Vec::new(),
        statement_timeout_ms: None,
        is_retry_safe: false,
    }
}

pub(crate) fn remap_batch_error_index(
    err: &mut WireError,
    combined_to_caller: &[Option<usize>],
    caller_len: usize,
) {
    let WireError::Postgres(ref mut pg) = err else {
        return;
    };
    if caller_len <= 1 {
        pg.stmt_index = None;
        return;
    }
    let combined_idx = match pg.stmt_index {
        Some(i) => i,
        None if combined_to_caller.len() == 1 => 0,
        None => return,
    };
    pg.stmt_index = combined_to_caller.get(combined_idx).copied().flatten();
}

fn remap_probed_tx_error(
    pe: &mut ProbedPipelineError,
    active_to_orig: &[usize],
    caller_len: usize,
) {
    for completed in &mut pe.completed_probes {
        if let Some(&orig_idx) = active_to_orig.get(completed.user_idx) {
            completed.user_idx = orig_idx;
        }
    }
    if let WireError::Postgres(ref mut pg) = pe.error {
        pg.stmt_index = if caller_len > 1 {
            pe.failed_user_idx
                .and_then(|active_idx| active_to_orig.get(active_idx).copied())
        } else {
            None
        };
    }
}

pub(crate) fn set_local_statement_timeout_query(ms: u64) -> CompiledQuery {
    CompiledQuery {
        sql: "SELECT set_config('statement_timeout', $1, true)".to_string(),
        shape_hash: 0x5E7_71AE_0070_0001,
        param_types: vec![PgType::Text],
        params: vec![Value::Text(format!("{ms}ms"))],
        param_slots: Vec::new(),
        is_safe_to_cache_prepared: true,
        requires_pg19: false,
        temp_init_key: None,
        op_tag: None,
        result_formats: Vec::new(),
        statement_timeout_ms: None,
        is_retry_safe: false,
    }
}

pub(crate) fn save_and_set_local_statement_timeout_query(ms: u64) -> CompiledQuery {
    CompiledQuery {
        sql: "SELECT set_config('pgdorm._prev_st', current_setting('statement_timeout'), true), set_config('statement_timeout', $1, true)".to_string(),
        shape_hash: 0x5E7_71AE_0070_0002,
        param_types: vec![PgType::Text],
        params: vec![Value::Text(format!("{ms}ms"))],
        param_slots: Vec::new(),
        is_safe_to_cache_prepared: true,
        requires_pg19: false,
        temp_init_key: None,
        op_tag: None,
        result_formats: Vec::new(),
        statement_timeout_ms: None,
        is_retry_safe: false,
    }
}

pub(crate) fn restore_local_statement_timeout_query() -> CompiledQuery {
    CompiledQuery {
        sql: "SELECT set_config('statement_timeout', current_setting('pgdorm._prev_st'), true)"
            .to_string(),
        shape_hash: 0x5E7_71AE_0070_0003,
        param_types: Vec::new(),
        params: Vec::new(),
        param_slots: Vec::new(),
        is_safe_to_cache_prepared: true,
        requires_pg19: false,
        temp_init_key: None,
        op_tag: None,
        result_formats: Vec::new(),
        statement_timeout_ms: None,
        is_retry_safe: false,
    }
}

impl PgTx {
    /// Execute `items` with interleaved `SAVEPOINT _pgdorm_cov` coverage probing inside this
    /// pinned transaction, always prepending lazy `BEGIN` + `local_settings` before any probe.
    pub async fn query_pipeline_with_probes_and_traces(
        &mut self,
        items: &[ProbedQuery],
        commit: bool,
        traces: &[TraceRecorder],
    ) -> Result<Vec<(QueryResult, WireProbeOutcome)>, ProbedPipelineError> {
        self.ensure_not_finished()?;
        self.drain_active_stream().await?;
        if items.is_empty() && !commit {
            return Ok(Vec::new());
        }
        let hooks = self.take_hooks(traces);
        let prefix: Vec<(CompiledQuery, SlotKind)> = if !self.started {
            self.started = true;
            self.build_preamble()
                .into_iter()
                .map(|q| (q, SlotKind::VisibleControl))
                .collect()
        } else {
            Vec::new()
        };

        let mut active_items: Vec<ProbedQuery> = Vec::with_capacity(items.len());
        let mut active_to_orig: Vec<usize> = Vec::with_capacity(items.len());
        let mut item_map: Vec<Option<usize>> = Vec::with_capacity(items.len());
        let mut batch_temp_inits: Vec<String> = Vec::new();
        {
            let conn = self
                .conn
                .as_mut()
                .and_then(|c| c.conn_mut())
                .ok_or_else(|| WireError::Protocol("transaction already finished".into()))?;
            for (orig_idx, item) in items.iter().enumerate() {
                if let Some(key) = &item.query.temp_init_key {
                    if !Self::check_temp_init_key(conn, &self.pending_temp_inits, key)? {
                        item_map.push(None);
                        continue;
                    }
                    batch_temp_inits.push(key.clone());
                }
                item_map.push(Some(active_items.len()));
                active_to_orig.push(orig_idx);
                active_items.push(item.clone());
            }
        }
        let suffix = if commit {
            vec![(control_query("COMMIT".to_owned()), SlotKind::VisibleControl)]
        } else {
            Vec::new()
        };

        let guard = TxInFlightGuard::new(self);
        let probed_res = guard
            .tx
            .conn_mut()?
            .query_pipeline_with_probes(prefix, &active_items, suffix, &hooks, false)
            .await;
        if guard.tx.conn_is_in_flight() {
            guard.tx.poison_aborted();
        }
        guard.disarm();
        let mut active_pairs = match probed_res {
            Ok(pairs) => pairs,
            Err(mut pe) => {
                if matches!(pe.error, WireError::TransactionAborted(_)) && commit {
                    self.pending_temp_inits.clear();
                    self.finished = true;
                    self.conn.take();
                }
                remap_probed_tx_error(&mut pe, &active_to_orig, items.len());
                return Err(pe);
            }
        };
        if !commit {
            let conn = self.conn_mut()?;
            retry_unknown_oid_selects(conn, &active_items, &mut active_pairs, None).await?;
        }

        let has_drop = items
            .iter()
            .any(|it| crate::conn::pipeline::is_drop_table_sql(&it.query.sql));
        self.finish_tx_batch_state(has_drop, batch_temp_inits, commit);

        let mut out = Vec::with_capacity(items.len());
        for mapped in item_map {
            match mapped {
                None => out.push((QueryResult::default(), WireProbeOutcome::Skipped)),
                Some(idx) => out.push(std::mem::replace(
                    &mut active_pairs[idx],
                    (QueryResult::default(), WireProbeOutcome::Skipped),
                )),
            }
        }
        Ok(out)
    }

    /// Execute compiler-emitted DDL inside this transaction (never returns rows).
    pub async fn execute_ddl(&mut self, sql: &str) -> Result<(), WireError> {
        let q = control_query(sql.to_string());
        self.query_compiled_with_traces(&q, &[]).await?;
        Ok(())
    }

    /// Run `EXPLAIN (FORMAT JSON...)` inside a savepoint of this active transaction, preserving
    /// its `role` and `local_settings` while rolling back any `SET LOCAL` / `ANALYZE` effects.
    pub async fn explain_compiled_with_traces(
        &mut self,
        query: &CompiledQuery,
        opts: ExplainOptions,
        _traces: &[TraceRecorder],
    ) -> Result<String, WireError> {
        self.ensure_not_finished()?;
        self.drain_active_stream().await?;
        let preamble = self.take_start_preamble();
        let guard = TxInFlightGuard::new(self);
        let res = guard
            .tx
            .conn_mut()?
            .explain_in_tx(
                &preamble,
                query,
                opts.disable_seqscan,
                opts.analyze,
                opts.buffers,
                opts.generic_plan,
            )
            .await;
        if guard.tx.conn_is_in_flight() {
            guard.tx.poison_aborted();
        }
        guard.disarm();
        res
    }

    /// Create a deterministic `SAVEPOINT sp_N`, enforcing the 64-SubXact guardrail.
    pub async fn savepoint_with_traces(
        &mut self,
        traces: &[TraceRecorder],
    ) -> Result<String, WireError> {
        self.ensure_not_finished()?;
        self.drain_active_stream().await?;
        if self.savepoint_counter >= self.options.max_savepoints {
            return Err(WireError::SubtransactionLimit {
                limit: self.options.max_savepoints,
            });
        }
        self.ensure_started(traces).await?;
        self.savepoint_counter += 1;
        let name = format!("sp_{}", self.savepoint_counter);
        let hooks = self.take_hooks(traces);
        let q = control_query(format!("SAVEPOINT {name}"));
        let guard = TxInFlightGuard::new(self);
        let res = guard.tx.conn_mut()?.query_pipeline(&[q], &hooks).await;
        if guard.tx.conn_is_in_flight() {
            guard.tx.poison_aborted();
        }
        guard.disarm();
        res?;
        self.savepoint_temp_stack
            .push((name.clone(), self.pending_temp_inits.clone()));
        Ok(name)
    }

    pub async fn release_savepoint_with_traces(
        &mut self,
        name: &str,
        traces: &[TraceRecorder],
    ) -> Result<(), WireError> {
        self.ensure_not_finished()?;
        self.drain_active_stream().await?;
        let hooks = self.take_hooks(traces);
        let q = control_query(format!("RELEASE SAVEPOINT {name}"));
        let guard = TxInFlightGuard::new(self);
        let res = guard.tx.conn_mut()?.query_pipeline(&[q], &hooks).await;
        if guard.tx.conn_is_in_flight() {
            guard.tx.poison_aborted();
        }
        guard.disarm();
        res?;
        if let Some(pos) = self
            .savepoint_temp_stack
            .iter()
            .rposition(|(n, _)| n == name)
        {
            self.savepoint_temp_stack.truncate(pos);
        }
        Ok(())
    }

    pub async fn rollback_to_savepoint_with_traces(
        &mut self,
        name: &str,
        traces: &[TraceRecorder],
    ) -> Result<(), WireError> {
        self.ensure_not_finished()?;
        self.drain_active_stream().await?;
        let hooks = self.take_hooks(traces);
        let batch = [
            control_query(format!("ROLLBACK TO SAVEPOINT {name}")),
            control_query(format!("RELEASE SAVEPOINT {name}")),
        ];
        let guard = TxInFlightGuard::new(self);
        let res = guard.tx.conn_mut()?.query_pipeline(&batch, &hooks).await;
        if guard.tx.conn_is_in_flight() {
            guard.tx.poison_aborted();
        }
        guard.disarm();
        res?;
        if let Some(pos) = self
            .savepoint_temp_stack
            .iter()
            .rposition(|(n, _)| n == name)
        {
            self.pending_temp_inits = self.savepoint_temp_stack[pos].1.clone();
            self.savepoint_temp_stack.truncate(pos);
        }
        Ok(())
    }

    pub async fn commit_with_traces(&mut self, traces: &[TraceRecorder]) -> Result<(), WireError> {
        if self.aborted {
            self.finished = true;
            self.pending_temp_inits.clear();
            self.conn.take();
            return Err(WireError::TransactionAborted(
                "cannot commit transaction aborted after an in-flight statement was cancelled or timed out"
                    .into(),
            ));
        }
        self.drain_active_stream().await?;
        if self.finished {
            return Ok(());
        }
        self.finished = true;
        if self.started {
            let hooks = self.take_hooks(traces);
            let commit_q = control_query("COMMIT".to_string());
            let guard = TxInFlightGuard::new(self);
            let res = if let Some(c) = guard.tx.conn.as_mut().and_then(|g| g.conn_mut()) {
                Some(c.query_pipeline(&[commit_q], &hooks).await)
            } else {
                None
            };
            if guard.tx.conn_is_in_flight() {
                guard.tx.poison_aborted();
            }
            guard.disarm();
            if let Some(results) = res.transpose()? {
                if results.last().is_some_and(|r| r.rolled_back) {
                    self.pending_temp_inits.clear();
                    self.conn.take();
                    return Err(WireError::TransactionAborted(
                        "COMMIT rolled back an aborted transaction; wrap recoverable errors in tx.savepoint()"
                            .into(),
                    ));
                }
                if let Some(c) = self.conn.as_mut().and_then(|g| g.conn_mut()) {
                    for key in self.pending_temp_inits.drain() {
                        c.mark_temp_initialized(key);
                    }
                }
            }
        }
        self.conn.take();
        Ok(())
    }

    pub async fn rollback_with_traces(
        &mut self,
        traces: &[TraceRecorder],
    ) -> Result<(), WireError> {
        if self.aborted {
            self.finished = true;
            self.pending_temp_inits.clear();
            if let Some(mut g) = self.conn.take() {
                g.discard();
            }
            return Ok(());
        }
        self.drain_active_stream().await?;
        if self.finished {
            return Ok(());
        }
        self.finished = true;
        self.pending_temp_inits.clear();
        if self.started {
            let hooks = self.take_hooks(traces);
            // Observed like COMMIT, so traces and wire transcripts show the ROLLBACK.
            let rolled_back = match self.conn.as_mut().and_then(|g| g.conn_mut()) {
                Some(c) if !c.is_in_flight() => {
                    let rb = [control_query("ROLLBACK".into())];
                    c.query_pipeline(&rb, &hooks).await.is_ok()
                }
                _ => false,
            };
            if !rolled_back {
                if let Some(g) = self.conn.as_mut() {
                    g.discard();
                }
            }
        }
        self.conn.take();
        Ok(())
    }
}
