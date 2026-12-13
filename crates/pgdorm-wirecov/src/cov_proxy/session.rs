//! Per-client PG v3 proxy session handshake, auth passthrough, and main dispatch loop.

use std::collections::HashMap;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;

use crate::wire_sql::{TxControlKind, UtilityKind};
use parking_lot::RwLock;
use pgdorm_compiler::SchemaNullability;
use tokio::io::{AsyncRead, AsyncWrite, AsyncWriteExt};
use tokio::net::TcpStream;

use crate::cov_proxy::catalog::{merge_qualified_schema, refresh_catalog_on_stream};
use crate::cov_proxy::extended::{
    apply_close_frames, apply_param_descriptions, apply_pre_exec_frames, handle_extended_burst,
    DeferredReadProbe,
};
use crate::cov_proxy::frame::{
    encode_ready_frame, parse_auth_code, parse_param_status, read_startup_packet,
    startup_sets_search_path, strip_scram_plus_from_auth_sasl, write_frame, write_frames,
    BoundRawParam, RawFrame, StartupPacket,
};
use crate::cov_proxy::simple::{handle_simple_query, relay_until_ready};
use crate::cov_proxy::store::CoverageStore;
use crate::cov_proxy::ProxyConfig;
use pgdorm_wire::error::WireError;
use pgdorm_wire::transport::{connect_stream, send_cancel_request_to_host, PgStream};

pub(crate) struct ProxyShared {
    pub(crate) config: ProxyConfig,
    pub(crate) store: Arc<CoverageStore>,
    pub(crate) schema: Arc<RwLock<Arc<SchemaNullability>>>,
    pub(crate) schema_epoch: AtomicU64,
}

#[derive(Clone)]
pub(crate) struct PreparedStmtInfo {
    pub(crate) sql: String,
    pub(crate) declared_param_oids: Vec<u32>,
    pub(crate) resolved_param_oids: Option<Vec<u32>>,
}

#[derive(Clone)]
pub(crate) struct BoundPortalInfo {
    pub(crate) stmt_name: String,
    pub(crate) params: Vec<BoundRawParam>,
    pub(crate) probed: bool,
}

pub(crate) struct SessionState {
    pub(crate) shared: Arc<ProxyShared>,
    pub(crate) tx_status: u8,
    pub(crate) has_custom_search_path: bool,
    pub(crate) session_schema: Option<(u64, Arc<SchemaNullability>)>,
    pub(crate) local_schema_overlay: Option<Arc<SchemaNullability>>,
    pub(crate) prepared_stmts: HashMap<String, PreparedStmtInfo>,
    pub(crate) portals: HashMap<String, BoundPortalInfo>,
    pub(crate) pending_deferred_read_probes: Vec<DeferredReadProbe>,
    pub(crate) in_flush_pipeline: bool,
    pub(crate) flush_pipeline_errored: bool,
    pub(crate) pending_flush_ddl_refresh: bool,
}

impl SessionState {
    pub(crate) fn new(shared: Arc<ProxyShared>) -> Self {
        Self {
            shared,
            tx_status: b'I',
            has_custom_search_path: false,
            session_schema: None,
            local_schema_overlay: None,
            prepared_stmts: HashMap::new(),
            portals: HashMap::new(),
            pending_deferred_read_probes: Vec::new(),
            in_flush_pipeline: false,
            flush_pipeline_errored: false,
            pending_flush_ddl_refresh: false,
        }
    }

    pub(crate) fn effective_schema(&self) -> Arc<SchemaNullability> {
        if let Some(overlay) = &self.local_schema_overlay {
            return Arc::clone(overlay);
        }
        if let Some((_, schema)) = &self.session_schema {
            return Arc::clone(schema);
        }
        Arc::clone(&self.shared.schema.read())
    }

    pub(crate) fn drop_overlay(&mut self) {
        self.local_schema_overlay = None;
    }

    pub(crate) async fn refresh_session_schema<S, C>(
        &mut self,
        backend: &mut S,
        client: &mut C,
    ) -> Result<(), WireError>
    where
        S: AsyncRead + AsyncWrite + Unpin,
        C: AsyncWrite + Unpin,
    {
        if self.tx_status == b'E' {
            return Ok(());
        }
        let epoch = self.shared.schema_epoch.load(Ordering::Acquire);
        let refreshed = refresh_catalog_on_stream(
            backend,
            client,
            &mut self.tx_status,
            self.shared.config.schema_override.as_ref(),
            self.shared.config.include_pg_catalog,
        )
        .await;
        if let Ok(cat) = refreshed {
            self.shared.store.inc_ddl_refresh();
            self.session_schema = Some((epoch, Arc::new(cat.session)));
        }
        Ok(())
    }

    pub(crate) async fn ensure_fresh_schema<S, C>(
        &mut self,
        backend: &mut S,
        client: &mut C,
    ) -> Result<(), WireError>
    where
        S: AsyncRead + AsyncWrite + Unpin,
        C: AsyncWrite + Unpin,
    {
        if !self.has_custom_search_path
            || self.local_schema_overlay.is_some()
            || self.tx_status == b'E'
            || self.in_flush_pipeline
        {
            return Ok(());
        }
        let cur_epoch = self.shared.schema_epoch.load(Ordering::Acquire);
        if self
            .session_schema
            .as_ref()
            .is_none_or(|(ep, _)| *ep != cur_epoch)
        {
            self.refresh_session_schema(backend, client).await?;
        }
        Ok(())
    }

    pub(crate) async fn sync_tx_transition<S, C>(
        &mut self,
        prev_tx: u8,
        backend: &mut S,
        client: &mut C,
    ) -> Result<(), WireError>
    where
        S: AsyncRead + AsyncWrite + Unpin,
        C: AsyncWrite + Unpin,
    {
        if prev_tx != b'I' && self.tx_status == b'I' {
            self.drop_overlay();
        } else if prev_tx == b'E' && self.tx_status == b'T' && self.local_schema_overlay.is_some() {
            self.refresh_schema_after_ddl(backend, client, false)
                .await?;
        }
        Ok(())
    }

    pub(crate) async fn apply_tx_control_success<S, C>(
        &mut self,
        kind: TxControlKind,
        backend: &mut S,
        client: &mut C,
    ) -> Result<(), WireError>
    where
        S: AsyncRead + AsyncWrite + Unpin,
        C: AsyncWrite + Unpin,
    {
        match kind {
            TxControlKind::Commit => {
                if self.local_schema_overlay.take().is_some() && self.tx_status == b'I' {
                    self.refresh_schema_after_ddl(backend, client, false)
                        .await?;
                }
            }
            TxControlKind::Rollback => self.drop_overlay(),
            TxControlKind::RollbackToSavepoint => {
                if self.local_schema_overlay.is_some() && self.tx_status == b'T' {
                    self.refresh_schema_after_ddl(backend, client, false)
                        .await?;
                }
            }
            TxControlKind::Begin | TxControlKind::Savepoint | TxControlKind::ReleaseSavepoint => {}
        }
        Ok(())
    }

    pub(crate) async fn apply_utility_success<S, C>(
        &mut self,
        kind: &UtilityKind,
        affects_search_path: bool,
        backend: &mut S,
        client: &mut C,
    ) -> Result<(), WireError>
    where
        S: AsyncRead + AsyncWrite + Unpin,
        C: AsyncWrite + Unpin,
    {
        match kind {
            UtilityKind::DiscardAll => {
                self.prepared_stmts.clear();
                self.portals.clear();
                self.local_schema_overlay = None;
                self.session_schema = None;
                self.has_custom_search_path = false;
                return Ok(());
            }
            UtilityKind::DeallocateAll => {
                self.prepared_stmts.clear();
                self.portals.clear();
            }
            UtilityKind::DeallocateNamed(name) => {
                self.prepared_stmts.remove(name);
            }
            _ => {}
        }
        if affects_search_path && self.tx_status != b'E' {
            match kind {
                UtilityKind::Set if self.tx_status == b'I' => {
                    self.has_custom_search_path = true;
                    self.refresh_session_schema(backend, client).await?;
                }
                UtilityKind::Reset if self.tx_status == b'I' => {
                    self.has_custom_search_path = false;
                    self.session_schema = None;
                }
                _ => {
                    self.refresh_schema_after_ddl(backend, client, true).await?;
                }
            }
        }
        Ok(())
    }

    pub(crate) async fn refresh_schema_after_ddl<S, C>(
        &mut self,
        backend: &mut S,
        client: &mut C,
        is_temp_only: bool,
    ) -> Result<(), WireError>
    where
        S: AsyncRead + AsyncWrite + Unpin,
        C: AsyncWrite + Unpin,
    {
        if self.tx_status == b'E' {
            return Ok(());
        }
        let refreshed = refresh_catalog_on_stream(
            backend,
            client,
            &mut self.tx_status,
            self.shared.config.schema_override.as_ref(),
            self.shared.config.include_pg_catalog,
        )
        .await;
        if let Ok(cat) = refreshed {
            self.shared.store.inc_ddl_refresh();
            if self.tx_status == b'T' {
                self.local_schema_overlay = Some(Arc::new(cat.session));
            } else if is_temp_only {
                let cur_epoch = self.shared.schema_epoch.load(Ordering::Acquire);
                self.session_schema = Some((cur_epoch, Arc::new(cat.session)));
                self.local_schema_overlay = None;
            } else {
                {
                    let mut guard = self.shared.schema.write();
                    if self.has_custom_search_path {
                        *guard = Arc::new(merge_qualified_schema(guard.as_ref(), &cat.global));
                    } else {
                        *guard = Arc::new(cat.global);
                    }
                }
                let new_epoch = self.shared.schema_epoch.fetch_add(1, Ordering::AcqRel) + 1;
                if self.has_custom_search_path {
                    self.session_schema = Some((new_epoch, Arc::new(cat.session)));
                } else {
                    self.session_schema = None;
                }
                self.local_schema_overlay = None;
            }
        }
        Ok(())
    }
}

struct ActiveConnGuard(Arc<CoverageStore>);

impl Drop for ActiveConnGuard {
    fn drop(&mut self) {
        self.0.on_conn_close();
    }
}

/// Serve one accepted TCP client connection until termination or transport EOF.
pub(crate) async fn handle_client(mut client: TcpStream, shared: Arc<ProxyShared>) {
    let _ = client.set_nodelay(true);
    shared.store.on_conn_open();
    let _guard = ActiveConnGuard(Arc::clone(&shared.store));

    let startup_raw = match negotiate_startup(&mut client, &shared).await {
        Ok(Some(raw)) => raw,
        Ok(None) | Err(_) => return,
    };

    let Ok(mut backend) = connect_upstream(&shared).await else {
        return;
    };
    let upstream_is_tls = backend.is_tls();
    if backend.write_all(&startup_raw).await.is_err() || backend.flush().await.is_err() {
        return;
    }

    let custom_search_path = startup_sets_search_path(&startup_raw);
    let mut session = SessionState::new(shared);
    if relay_auth_handshake(
        &mut client,
        &mut backend,
        upstream_is_tls,
        &mut session.tx_status,
        custom_search_path,
    )
    .await
    .is_err()
    {
        return;
    }

    if custom_search_path {
        if session.tx_status == b'I' {
            session.has_custom_search_path = true;
            if session
                .refresh_session_schema(&mut backend, &mut client)
                .await
                .is_err()
            {
                return;
            }
        }
        if write_frame(&mut client, &encode_ready_frame(session.tx_status))
            .await
            .is_err()
        {
            return;
        }
    }

    let _ = dispatch_session_loop(&mut session, &mut backend, &mut client).await;
}

async fn negotiate_startup(
    client: &mut TcpStream,
    shared: &ProxyShared,
) -> Result<Option<Vec<u8>>, WireError> {
    loop {
        match read_startup_packet(client).await? {
            None => return Ok(None),
            Some(StartupPacket::SslRequest | StartupPacket::GssEncRequest) => {
                client.write_all(b"N").await?;
                client.flush().await?;
            }
            Some(StartupPacket::CancelRequest { pid, secret_key }) => {
                if let Some(host) = shared.config.upstream.hosts.first() {
                    send_cancel_request_to_host(host, pid, secret_key).await;
                }
                return Ok(None);
            }
            Some(StartupPacket::StartupV3 { raw }) => return Ok(Some(raw)),
        }
    }
}

async fn connect_upstream(shared: &ProxyShared) -> Result<PgStream, WireError> {
    let mut last_err = None;
    for host in &shared.config.upstream.hosts {
        match connect_stream(host, &shared.config.upstream, false).await {
            Ok(s) => return Ok(s),
            Err(err) => last_err = Some(err),
        }
    }
    Err(last_err.unwrap_or_else(|| WireError::Protocol("no upstream PostgreSQL hosts".into())))
}

async fn relay_auth_handshake<C, S>(
    client: &mut C,
    backend: &mut S,
    upstream_is_tls: bool,
    tx_status: &mut u8,
    hold_ready: bool,
) -> Result<(), WireError>
where
    C: AsyncRead + AsyncWrite + Unpin,
    S: AsyncRead + AsyncWrite + Unpin,
{
    loop {
        let Some(frame) = RawFrame::read_from(backend).await? else {
            return Err(WireError::Protocol(
                "upstream closed during startup handshake".into(),
            ));
        };
        let to_send = if upstream_is_tls && frame.tag == b'R' {
            strip_scram_plus_from_auth_sasl(&frame)
        } else {
            frame
        };
        let auth_challenge = (to_send.tag == b'R')
            .then(|| parse_auth_code(&to_send.payload))
            .flatten()
            .is_some_and(|code| matches!(code, 3 | 5 | 10 | 11));

        if to_send.tag == b'S' {
            let _ = parse_param_status(&to_send.payload);
        }
        let is_ready = to_send.tag == b'Z';
        let is_error = to_send.tag == b'E';
        if is_ready {
            if let Some(&status) = to_send.payload.first() {
                *tx_status = status;
            }
        }
        if !(is_ready && hold_ready) {
            write_frame(client, &to_send).await?;
        }

        if is_ready {
            return Ok(());
        }
        if is_error {
            return Err(WireError::Protocol("upstream rejected startup".into()));
        }
        if auth_challenge {
            let Some(reply) = RawFrame::read_from(client).await? else {
                return Err(WireError::Protocol("client closed during auth".into()));
            };
            write_frame(backend, &reply).await?;
            if reply.tag == b'X' {
                return Err(WireError::Protocol("client terminated during auth".into()));
            }
        }
    }
}

async fn dispatch_session_loop<S, C>(
    session: &mut SessionState,
    backend: &mut S,
    client: &mut C,
) -> Result<(), WireError>
where
    S: AsyncRead + AsyncWrite + Unpin,
    C: AsyncRead + AsyncWrite + Unpin,
{
    let mut ext_buf: Vec<RawFrame> = Vec::new();
    loop {
        let Some(frame) = RawFrame::read_from(client).await? else {
            break;
        };
        match frame.tag {
            b'X' => {
                let _ = write_frame(backend, &frame).await;
                break;
            }
            b'Q' => {
                if !ext_buf.is_empty() {
                    let pending = std::mem::take(&mut ext_buf);
                    forward_unsynced_ext_and_simple(session, backend, client, &pending, &frame)
                        .await?;
                    continue;
                }
                handle_simple_query(session, backend, client, &frame).await?;
            }
            b'P' | b'B' | b'D' | b'E' | b'C' => {
                ext_buf.push(frame);
            }
            b'S' | b'H' => {
                ext_buf.push(frame);
                let burst = std::mem::take(&mut ext_buf);
                handle_extended_burst(session, backend, client, &burst).await?;
            }
            _ => {
                write_frame(backend, &frame).await?;
            }
        }
    }
    Ok(())
}

async fn forward_unsynced_ext_and_simple<S, C>(
    session: &mut SessionState,
    backend: &mut S,
    client: &mut C,
    pending: &[RawFrame],
    query_frame: &RawFrame,
) -> Result<(), WireError>
where
    S: AsyncRead + AsyncWrite + Unpin,
    C: AsyncRead + AsyncWrite + Unpin,
{
    let prev_tx = session.tx_status;
    let (desc_stmt_names, undo) = apply_pre_exec_frames(session, pending)?;
    let mut combined = Vec::with_capacity(pending.len() + 1);
    combined.extend_from_slice(pending);
    combined.push(query_frame.clone());
    write_frames(backend, &combined).await?;
    let out = relay_until_ready(backend, client, &mut session.tx_status, true).await?;
    if out.had_error {
        undo.restore(session);
    } else {
        apply_param_descriptions(session, &desc_stmt_names, &out.param_oids);
        apply_close_frames(session, pending)?;
    }
    session.prepared_stmts.remove("");
    session.portals.remove("");
    session.sync_tx_transition(prev_tx, backend, client).await?;
    write_frame(client, &encode_ready_frame(session.tx_status)).await?;
    Ok(())
}
