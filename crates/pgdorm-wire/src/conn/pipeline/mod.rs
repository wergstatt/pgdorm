//! Extended Query pipeline execution (`1-RTT Sync`), LRU prepared-statement recovery, and EXPLAIN.

mod encode;
mod execute;

use pgdorm_compiler::{compile_explain_opts, CompiledQuery};
use pgdorm_ir::Value;

use crate::config::PoolMode;
use crate::conn::PgConn;
use crate::error::WireError;
use crate::observer::FlushHooks;
use crate::row::QueryResult;

pub(crate) use encode::{overlay_result_formats, BatchBufs, PreparedBind};
pub(crate) use execute::collect_text_fallback_queries;
pub(super) use execute::PipelineResponses;

fn extract_explain_json(qr: &QueryResult) -> Result<String, WireError> {
    let row = qr
        .rows
        .first()
        .ok_or_else(|| WireError::Protocol("EXPLAIN returned no rows".into()))?;
    match row.decode_col(0)? {
        Value::Text(json) | Value::Json(json) => Ok(json),
        other => Err(WireError::Codec(format!(
            "expected EXPLAIN JSON text, got {other:?}"
        ))),
    }
}

pub(crate) fn is_drop_table_sql(sql: &str) -> bool {
    crate::conn::sql_lex::matches_leading_keywords(sql, &["DROP", "TABLE"])
}

pub(crate) fn is_read_only_select_sql(sql: &str) -> bool {
    crate::conn::sql_lex::is_read_only_query_sql(sql)
}

impl PgConn {
    pub(crate) fn check_query_capabilities(&self, query: &CompiledQuery) -> Result<(), WireError> {
        if query.requires_pg19 && !self.capabilities.is_pg19_or_newer() {
            return Err(WireError::UnsupportedFeature {
                feature: "PostgreSQL 19 SQL feature (e.g. ON CONFLICT DO SELECT)",
                required_major: 19,
                actual: self.capabilities.server_version_num(),
            });
        }
        Ok(())
    }

    /// Collect and apply cache evictions after a `0A000` (stale plan) or `26000` (`DEALLOCATE ALL`)
    /// error, pinning affected shapes to unnamed `""` under `PoolMode::Transaction` so PgBouncer
    /// 1.21+ does not re-hit a stale backend `PGBOUNCER_N` plan.
    pub(crate) fn evict_stale_plan_entries<'a>(
        &mut self,
        queries: impl IntoIterator<Item = &'a CompiledQuery>,
        err: &WireError,
    ) -> (Vec<String>, bool, bool) {
        let is_deallocated_all = matches!(
            err,
            WireError::Postgres(pg) if pg.sqlstate == "26000"
        );
        let mut evicted = false;
        let mut to_close = Vec::new();
        if is_deallocated_all {
            self.pending_close_stmts.clear();
            if !self.stmt_cache.is_empty() {
                self.stmt_cache.clear();
                evicted = true;
            }
        } else {
            for q in queries {
                if self.prepared_statements && q.is_safe_to_cache_prepared {
                    let oids: Vec<u32> = q.param_types.iter().map(|t| t.pg_oid()).collect();
                    let key = (q.shape_hash, oids);
                    if self.pool_mode == PoolMode::Transaction {
                        self.unnamed_pinned.insert(key.clone());
                    }
                    if let Some(old) = self.stmt_cache.pop(&key) {
                        to_close.push(old.name);
                        evicted = true;
                    }
                }
            }
        }
        (to_close, evicted, is_deallocated_all)
    }

    pub(crate) fn queue_close_evicted_statements(&mut self, names: Vec<String>) {
        self.pending_close_stmts.extend(names);
    }

    /// Run `EXPLAIN (FORMAT JSON...)` inside a rolled-back transaction, optionally setting
    /// `SET LOCAL enable_seqscan = off` and transaction-local `search_path`, pipelined into 1 RTT.
    pub async fn explain_compiled(
        &mut self,
        query: &CompiledQuery,
        disable_seqscan: bool,
        analyze: bool,
        buffers: bool,
        generic_plan: bool,
        search_path: Option<&str>,
    ) -> Result<String, WireError> {
        let explain_q = compile_explain_opts(query, analyze, buffers, generic_plan);
        if generic_plan {
            let mut sql = String::from("BEGIN;");
            if let Some(sp) = search_path {
                let escaped = sp.replace('\'', "''");
                sql.push_str(" SELECT set_config('search_path', '");
                sql.push_str(&escaped);
                sql.push_str("', true);");
            }
            if disable_seqscan {
                sql.push_str(" SET LOCAL enable_seqscan = off;");
            }
            sql.push(' ');
            sql.push_str(&explain_q.sql);
            if !explain_q.sql.trim_end().ends_with(';') {
                sql.push(';');
            }
            sql.push_str(" ROLLBACK;");
            let res = self.query_simple_scalar(&sql).await;
            if res.is_err() && (self.tx_status == b'E' || self.tx_status == b'T') {
                let _ = self.execute_simple("ROLLBACK;").await;
            }
            return res;
        }
        let mut batch = Vec::with_capacity(5);
        batch.push(crate::tx::control_query("BEGIN".to_string()));
        if let Some(sp) = search_path {
            batch.push(crate::conn::set_local_search_path_query(sp.to_owned()));
        }
        if disable_seqscan {
            batch.push(crate::tx::control_query(
                "SET LOCAL enable_seqscan = off".to_string(),
            ));
        }
        let explain_idx = batch.len();
        batch.push(explain_q);
        batch.push(crate::tx::control_query("ROLLBACK".to_string()));
        let results = self
            .query_pipeline_with_rollback(&batch, &FlushHooks::default(), true)
            .await?;
        extract_explain_json(&results[explain_idx])
    }

    pub(crate) async fn explain_in_tx(
        &mut self,
        preamble: &[CompiledQuery],
        query: &CompiledQuery,
        disable_seqscan: bool,
        analyze: bool,
        buffers: bool,
        generic_plan: bool,
    ) -> Result<String, WireError> {
        let explain_q = compile_explain_opts(query, analyze, buffers, generic_plan);
        if generic_plan {
            if !preamble.is_empty() {
                self.query_pipeline(preamble, &FlushHooks::default())
                    .await?;
            }
            let mut sql = String::from("SAVEPOINT _pgdorm_explain;");
            if disable_seqscan {
                sql.push_str(" SET LOCAL enable_seqscan = off;");
            }
            sql.push(' ');
            sql.push_str(&explain_q.sql);
            if !explain_q.sql.trim_end().ends_with(';') {
                sql.push(';');
            }
            sql.push_str(
                " ROLLBACK TO SAVEPOINT _pgdorm_explain; RELEASE SAVEPOINT _pgdorm_explain;",
            );
            let res = self.query_simple_scalar(&sql).await;
            if res.is_err() && (self.tx_status == b'E' || self.tx_status == b'T') {
                let _ = self
                    .execute_simple(
                        "ROLLBACK TO SAVEPOINT _pgdorm_explain; RELEASE SAVEPOINT _pgdorm_explain;",
                    )
                    .await;
            }
            return res;
        }
        let mut batch = Vec::with_capacity(preamble.len() + 5);
        batch.extend(preamble.iter().cloned());
        batch.push(crate::tx::control_query(
            "SAVEPOINT _pgdorm_explain".to_string(),
        ));
        if disable_seqscan {
            batch.push(crate::tx::control_query(
                "SET LOCAL enable_seqscan = off".to_string(),
            ));
        }
        let explain_idx = batch.len();
        batch.push(explain_q);
        batch.push(crate::tx::control_query(
            "ROLLBACK TO SAVEPOINT _pgdorm_explain".to_string(),
        ));
        batch.push(crate::tx::control_query(
            "RELEASE SAVEPOINT _pgdorm_explain".to_string(),
        ));
        let res = self.query_pipeline(&batch, &FlushHooks::default()).await;
        match res {
            Ok(results) => extract_explain_json(&results[explain_idx]),
            Err(err) => {
                if self.tx_status == b'E' || self.tx_status == b'T' {
                    let _ = self
                        .execute_simple(
                            "ROLLBACK TO SAVEPOINT _pgdorm_explain; RELEASE SAVEPOINT _pgdorm_explain;",
                        )
                        .await;
                }
                Err(err)
            }
        }
    }
}

#[cfg(test)]
mod unit_tests {
    use super::{is_drop_table_sql, is_read_only_select_sql};

    #[test]
    fn identifies_drop_table_with_comments_whitespace_and_word_boundaries() {
        for sql in [
            "DROP TABLE t",
            "drop table if exists dorm.room",
            "DROP\tTABLE\ndorm.room",
            "DROP TABLE;",
            "-- note\nDROP TABLE t",
            "/* outer /* inner */ */ DROP /* mid */ TABLE t",
        ] {
            assert!(is_drop_table_sql(sql), "{sql:?}");
        }
        for sql in [
            "DROP TABLE_audit",
            "DROP TABLESPACE ts",
            "DROP_TABLE t",
            "CREATE TABLE drop_table_audit (id int)",
            r#"CREATE TABLE "DROP TABLE" (id int)"#,
            r#""DROP TABLE""#,
            r#""DROP" TABLE t"#,
            r#"DROP "TABLE" t"#,
            "SELECT 'DROP TABLE t'",
            "/* DROP TABLE t */ SELECT 1",
            "-- DROP TABLE t",
            "DROP",
            "",
        ] {
            assert!(!is_drop_table_sql(sql), "{sql:?}");
        }
    }

    #[test]
    fn delegates_read_only_select_guard_to_sql_lex() {
        assert!(is_read_only_select_sql("/* op:list */ SELECT 1"));
        assert!(!is_read_only_select_sql(
            "WITH w AS (UPDATE t SET x = 1 RETURNING *) SELECT * FROM w"
        ));
    }
}
