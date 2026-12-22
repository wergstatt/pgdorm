//! Simple query protocol helpers, backend message parsers, search_path formatting, and spawning.

use std::time::Duration;

use fallible_iterator::FallibleIterator;
use pgdorm_compiler::CompiledQuery;
use postgres_protocol::message::backend::{ErrorResponseBody, Message, RowDescriptionBody};
use postgres_protocol::message::frontend;

use crate::config::{LoadBalanceHosts, PgConfig, PgHost, PoolMode, TargetSessionAttrs};
use crate::conn::{sql_lex, PgConn};
use crate::error::{PgError, WireError};
use crate::row::ColumnMeta;
use crate::transport::send_cancel_request_to_host;
use crate::tx::TxOptions;

impl PgConn {
    /// Execute a simple-protocol `'Q'` query, draining until `ReadyForQuery` while invoking
    /// `on_msg` for non-error, non-RFQ backend messages and surfacing the first `ErrorResponse`.
    pub(crate) async fn run_simple_query(
        &mut self,
        sql: &str,
        mut on_msg: impl FnMut(Message) -> Result<(), WireError>,
    ) -> Result<(), WireError> {
        self.drain_pending_reply().await?;
        self.write_buf.clear();
        frontend::query(sql, &mut self.write_buf)?;
        self.flush_write().await?;

        let mut pg_err: Option<WireError> = None;
        let mut handler_err: Option<WireError> = None;
        loop {
            match self.read_message().await? {
                Message::ReadyForQuery(rfq) => {
                    self.mark_ready(rfq.status());
                    break;
                }
                Message::ErrorResponse(err) if pg_err.is_none() => {
                    let mut parsed = parse_pg_error(&err);
                    if let WireError::Postgres(ref mut pg) = parsed {
                        pg.sql = Some(sql.to_owned());
                    }
                    pg_err = Some(parsed);
                }
                other if handler_err.is_none() => {
                    if let Err(err) = on_msg(other) {
                        handler_err = Some(err);
                    }
                }
                _ => {}
            }
        }
        if let Some(err) = handler_err {
            return Err(err);
        }
        if let Some(err) = pg_err {
            return Err(err);
        }
        Ok(())
    }

    /// Execute a simple SQL query with no bind parameters and return column 0 of the last row.
    pub(crate) async fn query_simple_scalar(&mut self, sql: &str) -> Result<String, WireError> {
        let mut out: Option<String> = None;
        self.run_simple_query(sql, |msg| {
            if let Message::DataRow(dr) = msg {
                if let Ok(Some(Some(range))) = dr.ranges().next() {
                    out = Some(String::from_utf8_lossy(&dr.buffer()[range]).into_owned());
                }
            }
            Ok(())
        })
        .await?;
        out.ok_or_else(|| WireError::Protocol(format!("query returned no rows: {sql}")))
    }

    pub(crate) async fn check_show_on(&mut self, guc: &str) -> Result<bool, WireError> {
        let sql = format!("SHOW {guc}");
        Ok(self
            .query_simple_scalar(&sql)
            .await?
            .trim()
            .eq_ignore_ascii_case("on"))
    }

    pub(crate) async fn query_backend_pid(&mut self) -> Result<i32, WireError> {
        let raw = self.query_simple_scalar("SELECT pg_backend_pid()").await?;
        raw.trim()
            .parse::<i32>()
            .map_err(|e| WireError::Protocol(format!("invalid pg_backend_pid() {raw:?}: {e}")))
    }

    /// Return `Some((backend_key_pid, server_pid))` whenever `BackendKeyData` was received during
    /// startup so callers can compare `BackendKeyData.pid` against `pg_backend_pid()`.
    pub(crate) async fn probe_pooler_pid(&mut self) -> Result<Option<(i32, i32)>, WireError> {
        let Some((key_pid, _)) = self.backend_key else {
            return Ok(None);
        };
        let server_pid = self.query_backend_pid().await?;
        Ok(Some((key_pid, server_pid)))
    }

    pub(super) async fn check_session_attrs(
        mut conn: Self,
        config: &PgConfig,
        standby_fallback: &mut Option<Self>,
    ) -> Result<Option<Self>, WireError> {
        let reject = match config.target_session_attrs {
            TargetSessionAttrs::Any => return Ok(Some(conn)),
            TargetSessionAttrs::ReadWrite => {
                match conn.check_show_on("transaction_read_only").await {
                    Ok(false) => return Ok(Some(conn)),
                    Ok(true) => WireError::Protocol(
                        "host is read-only; target_session_attrs=read-write".into(),
                    ),
                    Err(e) => e,
                }
            }
            TargetSessionAttrs::ReadOnly => {
                match conn.check_show_on("transaction_read_only").await {
                    Ok(true) => return Ok(Some(conn)),
                    Ok(false) => WireError::Protocol(
                        "host is read-write; target_session_attrs=read-only".into(),
                    ),
                    Err(e) => e,
                }
            }
            TargetSessionAttrs::Primary => match conn.check_show_on("in_hot_standby").await {
                Ok(false) => return Ok(Some(conn)),
                Ok(true) => WireError::Protocol(
                    "host is in hot standby; target_session_attrs=primary".into(),
                ),
                Err(e) => e,
            },
            TargetSessionAttrs::Standby => match conn.check_show_on("in_hot_standby").await {
                Ok(true) => return Ok(Some(conn)),
                Ok(false) => {
                    WireError::Protocol("host is primary; target_session_attrs=standby".into())
                }
                Err(e) => e,
            },
            TargetSessionAttrs::PreferStandby => {
                match conn.check_show_on("transaction_read_only").await {
                    Ok(true) => return Ok(Some(conn)),
                    Ok(false) => {
                        if standby_fallback.is_none() {
                            *standby_fallback = Some(conn);
                        } else {
                            conn.send_terminate().await;
                        }
                        return Ok(None);
                    }
                    Err(e) => e,
                }
            }
        };
        conn.send_terminate().await;
        Err(reject)
    }

    /// Execute a simple DDL or utility SQL statement (no bind parameters).
    pub async fn execute_simple(&mut self, sql: &str) -> Result<(), WireError> {
        if requires_pg19_simple_sql(sql) && !self.capabilities.is_pg19_or_newer() {
            return Err(WireError::UnsupportedFeature {
                feature: "PostgreSQL 19 DDL feature (REPACK)",
                required_major: 19,
                actual: self.capabilities.server_version_num(),
            });
        }
        self.run_simple_query(sql, |_| Ok(())).await
    }
}

pub(crate) fn parse_row_description(
    desc: &RowDescriptionBody,
) -> Result<Vec<ColumnMeta>, WireError> {
    let mut cols = Vec::new();
    let mut fields = desc.fields();
    while let Some(field) = fields
        .next()
        .map_err(|e| WireError::Protocol(format!("RowDescription error: {e}")))?
    {
        cols.push(ColumnMeta {
            name: field.name().to_owned(),
            pg_oid: field.type_oid(),
            format: field.format(),
        });
    }
    Ok(cols)
}

pub(crate) fn parse_pg_error(err: &ErrorResponseBody) -> WireError {
    let mut pg = PgError {
        sqlstate: String::from("XX000"),
        message: String::from("unknown PostgreSQL error"),
        detail: None,
        hint: None,
        schema: None,
        table: None,
        column: None,
        constraint: None,
        position: None,
        context: None,
        routine: None,
        stmt_index: None,
        op_tag: None,
        sql: None,
    };
    let mut fields = err.fields();
    while let Ok(Some(field)) = fields.next() {
        let val = || String::from_utf8_lossy(field.value_bytes()).into_owned();
        match field.type_() {
            b'C' => pg.sqlstate = val(),
            b'M' => pg.message = val(),
            b'D' => pg.detail = Some(val()),
            b'H' => pg.hint = Some(val()),
            b's' => pg.schema = Some(val()),
            b't' => pg.table = Some(val()),
            b'c' => pg.column = Some(val()),
            b'n' => pg.constraint = Some(val()),
            b'P' => pg.position = val().parse::<u32>().ok(),
            b'W' => pg.context = Some(val()),
            b'R' => pg.routine = Some(val()),
            _ => {}
        }
    }
    WireError::Postgres(Box::new(pg))
}

pub fn parse_command_tag_rows(tag: &str) -> u64 {
    tag.rsplit(' ')
        .next()
        .and_then(|n| n.parse::<u64>().ok())
        .unwrap_or(0)
}

/// Fire a best-effort out-of-band PostgreSQL `CancelRequest` on a short-lived socket so a
/// cancelled query does not keep consuming server resources after the client drops its future.
pub(crate) fn spawn_cancel_request(host: PgHost, process_id: i32, secret_key: i32) {
    if let Ok(handle) = tokio::runtime::Handle::try_current() {
        handle.spawn(async move {
            let _ = tokio::time::timeout(
                Duration::from_secs(2),
                send_cancel_request_to_host(&host, process_id, secret_key),
            )
            .await;
        });
    }
}

/// Send a best-effort PostgreSQL `Terminate ('X')` frame when an idle connection is closed or evicted.
pub(crate) fn spawn_terminate(mut conn: PgConn) {
    if conn.is_in_flight() || conn.write_dirty {
        return;
    }
    if let Ok(handle) = tokio::runtime::Handle::try_current() {
        handle.spawn(async move {
            let _ = tokio::time::timeout(Duration::from_millis(500), conn.send_terminate()).await;
        });
    }
}

pub(super) fn host_connect_order(len: usize, policy: LoadBalanceHosts) -> Vec<usize> {
    use std::collections::hash_map::RandomState;
    use std::hash::BuildHasher;

    let mut order: Vec<usize> = (0..len).collect();
    if policy == LoadBalanceHosts::Random && len > 1 {
        let hasher = RandomState::new();
        for i in (1..len).rev() {
            let r = hasher.hash_one(i as u64);
            let j = (r as usize) % (i + 1);
            order.swap(i, j);
        }
    }
    order
}

pub(crate) fn format_config_search_path_option(config: &PgConfig) -> Option<String> {
    if !config.search_path_schemas.is_empty() {
        let joined = config
            .search_path_schemas
            .iter()
            .map(|s| pgdorm_ir::quote_ident(s))
            .collect::<Vec<_>>()
            .join(", ");
        let escaped = joined.replace('\\', "\\\\").replace(' ', "\\ ");
        return Some(format!("-c search_path={escaped}"));
    }
    config.search_path.as_deref().map(format_search_path_option)
}

pub(crate) fn format_search_path_option(search_path: &str) -> String {
    let escaped = search_path
        .replace('\\', "\\\\")
        .replace('"', "\"\"")
        .replace(' ', "\\ ");
    format!("-c search_path=\"{escaped}\",public")
}

pub(crate) fn pooler_search_path_guc(config: &PgConfig) -> Option<String> {
    if config.pool_mode != PoolMode::Transaction {
        return None;
    }
    if !config.search_path_schemas.is_empty() {
        Some(
            config
                .search_path_schemas
                .iter()
                .map(|s| pgdorm_ir::quote_ident(s))
                .collect::<Vec<_>>()
                .join(", "),
        )
    } else {
        config.search_path.as_deref().map(pgdorm_ir::quote_ident)
    }
}

pub(crate) fn format_host_label(host: &PgHost) -> String {
    match host {
        PgHost::Tcp { host, port } => format!("{host}:{port}"),
        PgHost::Unix { dir, port } => crate::config::format_unix_socket_addr(dir, *port),
    }
}

pub(crate) fn set_local_search_path_query(guc: String) -> CompiledQuery {
    crate::tx::set_local_setting_query("search_path".to_owned(), guc)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum SimpleExecMode {
    Normal,
    Bare,
}

pub(crate) fn requires_pg19_simple_sql(sql: &str) -> bool {
    sql_lex::matches_leading_keywords(sql, &["REPACK"])
}

fn is_bare_leading_stmt(sql: &str) -> bool {
    let mut scanner = sql_lex::SqlScanner::new(sql);
    let Some(first) = scanner.next_token() else {
        return true;
    };
    let sql_lex::SqlToken::Word(word) = first else {
        return false;
    };
    if ["BEGIN", "COMMIT", "ROLLBACK", "REPACK"]
        .iter()
        .any(|kw| word.eq_ignore_ascii_case(kw))
    {
        return true;
    }
    (word.eq_ignore_ascii_case("CREATE") || word.eq_ignore_ascii_case("DROP"))
        && matches!(
            scanner.next_token(),
            Some(sql_lex::SqlToken::Word(second)) if second.eq_ignore_ascii_case("DATABASE")
        )
}

pub(crate) fn classify_simple_exec(sql: &str) -> SimpleExecMode {
    if is_bare_leading_stmt(sql) || sql_lex::contains_any_keyword(sql, &["VACUUM", "CONCURRENTLY"])
    {
        return SimpleExecMode::Bare;
    }
    SimpleExecMode::Normal
}

pub(crate) fn apply_pooler_search_path(config: &PgConfig, options: &mut TxOptions) {
    if options
        .local_settings
        .iter()
        .any(|(k, _)| k == "search_path")
    {
        return;
    }
    if let Some(val) = pooler_search_path_guc(config) {
        options
            .local_settings
            .insert(0, ("search_path".to_owned(), val));
    }
}
