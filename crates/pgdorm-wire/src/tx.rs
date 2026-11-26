//! Pinned PostgreSQL transaction (`PgTx`) with 0-RTT pipelined `BEGIN` + RLS `SET LOCAL`
//! and guarded `SAVEPOINT` support (preventing PostgreSQL's 64-SubXact overflow cliff).

use pgdorm_compiler::CompiledQuery;
use pgdorm_ir::{PgType, Value};

use crate::error::WireError;
use crate::observer::TraceRecorder;
use crate::pool::PooledConn;
use crate::row::QueryResult;

/// Transaction isolation level.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum IsolationLevel {
    ReadCommitted,
    RepeatableRead,
    Serializable,
}

impl IsolationLevel {
    pub const fn as_sql(self) -> &'static str {
        match self {
            IsolationLevel::ReadCommitted => "READ COMMITTED",
            IsolationLevel::RepeatableRead => "REPEATABLE READ",
            IsolationLevel::Serializable => "SERIALIZABLE",
        }
    }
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

/// Active PostgreSQL transaction pinned to a single physical `PgConn`.
pub struct PgTx {
    conn: Option<PooledConn>,
    observer: Option<TraceRecorder>,
    options: TxOptions,
    started: bool,
    finished: bool,
    savepoint_counter: usize,
}

impl PgTx {
    pub(crate) fn new(
        conn: PooledConn,
        observer: Option<TraceRecorder>,
        options: TxOptions,
    ) -> Self {
        Self {
            conn: Some(conn),
            observer,
            options,
            started: false,
            finished: false,
            savepoint_counter: 0,
        }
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
        preamble.push(CompiledQuery {
            sql: begin_sql,
            shape_hash: 0,
            param_types: Vec::new(),
            params: Vec::new(),
            is_safe_to_cache_prepared: false,
            requires_pg19: false,
        });

        for (k, v) in &self.options.local_settings {
            preamble.push(CompiledQuery {
                sql: "SELECT set_config($1, $2, true)".to_string(),
                shape_hash: 0x5E7_C0AF_1600_0001,
                param_types: vec![PgType::Text, PgType::Text],
                params: vec![Value::Text(k.clone()), Value::Text(v.clone())],
                is_safe_to_cache_prepared: true,
                requires_pg19: false,
            });
        }
        preamble
    }

    async fn ensure_started(&mut self) -> Result<(), WireError> {
        if self.started {
            return Ok(());
        }
        let preamble = self.build_preamble();
        let observer = self.observer.clone();
        self.started = true;
        let conn = self.conn_mut()?;
        conn.query_pipeline(&preamble, observer.as_ref()).await?;
        Ok(())
    }

    fn conn_mut(&mut self) -> Result<&mut crate::conn::PgConn, WireError> {
        self.conn
            .as_mut()
            .and_then(|c| c.conn_mut())
            .ok_or_else(|| WireError::Protocol("transaction already finished".into()))
    }

    /// Execute `queries` in a single 1-RTT pipeline on this pinned connection.
    ///
    /// If `BEGIN` + `local_settings` have not yet been sent, they are fused directly into
    /// this same Wave 1 flush (0 extra RTTs for `BEGIN` or RLS `SET LOCAL`!).
    /// If `commit` is `true`, `COMMIT` is also fused into the very same 1-RTT flush.
    pub async fn query_pipeline(
        &mut self,
        queries: &[CompiledQuery],
        commit: bool,
    ) -> Result<Vec<QueryResult>, WireError> {
        if queries.is_empty() && !commit {
            return Ok(Vec::new());
        }
        let observer = self.observer.clone();
        let mut combined = Vec::new();
        let preamble_len = if !self.started {
            let preamble = self.build_preamble();
            let len = preamble.len();
            combined.extend(preamble);
            // Mark started before flushing so a mid-batch error triggers ROLLBACK on cleanup.
            self.started = true;
            len
        } else {
            0
        };
        combined.extend_from_slice(queries);
        if commit {
            combined.push(CompiledQuery {
                sql: "COMMIT".to_string(),
                shape_hash: 0,
                param_types: Vec::new(),
                params: Vec::new(),
                is_safe_to_cache_prepared: false,
                requires_pg19: false,
            });
        }

        let conn = self.conn_mut()?;
        let mut results = conn.query_pipeline(&combined, observer.as_ref()).await?;
        if commit {
            results.pop();
            self.finished = true;
            self.conn.take();
        }
        Ok(results.split_off(preamble_len))
    }

    /// Execute a single compiled query inside this pinned transaction (pipelining lazy `BEGIN`
    /// + `local_settings` into the same 1 RTT if this is the first statement!).
    pub async fn query_compiled(
        &mut self,
        query: &CompiledQuery,
    ) -> Result<QueryResult, WireError> {
        let mut results = self
            .query_pipeline(std::slice::from_ref(query), false)
            .await?;
        Ok(results.remove(0))
    }

    /// Execute a raw query returning decoded rows (used for diagnostics / `pg_stat_statements`).
    pub async fn query_raw(&mut self, sql: &str) -> Result<QueryResult, WireError> {
        let q = CompiledQuery {
            sql: sql.to_string(),
            shape_hash: 0,
            param_types: Vec::new(),
            params: Vec::new(),
            is_safe_to_cache_prepared: false,
            requires_pg19: false,
        };
        self.query_compiled(&q).await
    }

    /// Create a deterministic `SAVEPOINT sp_N`, enforcing the 64-SubXact guardrail.
    pub async fn savepoint(&mut self) -> Result<String, WireError> {
        if self.savepoint_counter >= self.options.max_savepoints {
            return Err(WireError::SubtransactionLimit {
                limit: self.options.max_savepoints,
            });
        }
        self.ensure_started().await?;
        self.savepoint_counter += 1;
        let name = format!("sp_{}", self.savepoint_counter);
        let observer = self.observer.clone();
        let q = CompiledQuery {
            sql: format!("SAVEPOINT {name}"),
            shape_hash: 0,
            param_types: Vec::new(),
            params: Vec::new(),
            is_safe_to_cache_prepared: false,
            requires_pg19: false,
        };
        let conn = self.conn_mut()?;
        conn.query_pipeline(&[q], observer.as_ref()).await?;
        Ok(name)
    }

    pub async fn release_savepoint(&mut self, name: &str) -> Result<(), WireError> {
        let observer = self.observer.clone();
        let q = CompiledQuery {
            sql: format!("RELEASE SAVEPOINT {name}"),
            shape_hash: 0,
            param_types: Vec::new(),
            params: Vec::new(),
            is_safe_to_cache_prepared: false,
            requires_pg19: false,
        };
        let conn = self.conn_mut()?;
        conn.query_pipeline(&[q], observer.as_ref()).await?;
        Ok(())
    }

    pub async fn rollback_to_savepoint(&mut self, name: &str) -> Result<(), WireError> {
        let observer = self.observer.clone();
        let batch = [
            CompiledQuery {
                sql: format!("ROLLBACK TO SAVEPOINT {name}"),
                shape_hash: 0,
                param_types: Vec::new(),
                params: Vec::new(),
                is_safe_to_cache_prepared: false,
                requires_pg19: false,
            },
            CompiledQuery {
                sql: format!("RELEASE SAVEPOINT {name}"),
                shape_hash: 0,
                param_types: Vec::new(),
                params: Vec::new(),
                is_safe_to_cache_prepared: false,
                requires_pg19: false,
            },
        ];
        let conn = self.conn_mut()?;
        conn.query_pipeline(&batch, observer.as_ref()).await?;
        Ok(())
    }

    pub async fn commit(&mut self) -> Result<(), WireError> {
        if self.finished {
            return Ok(());
        }
        self.finished = true;
        if self.started {
            let observer = self.observer.clone();
            let commit_q = CompiledQuery {
                sql: "COMMIT".to_string(),
                shape_hash: 0,
                param_types: Vec::new(),
                params: Vec::new(),
                is_safe_to_cache_prepared: false,
                requires_pg19: false,
            };
            if let Some(c) = self.conn.as_mut().and_then(|g| g.conn_mut()) {
                c.query_pipeline(&[commit_q], observer.as_ref()).await?;
            }
        }
        self.conn.take();
        Ok(())
    }

    pub async fn rollback(&mut self) -> Result<(), WireError> {
        if self.finished {
            return Ok(());
        }
        self.finished = true;
        if self.started {
            if let Some(c) = self.conn.as_mut().and_then(|g| g.conn_mut()) {
                let res = c.execute_simple("ROLLBACK").await;
                if res.is_err() {
                    if let Some(g) = self.conn.as_mut() {
                        g.discard();
                    }
                }
            }
        }
        self.conn.take();
        Ok(())
    }
}
