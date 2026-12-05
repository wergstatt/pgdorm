//! Pool-level execution methods with 1-RTT transaction-pooler `search_path` scoping.

use std::sync::Arc;
use std::time::Instant;

use arrow_array::RecordBatch;
use arrow_schema::Schema;
use pgdorm_compiler::CompiledQuery;
use pgdorm_ir::PgType;

use crate::codec::is_binary_supported_oid;
use crate::conn::search_path::{
    apply_pooler_search_path, needs_bare_simple_exec, pooler_search_path_guc,
    set_local_search_path_query,
};
use crate::error::WireError;
use crate::listen::PgListener;
use crate::observer::{ExecutedStmt, FlushHooks, FlushSummary};
use crate::pool::{PgPool, PooledConn};
use crate::row::QueryResult;
use crate::tx::{control_query, set_local_statement_timeout_query, PgTx, TxOptions};

impl PgPool {
    pub async fn execute_simple(&self, sql: &str) -> Result<(), WireError> {
        let sp = if needs_bare_simple_exec(sql) {
            None
        } else {
            pooler_search_path_guc(self.config())
        };
        self.with_reused_retry(|mut guard| {
            let sp = sp.clone();
            async move {
                let hooks = self.flush_hooks(guard.take_wait_us());
                let sent = match sp {
                    Some(sp) => {
                        let escaped = sp.replace('\'', "''");
                        format!(
                            "BEGIN; SELECT set_config('search_path', '{escaped}', true); {sql}; COMMIT;"
                        )
                    }
                    None => sql.to_string(),
                };
                let started = Instant::now();
                let res = match guard.conn_or_err() {
                    Ok(conn) => {
                        let res = conn.execute_simple(&sent).await;
                        if res.is_err() && (conn.tx_status() == b'E' || conn.tx_status() == b'T') {
                            let _ = conn.execute_simple("ROLLBACK").await;
                        }
                        res
                    }
                    Err(e) => Err(e),
                };
                emit_simple_flush(&hooks, &sent, started, res.as_ref().err());
                (guard, res)
            }
        })
        .await
    }

    async fn run_compiled_on_guard(
        &self,
        guard: &mut PooledConn,
        query: &CompiledQuery,
    ) -> Result<QueryResult, WireError> {
        let hooks = self.flush_hooks(guard.take_wait_us());
        let sp = pooler_search_path_guc(self.config());
        let conn = guard.conn_or_err()?;
        if sp.is_some() || query.statement_timeout_ms.is_some() {
            let mut batch = Vec::with_capacity(5);
            batch.push(control_query("BEGIN".to_string()));
            if let Some(sp) = sp {
                batch.push(set_local_search_path_query(sp));
            }
            if let Some(ms) = query.statement_timeout_ms {
                batch.push(set_local_statement_timeout_query(ms));
            }
            let target_idx = batch.len();
            batch.push(query.clone());
            batch.push(control_query("COMMIT".to_string()));
            match conn.query_pipeline(&batch, &hooks).await {
                Ok(mut results) => {
                    let needs_text_retry = query.is_safe_to_cache_prepared
                        && {
                            let s = query.sql.trim_start();
                            s.starts_with("SELECT") || s.starts_with("WITH")
                        }
                        && results[target_idx]
                            .columns
                            .iter()
                            .any(|c| c.format == 1 && !is_binary_supported_oid(c.pg_oid));
                    if needs_text_retry {
                        let mut retried = conn.query_pipeline(&batch, &hooks).await?;
                        Ok(retried.remove(target_idx))
                    } else {
                        Ok(results.remove(target_idx))
                    }
                }
                Err(err) => {
                    if conn.tx_status() == b'E' || conn.tx_status() == b'T' {
                        let _ = conn.execute_simple("ROLLBACK").await;
                    }
                    if err.is_stale_plan() {
                        let mut retried = conn.query_pipeline(&batch, &hooks).await?;
                        return Ok(retried.remove(target_idx));
                    }
                    Err(err)
                }
            }
        } else {
            conn.query_compiled(query, &hooks).await
        }
    }

    pub async fn query_compiled(&self, query: &CompiledQuery) -> Result<QueryResult, WireError> {
        self.with_reused_retry(|mut guard| async move {
            let res = self.run_compiled_on_guard(&mut guard, query).await;
            (guard, res)
        })
        .await
    }

    pub async fn query_pipeline(
        &self,
        queries: &[CompiledQuery],
    ) -> Result<Vec<QueryResult>, WireError> {
        if queries.is_empty() {
            return Ok(Vec::new());
        }
        let sp = pooler_search_path_guc(self.config());
        self.with_reused_retry(|mut guard| {
            let sp = sp.clone();
            async move {
                let hooks = self.flush_hooks(guard.take_wait_us());
                let res = match guard.conn_or_err() {
                    Ok(conn) => {
                        if let Some(sp) = sp {
                            let mut batch = Vec::with_capacity(queries.len() + 3);
                            batch.push(control_query("BEGIN".to_string()));
                            batch.push(set_local_search_path_query(sp));
                            batch.extend(queries.iter().cloned());
                            batch.push(control_query("COMMIT".to_string()));
                            match conn.query_pipeline(&batch, &hooks).await {
                                Ok(mut results) => {
                                    results.pop();
                                    Ok(results.split_off(2))
                                }
                                Err(err) => {
                                    if conn.tx_status() == b'E' || conn.tx_status() == b'T' {
                                        let _ = conn.execute_simple("ROLLBACK").await;
                                    }
                                    Err(err)
                                }
                            }
                        } else {
                            conn.query_pipeline(queries, &hooks).await
                        }
                    }
                    Err(e) => Err(e),
                };
                (guard, res)
            }
        })
        .await
    }

    pub async fn explain_compiled(
        &self,
        query: &CompiledQuery,
        disable_seqscan: bool,
        analyze: bool,
        buffers: bool,
    ) -> Result<String, WireError> {
        self.with_conn(|mut guard| async move {
            let res = match guard.conn_or_err() {
                Ok(conn) => {
                    conn.explain_compiled(query, disable_seqscan, analyze, buffers)
                        .await
                }
                Err(e) => Err(e),
            };
            (guard, res)
        })
        .await
    }

    /// Stream `COPY (...) TO STDOUT (FORMAT BINARY)` into chunked Arrow `RecordBatch`es.
    pub async fn copy_to_arrow(
        &self,
        copy_sql: &str,
        columns: &[(String, PgType)],
        batch_size: usize,
    ) -> Result<(Arc<Schema>, Vec<RecordBatch>), WireError> {
        let sp = pooler_search_path_guc(self.config());
        self.with_conn(|mut guard| async move {
            let res = match guard.conn_or_err() {
                Ok(conn) => {
                    if let Some(sp) = sp {
                        let escaped = sp.replace('\'', "''");
                        let begin =
                            format!("BEGIN; SELECT set_config('search_path', '{escaped}', true);");
                        if let Err(err) = conn.execute_simple(&begin).await {
                            return (guard, Err(err));
                        }
                        let res = conn.copy_to_arrow(copy_sql, columns, batch_size).await;
                        let end = if res.is_ok() { "COMMIT" } else { "ROLLBACK" };
                        if let Err(err) = conn.execute_simple(end).await {
                            return (guard, res.and(Err(err)));
                        }
                        res
                    } else {
                        conn.copy_to_arrow(copy_sql, columns, batch_size).await
                    }
                }
                Err(e) => Err(e),
            };
            (guard, res)
        })
        .await
    }

    /// Stream Arrow `RecordBatch`es into PostgreSQL via `COPY ... FROM STDIN`.
    pub async fn copy_from_arrow(
        &self,
        copy_sql: &str,
        col_types: &[PgType],
        batches: &[RecordBatch],
        text_format: bool,
        requires_pg19: bool,
    ) -> Result<u64, WireError> {
        let sp = pooler_search_path_guc(self.config());
        self.with_conn(|mut guard| async move {
            let res = match guard.conn_or_err() {
                Ok(conn) => {
                    if let Some(sp) = sp {
                        let escaped = sp.replace('\'', "''");
                        let begin =
                            format!("BEGIN; SELECT set_config('search_path', '{escaped}', true);");
                        if let Err(err) = conn.execute_simple(&begin).await {
                            return (guard, Err(err));
                        }
                        let res = conn
                            .copy_from_arrow(
                                copy_sql,
                                col_types,
                                batches,
                                text_format,
                                requires_pg19,
                            )
                            .await;
                        let end = if res.is_ok() { "COMMIT" } else { "ROLLBACK" };
                        if let Err(err) = conn.execute_simple(end).await {
                            return (guard, res.and(Err(err)));
                        }
                        res
                    } else {
                        conn.copy_from_arrow(
                            copy_sql,
                            col_types,
                            batches,
                            text_format,
                            requires_pg19,
                        )
                        .await
                    }
                }
                Err(e) => Err(e),
            };
            (guard, res)
        })
        .await
    }

    /// Open a dedicated `LISTEN` connection subscribed to `channels` (direct mode only).
    pub async fn listen(&self, channels: &[String]) -> Result<PgListener, WireError> {
        PgListener::connect(self.config(), channels).await
    }

    pub async fn begin(&self, mut options: TxOptions) -> Result<PgTx, WireError> {
        apply_pooler_search_path(self.config(), &mut options);
        let mut guard = self.acquire().await?;
        let hooks = self.flush_hooks(guard.take_wait_us());
        Ok(PgTx::new(guard, hooks, options))
    }
}

/// Report a simple-protocol statement (`CREATE INDEX CONCURRENTLY`, schema DDL) as one flush, so
/// traces and RTT counters see every round trip, not only extended-protocol pipelines.
fn emit_simple_flush(hooks: &FlushHooks, sql: &str, started: Instant, err: Option<&WireError>) {
    let wall_us = u64::try_from(started.elapsed().as_micros()).unwrap_or(u64::MAX);
    hooks.emit_result(
        FlushSummary {
            stmt_count: 1,
            hits: 0,
            bytes_sent: sql.len(),
            bytes_recv: 0,
            wall_us,
            err,
        },
        || {
            vec![ExecutedStmt {
                sql: sql.to_string(),
                op_tag: None,
                shape_hash: 0,
                prepared_hit: false,
                rows: 0,
                rows_affected: 0,
            }]
        },
    );
}
