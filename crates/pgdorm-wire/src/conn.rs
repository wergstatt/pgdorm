//! Single PostgreSQL v3 binary connection with SCRAM-SHA-256 auth and LRU statement cache.

use std::num::NonZeroUsize;
use std::sync::Arc;

use bytes::BytesMut;
use fallible_iterator::FallibleIterator;
use lru::LruCache;
use pgdorm_compiler::CompiledQuery;
use pgdorm_ir::PgCapabilities;
use postgres_protocol::authentication::md5_hash;
use postgres_protocol::authentication::sasl::{ChannelBinding, ScramSha256, SCRAM_SHA_256};
use postgres_protocol::message::backend::{ErrorResponseBody, Message, RowDescriptionBody};
use postgres_protocol::message::frontend;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpStream;

use crate::codec::encode_value;
use crate::config::PgConfig;
use crate::error::WireError;
use crate::row::{ColumnMeta, PgRow, QueryResult};

const STMT_CACHE_CAPACITY: usize = 256;

#[derive(Clone)]
struct PreparedEntry {
    name: String,
    columns: Arc<Vec<ColumnMeta>>,
}

pub struct PgConn {
    stream: TcpStream,
    read_buf: BytesMut,
    write_buf: BytesMut,
    capabilities: PgCapabilities,
    stmt_cache: LruCache<(u64, Vec<u32>), PreparedEntry>,
    next_stmt_id: u64,
}

impl PgConn {
    pub async fn connect(config: &PgConfig) -> Result<Self, WireError> {
        let stream = TcpStream::connect(config.addr()).await?;
        stream.set_nodelay(true)?;

        let mut conn = Self {
            stream,
            read_buf: BytesMut::with_capacity(8192),
            write_buf: BytesMut::with_capacity(4096),
            capabilities: PgCapabilities::from_version_num(pgdorm_ir::MIN_POSTGRES_VERSION)?,
            stmt_cache: LruCache::new(NonZeroUsize::new(STMT_CACHE_CAPACITY).unwrap()),
            next_stmt_id: 0,
        };
        conn.startup(config).await?;
        Ok(conn)
    }

    pub const fn capabilities(&self) -> PgCapabilities {
        self.capabilities
    }

    async fn startup(&mut self, config: &PgConfig) -> Result<(), WireError> {
        let mut params: Vec<(&str, String)> = vec![
            ("user", config.user.clone()),
            ("database", config.database.clone()),
            ("client_encoding", "UTF8".to_string()),
            ("TimeZone", "UTC".to_string()),
        ];
        if let Some(sp) = &config.search_path {
            params.push(("options", format!("-c search_path=\"{sp}\",public")));
        }

        self.write_buf.clear();
        frontend::startup_message(
            params.iter().map(|(k, v)| (*k, v.as_str())),
            &mut self.write_buf,
        )?;
        self.flush_write().await?;

        let mut scram: Option<ScramSha256> = None;
        let mut server_version_num: Option<u32> = None;

        loop {
            match self.read_message().await? {
                Message::AuthenticationOk => {}
                Message::AuthenticationCleartextPassword => {
                    self.write_buf.clear();
                    frontend::password_message(config.password.as_bytes(), &mut self.write_buf)?;
                    self.flush_write().await?;
                }
                Message::AuthenticationMd5Password(body) => {
                    let hash = md5_hash(
                        config.user.as_bytes(),
                        config.password.as_bytes(),
                        body.salt(),
                    );
                    self.write_buf.clear();
                    frontend::password_message(hash.as_bytes(), &mut self.write_buf)?;
                    self.flush_write().await?;
                }
                Message::AuthenticationSasl(body) => {
                    let mut mechs = body.mechanisms();
                    let mut supports_scram = false;
                    while let Some(m) = mechs
                        .next()
                        .map_err(|e| WireError::Protocol(format!("SASL mech error: {e}")))?
                    {
                        if m == SCRAM_SHA_256 {
                            supports_scram = true;
                            break;
                        }
                    }
                    if !supports_scram {
                        return Err(WireError::Protocol(
                            "server does not offer SCRAM-SHA-256".into(),
                        ));
                    }
                    let state =
                        ScramSha256::new(config.password.as_bytes(), ChannelBinding::unrequested());
                    self.write_buf.clear();
                    frontend::sasl_initial_response(
                        SCRAM_SHA_256,
                        state.message(),
                        &mut self.write_buf,
                    )?;
                    self.flush_write().await?;
                    scram = Some(state);
                }
                Message::AuthenticationSaslContinue(body) => {
                    let state = scram
                        .as_mut()
                        .ok_or_else(|| WireError::Protocol("unexpected SASL continue".into()))?;
                    state.update(body.data())?;
                    self.write_buf.clear();
                    frontend::sasl_response(state.message(), &mut self.write_buf)?;
                    self.flush_write().await?;
                }
                Message::AuthenticationSaslFinal(body) => {
                    let state = scram
                        .as_mut()
                        .ok_or_else(|| WireError::Protocol("unexpected SASL final".into()))?;
                    state.finish(body.data())?;
                }
                Message::ParameterStatus(body) => {
                    if matches!(body.name(), Ok("server_version")) {
                        if let Ok(val) = body.value() {
                            server_version_num = parse_server_version_num(val);
                        }
                    }
                }
                Message::BackendKeyData(_) | Message::NoticeResponse(_) => {}
                Message::ReadyForQuery(_) => break,
                Message::ErrorResponse(err) => return Err(parse_pg_error(&err)),
                _ => {}
            }
        }

        let version = server_version_num.ok_or_else(|| {
            WireError::Protocol("server did not report server_version_num".into())
        })?;
        self.capabilities = PgCapabilities::from_version_num(version)?;
        Ok(())
    }

    /// Execute a simple DDL or utility SQL statement (no bind parameters).
    pub async fn execute_simple(&mut self, sql: &str) -> Result<(), WireError> {
        self.write_buf.clear();
        frontend::query(sql, &mut self.write_buf)?;
        self.flush_write().await?;

        let mut pg_err: Option<WireError> = None;
        loop {
            match self.read_message().await? {
                Message::ReadyForQuery(_) => break,
                Message::ErrorResponse(err) if pg_err.is_none() => {
                    pg_err = Some(parse_pg_error(&err));
                }
                _ => {}
            }
        }
        if let Some(err) = pg_err {
            return Err(err);
        }
        Ok(())
    }

    /// Execute a compiled parameterized query using PostgreSQL binary wire protocol
    /// and per-connection LRU prepared statement caching (with automatic `0A000`/`26000` retry).
    pub async fn query_compiled(
        &mut self,
        query: &CompiledQuery,
    ) -> Result<QueryResult, WireError> {
        let param_oids: Vec<u32> = query.param_types.iter().map(|t| t.pg_oid()).collect();
        let cache_key = (query.shape_hash, param_oids.clone());

        match self.exec_once(query, &param_oids, &cache_key).await {
            Ok(res) => Ok(res),
            Err(err) if err.is_stale_plan() && query.is_safe_to_cache_prepared => {
                // Evict stale cached statement and transparently retry once
                if let Some(old) = self.stmt_cache.pop(&cache_key) {
                    self.close_statement(&old.name).await.ok();
                }
                self.exec_once(query, &param_oids, &cache_key).await
            }
            Err(err) => Err(err),
        }
    }

    async fn exec_once(
        &mut self,
        query: &CompiledQuery,
        param_oids: &[u32],
        cache_key: &(u64, Vec<u32>),
    ) -> Result<QueryResult, WireError> {
        self.write_buf.clear();

        let cached = if query.is_safe_to_cache_prepared {
            self.stmt_cache.get(cache_key).cloned()
        } else {
            None
        };

        let (stmt_name, need_parse) = match &cached {
            Some(entry) => (entry.name.clone(), false),
            None if query.is_safe_to_cache_prepared => {
                self.next_stmt_id += 1;
                (format!("s{}", self.next_stmt_id), true)
            }
            None => (String::new(), true),
        };

        // Evict LRU entry if full before adding a new named prepared statement
        let evicted_name = if need_parse
            && query.is_safe_to_cache_prepared
            && self.stmt_cache.len() >= STMT_CACHE_CAPACITY
        {
            self.stmt_cache.pop_lru().map(|(_, entry)| entry.name)
        } else {
            None
        };
        if let Some(old_name) = &evicted_name {
            frontend::close(b'S', old_name, &mut self.write_buf)?;
        }

        if need_parse {
            frontend::parse(
                &stmt_name,
                &query.sql,
                param_oids.iter().copied(),
                &mut self.write_buf,
            )?;
            frontend::describe(b'S', &stmt_name, &mut self.write_buf)?;
        }

        // All parameters and result columns use PostgreSQL binary format (1)!
        let param_formats = std::iter::repeat_n(1i16, query.params.len());
        let result_formats = [1i16];
        frontend::bind(
            "",
            &stmt_name,
            param_formats,
            query.params.iter(),
            |val, buf| {
                encode_value(val, buf)
                    .map_err(|e| Box::new(e) as Box<dyn std::error::Error + Sync + Send>)
            },
            result_formats,
            &mut self.write_buf,
        )
        .map_err(|e| match e {
            frontend::BindError::Conversion(err) => WireError::Codec(err.to_string()),
            frontend::BindError::Serialization(io) => WireError::Io(io),
        })?;

        // Always `max_rows = 0` so PostgreSQL never disables parallel query workers!
        frontend::execute("", 0, &mut self.write_buf)?;
        // Eagerly release unnamed portal memory before Sync
        frontend::close(b'P', "", &mut self.write_buf)?;
        frontend::sync(&mut self.write_buf);

        self.flush_write().await?;

        let mut columns = cached
            .as_ref()
            .map(|e| Arc::clone(&e.columns))
            .unwrap_or_else(|| Arc::new(Vec::new()));
        let mut rows: Vec<PgRow> = Vec::new();
        let mut rows_affected: u64 = 0;
        let mut pg_err: Option<WireError> = None;

        loop {
            match self.read_message().await? {
                Message::RowDescription(desc) => {
                    columns = Arc::new(parse_row_description(&desc)?);
                }
                Message::NoData => {
                    columns = Arc::new(Vec::new());
                }
                Message::DataRow(body) => {
                    rows.push(PgRow::from_body(Arc::clone(&columns), &body)?);
                }
                Message::CommandComplete(body) => {
                    if let Ok(tag) = body.tag() {
                        rows_affected = parse_command_tag_rows(tag);
                    }
                }
                Message::ErrorResponse(err) if pg_err.is_none() => {
                    pg_err = Some(parse_pg_error(&err));
                }
                Message::ReadyForQuery(_) => break,
                _ => {}
            }
        }

        if let Some(err) = pg_err {
            return Err(err);
        }

        if need_parse && query.is_safe_to_cache_prepared {
            self.stmt_cache.put(
                cache_key.clone(),
                PreparedEntry {
                    name: stmt_name,
                    columns: Arc::clone(&columns),
                },
            );
        }

        Ok(QueryResult {
            columns,
            rows,
            rows_affected,
        })
    }

    async fn close_statement(&mut self, name: &str) -> Result<(), WireError> {
        self.write_buf.clear();
        frontend::close(b'S', name, &mut self.write_buf)?;
        frontend::sync(&mut self.write_buf);
        self.flush_write().await?;
        loop {
            if matches!(self.read_message().await?, Message::ReadyForQuery(_)) {
                break;
            }
        }
        Ok(())
    }

    async fn flush_write(&mut self) -> Result<(), WireError> {
        self.stream.write_all(&self.write_buf).await?;
        Ok(())
    }

    async fn read_message(&mut self) -> Result<Message, WireError> {
        loop {
            if let Some(msg) = Message::parse(&mut self.read_buf)? {
                return Ok(msg);
            }
            let n = self.stream.read_buf(&mut self.read_buf).await?;
            if n == 0 {
                return Err(WireError::Protocol(
                    "PostgreSQL connection closed unexpectedly".into(),
                ));
            }
        }
    }
}

fn parse_row_description(desc: &RowDescriptionBody) -> Result<Vec<ColumnMeta>, WireError> {
    let mut cols = Vec::new();
    let mut fields = desc.fields();
    while let Some(field) = fields
        .next()
        .map_err(|e| WireError::Protocol(format!("RowDescription error: {e}")))?
    {
        cols.push(ColumnMeta {
            name: field.name().to_owned(),
            pg_oid: field.type_oid(),
        });
    }
    Ok(cols)
}

fn parse_pg_error(err: &ErrorResponseBody) -> WireError {
    let mut sqlstate = String::from("XX000");
    let mut message = String::from("unknown PostgreSQL error");
    let mut detail = None;
    let mut fields = err.fields();
    while let Ok(Some(field)) = fields.next() {
        match field.type_() {
            b'C' => sqlstate = String::from_utf8_lossy(field.value_bytes()).into_owned(),
            b'M' => message = String::from_utf8_lossy(field.value_bytes()).into_owned(),
            b'D' => detail = Some(String::from_utf8_lossy(field.value_bytes()).into_owned()),
            _ => {}
        }
    }
    WireError::Postgres {
        sqlstate,
        message,
        detail,
    }
}

fn parse_command_tag_rows(tag: &str) -> u64 {
    tag.rsplit(' ')
        .next()
        .and_then(|n| n.parse::<u64>().ok())
        .unwrap_or(0)
}

/// Parse PostgreSQL `ParameterStatus("server_version")` (e.g. `"18.3"`, `"19.0 (Alpine)"`)
/// into PostgreSQL's `server_version_num` integer (e.g. `180_003`, `190_000`).
fn parse_server_version_num(raw: &str) -> Option<u32> {
    let token = raw.split_whitespace().next()?;
    let mut parts = token.split('.');
    let major: u32 = parts.next()?.parse().ok()?;
    let minor: u32 = parts
        .next()
        .and_then(|p| {
            let digits: String = p.chars().take_while(|c| c.is_ascii_digit()).collect();
            digits.parse().ok()
        })
        .unwrap_or(0);
    Some(major * 10_000 + minor)
}
