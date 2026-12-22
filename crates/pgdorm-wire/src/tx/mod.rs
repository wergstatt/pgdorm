//! Pinned PostgreSQL transaction (`PgTx`) with 0-RTT pipelined `BEGIN` + RLS `SET LOCAL`,
//! per-connection `pg_temp` zero-churn tracking, and guarded `SAVEPOINT` support.

mod savepoint;

use std::collections::HashSet;

use pgdorm_compiler::CompiledQuery;
use pgdorm_ir::{PgType, Value};

use crate::config::PoolMode;
use crate::error::WireError;
use crate::observer::{FlushHooks, TraceRecorder};
use crate::pool::PooledConn;
use crate::row::QueryResult;

pub(crate) use savepoint::{
    remap_batch_error_index, restore_local_statement_timeout_query,
    save_and_set_local_statement_timeout_query, set_local_setting_query,
    set_local_statement_timeout_query,
};

/// Transaction isolation level.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum IsolationLevel {
    ReadCommitted,
    RepeatableRead,
    Serializable,
}

impl IsolationLevel {
    pub(crate) const fn as_sql(self) -> &'static str {
        match self {
            IsolationLevel::ReadCommitted => "READ COMMITTED",
            IsolationLevel::RepeatableRead => "REPEATABLE READ",
            IsolationLevel::Serializable => "SERIALIZABLE",
        }
    }
}

/// Options for `EXPLAIN (FORMAT JSON ...)` inside a transaction.
#[derive(Debug, Clone, Copy)]
pub struct ExplainOptions {
    pub disable_seqscan: bool,
    pub analyze: bool,
    pub buffers: bool,
    pub generic_plan: bool,
}

/// Configuration for `db.transaction(...)`.
#[derive(Debug, Clone)]
pub struct TxOptions {
    pub isolation: Option<IsolationLevel>,
    pub read_only: bool,
    pub deferrable: bool,
    /// Transaction-scoped GUCs (e.g. RLS `app.tenant_id`), pipelined at 0 extra RTT via `set_config(..., true)`.
    pub local_settings: Vec<(String, String)>,
    /// Guardrail matching PostgreSQL's `PGPROC->subxids` 64-slot cache limit.
    pub max_savepoints: usize,
}

impl Default for TxOptions {
    fn default() -> Self {
        Self {
            isolation: None,
            read_only: false,
            deferrable: false,
            local_settings: Vec::new(),
            max_savepoints: 64,
        }
    }
}

pub fn control_query(sql: String) -> CompiledQuery {
    CompiledQuery {
        sql,
        shape_hash: 0,
        param_types: Vec::new(),
        params: Vec::new(),
        param_slots: Vec::new(),
        is_safe_to_cache_prepared: false,
        requires_pg19: false,
        temp_init_key: None,
        op_tag: None,
        result_formats: Vec::new(),
        statement_timeout_ms: None,
        is_retry_safe: false,
    }
}

/// Active PostgreSQL transaction pinned to a single physical `PgConn`.
pub struct PgTx {
    conn: Option<PooledConn>,
    hooks: FlushHooks,
    pool_id: usize,
    options: TxOptions,
    started: bool,
    finished: bool,
    savepoint_counter: usize,
    /// Temp table init keys created inside this tx; committed to `PgConn` only on `COMMIT`.
    pending_temp_inits: HashSet<String>,
    /// Snapshots of `pending_temp_inits` at each active `SAVEPOINT` for rollback hygiene.
    savepoint_temp_stack: Vec<(String, HashSet<String>)>,
    /// Active incremental stream (`E6`) on this tx; auto-drained before any subsequent command.
    pub(crate) active_stream: Option<(Box<crate::stream::PgStreamState>, FlushHooks)>,
}

impl PgTx {
    pub(crate) fn new(
        conn: PooledConn,
        hooks: FlushHooks,
        options: TxOptions,
        pool_id: usize,
    ) -> Self {
        Self {
            conn: Some(conn),
            hooks,
            pool_id,
            options,
            started: false,
            finished: false,
            savepoint_counter: 0,
            pending_temp_inits: HashSet::new(),
            savepoint_temp_stack: Vec::new(),
            active_stream: None,
        }
    }

    pub const fn pool_id(&self) -> usize {
        self.pool_id
    }

    pub(crate) fn take_hooks(&mut self, extra_traces: &[TraceRecorder]) -> FlushHooks {
        let mut h = self.hooks.clone();
        h.traces.extend(extra_traces.iter().cloned());
        self.hooks.pool_wait_us = 0;
        h
    }

    fn build_preamble(&self) -> Vec<CompiledQuery> {
        let mut preamble = Vec::new();
        let mut begin_sql = String::from("BEGIN");
        if let Some(iso) = self.options.isolation {
            begin_sql.push_str(" ISOLATION LEVEL ");
            begin_sql.push_str(iso.as_sql());
        }
        if self.options.read_only {
            begin_sql.push_str(" READ ONLY");
        }
        if self.options.deferrable {
            begin_sql.push_str(" DEFERRABLE");
        }
        preamble.push(control_query(begin_sql));

        match self.options.local_settings.as_slice() {
            [] => {}
            [(k, v)] => preamble.push(set_local_setting_query(k.clone(), v.clone())),
            many => {
                let keys: Vec<Value> = many.iter().map(|(k, _)| Value::Text(k.clone())).collect();
                let vals: Vec<Value> = many.iter().map(|(_, v)| Value::Text(v.clone())).collect();
                preamble.push(CompiledQuery {
                    sql: "SELECT set_config(u.k, u.v, true) FROM (SELECT k, v, ord FROM unnest($1, $2) WITH ORDINALITY AS t(k, v, ord) ORDER BY ord) AS u".to_string(),
                    shape_hash: 0x5E7_C0AF_1600_0002,
                    param_types: vec![
                        PgType::Array(Box::new(PgType::Text)),
                        PgType::Array(Box::new(PgType::Text)),
                    ],
                    params: vec![
                        Value::Array(PgType::Text, keys),
                        Value::Array(PgType::Text, vals),
                    ],
                    param_slots: Vec::new(),
                    is_safe_to_cache_prepared: true,
                    requires_pg19: false,
                    temp_init_key: None,
                    op_tag: None,
                    result_formats: Vec::new(),
                    statement_timeout_ms: None,
                    is_retry_safe: false,
                });
            }
        }
        preamble
    }

    pub(crate) fn take_start_preamble(&mut self) -> Vec<CompiledQuery> {
        if self.started {
            return Vec::new();
        }
        self.started = true;
        self.build_preamble()
    }

    pub(crate) async fn ensure_started(
        &mut self,
        traces: &[TraceRecorder],
    ) -> Result<(), WireError> {
        if self.started {
            return Ok(());
        }
        let preamble = self.build_preamble();
        let hooks = self.take_hooks(traces);
        self.started = true;
        let conn = self.conn_mut()?;
        conn.query_pipeline(&preamble, &hooks).await?;
        Ok(())
    }

    pub(crate) fn ensure_not_finished(&self) -> Result<(), WireError> {
        if self.finished {
            return Err(WireError::Protocol("transaction already finished".into()));
        }
        Ok(())
    }

    pub(crate) fn conn_mut(&mut self) -> Result<&mut crate::conn::PgConn, WireError> {
        self.conn
            .as_mut()
            .and_then(|c| c.conn_mut())
            .ok_or_else(|| WireError::Protocol("transaction already finished".into()))
    }

    fn finish_tx_batch_state(
        &mut self,
        has_drop_table: bool,
        batch_temp_inits: Vec<String>,
        commit: bool,
    ) {
        self.pending_temp_inits.extend(batch_temp_inits);
        if has_drop_table {
            self.pending_temp_inits.clear();
        }
        if commit {
            let keys: Vec<String> = self.pending_temp_inits.drain().collect();
            if let Some(c) = self.conn.as_mut().and_then(|g| g.conn_mut()) {
                for key in keys {
                    c.mark_temp_initialized(key);
                }
            }
            self.finished = true;
            self.conn.take();
        }
    }

    fn check_temp_init_key(
        conn: &crate::conn::PgConn,
        pending_temp_inits: &HashSet<String>,
        key: &str,
    ) -> Result<bool, WireError> {
        if conn.pool_mode() == PoolMode::Transaction {
            return Err(WireError::Protocol(format!(
                "temp table {key:?} uses ON COMMIT DELETE ROWS caching, which is incompatible with pool_mode='transaction'; use on_commit='drop'"
            )));
        }
        Ok(!(conn.is_temp_initialized(key) || pending_temp_inits.contains(key)))
    }

    /// Execute `queries` in a single 1-RTT pipeline on this pinned connection.
    ///
    /// - Fuses lazy `BEGIN` + `local_settings` into Wave 1 at 0 extra RTT.
    /// - Skips any `temp_init_key` DDL already initialized on this physical connection (zero
    ///   `pg_attribute` catalog churn for `ON COMMIT DELETE ROWS` staging tables!).
    /// - When `commit` is `true`, fuses `COMMIT` into the same 1-RTT flush.
    pub async fn query_pipeline_with_traces(
        &mut self,
        queries: &[CompiledQuery],
        commit: bool,
        traces: &[TraceRecorder],
    ) -> Result<Vec<QueryResult>, WireError> {
        if self.finished {
            return Err(WireError::Protocol("transaction already finished".into()));
        }
        self.drain_active_stream().await?;
        if queries.is_empty() && !commit {
            return Ok(Vec::new());
        }
        let hooks = self.take_hooks(traces);
        let mut combined = Vec::new();
        let mut combined_to_caller: Vec<Option<usize>> = Vec::new();
        let preamble_len = if !self.started {
            let preamble = self.build_preamble();
            let len = preamble.len();
            combined.extend(preamble);
            combined_to_caller.resize(len, None);
            self.started = true;
            len
        } else {
            0
        };

        enum Slot {
            Skipped,
            Exec { has_timeout: bool },
        }
        let mut slots: Vec<Slot> = Vec::with_capacity(queries.len());
        let mut batch_temp_inits: Vec<String> = Vec::new();
        {
            let conn = self
                .conn
                .as_mut()
                .and_then(|c| c.conn_mut())
                .ok_or_else(|| WireError::Protocol("transaction already finished".into()))?;
            for (orig_idx, q) in queries.iter().enumerate() {
                if let Some(key) = &q.temp_init_key {
                    if !Self::check_temp_init_key(conn, &self.pending_temp_inits, key)? {
                        slots.push(Slot::Skipped);
                        continue;
                    }
                    batch_temp_inits.push(key.clone());
                }
                if let Some(ms) = q.statement_timeout_ms {
                    combined.push(save_and_set_local_statement_timeout_query(ms));
                    combined_to_caller.push(None);
                    combined.push(q.clone());
                    combined_to_caller.push(Some(orig_idx));
                    combined.push(restore_local_statement_timeout_query());
                    combined_to_caller.push(None);
                    slots.push(Slot::Exec { has_timeout: true });
                } else {
                    combined.push(q.clone());
                    combined_to_caller.push(Some(orig_idx));
                    slots.push(Slot::Exec { has_timeout: false });
                }
            }
        }

        if commit {
            combined.push(control_query("COMMIT".to_string()));
            combined_to_caller.push(None);
        }

        let conn = self.conn_mut()?;
        let mut raw_results = conn
            .query_pipeline(&combined, &hooks)
            .await
            .map_err(|mut err| {
                remap_batch_error_index(&mut err, &combined_to_caller, queries.len());
                err
            })?;
        if commit {
            raw_results.pop();
        }
        let mut exec_iter = raw_results.split_off(preamble_len).into_iter();

        let has_drop = queries
            .iter()
            .any(|q| crate::conn::pipeline::is_drop_table_sql(&q.sql));
        self.finish_tx_batch_state(has_drop, batch_temp_inits, commit);

        let mut out = Vec::with_capacity(queries.len());
        for slot in slots {
            match slot {
                Slot::Skipped => out.push(QueryResult::default()),
                Slot::Exec { has_timeout } => {
                    if has_timeout {
                        let _ = exec_iter.next();
                    }
                    if let Some(r) = exec_iter.next() {
                        out.push(r);
                    }
                    if has_timeout {
                        let _ = exec_iter.next();
                    }
                }
            }
        }
        Ok(out)
    }

    /// Execute a read-only catalog query silently on the pinned connection (zero trace/counter impact).
    pub async fn query_compiled_silent(
        &mut self,
        query: &CompiledQuery,
    ) -> Result<QueryResult, WireError> {
        if self.finished {
            return Err(WireError::Protocol("transaction already finished".into()));
        }
        self.drain_active_stream().await?;
        let conn = self.conn_mut()?;
        conn.query_compiled(query, &FlushHooks::default()).await
    }

    pub async fn query_compiled_with_traces(
        &mut self,
        query: &CompiledQuery,
        traces: &[TraceRecorder],
    ) -> Result<QueryResult, WireError> {
        let mut results = self
            .query_pipeline_with_traces(std::slice::from_ref(query), false, traces)
            .await?;
        Ok(results.remove(0))
    }
}
