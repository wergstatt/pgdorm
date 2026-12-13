//! Extended Query (`'P'`/`'B'`/`'D'`/`'E'`/`'C'`/`'S'`/`'H'`) state machine and pipelining.

use crate::wire_sql::{
    parse_wire_sql, LoweredWireQuery, TxControlKind, UtilityKind, WireStmt, WireStmtKind,
};
use pgdorm_compiler::{compile_wire_coverage_probe, CoverageProbe, ProbeTiming};
use tokio::io::{AsyncRead, AsyncWrite};

use crate::cov_proxy::frame::{
    encode_ready_frame, encode_sync_frame, parse_bind_msg, parse_command_complete_tag,
    parse_describe_or_close, parse_execute_msg, parse_param_description, parse_parse_msg,
    write_frame, write_frames, BoundRawParam, RawFrame,
};
use crate::cov_proxy::probe_exec::{decode_bound_i64, exec_silent_control, run_shadow_probe};
use crate::cov_proxy::session::{BoundPortalInfo, PreparedStmtInfo, SessionState};
use crate::cov_proxy::simple::{
    apply_non_query_post_hook, maybe_send_ready, pump_copy_in, record_query_outcome,
    record_skipped_stmt, relay_until_ready, RelayOutcome,
};
use crate::cov_proxy::store::UnprobeableRecord;
use pgdorm_wire::conn::parse_command_tag_rows;
use pgdorm_wire::conn::probe::WireProbeOutcome;
use pgdorm_wire::error::WireError;

const BEGIN_READ_ONLY: &str = "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY";
const BEGIN_DEFAULT: &str = "BEGIN";

/// Rollback log for `prepared_stmts` / `portals` mutations if PG rejects a `Parse` or `Bind`.
#[derive(Default)]
pub(crate) struct StateUndo {
    stmts: Vec<(String, Option<PreparedStmtInfo>)>,
    portals: Vec<(String, Option<BoundPortalInfo>)>,
}

impl StateUndo {
    pub(crate) fn extend(&mut self, other: Self) {
        self.stmts.extend(other.stmts);
        self.portals.extend(other.portals);
    }

    pub(crate) fn restore(self, session: &mut SessionState) {
        for (name, prev) in self.portals.into_iter().rev() {
            match prev {
                Some(info) => {
                    session.portals.insert(name, info);
                }
                None => {
                    session.portals.remove(&name);
                }
            }
        }
        for (name, prev) in self.stmts.into_iter().rev() {
            match prev {
                Some(info) => {
                    session.prepared_stmts.insert(name, info);
                }
                None => {
                    session.prepared_stmts.remove(&name);
                }
            }
        }
    }
}

/// Deferred read-only probe queued during a `Flush ('H')` burst until the matching `Sync ('S')`.
pub(crate) struct DeferredReadProbe {
    pub(crate) stmt: WireStmt,
    pub(crate) lowered: LoweredWireQuery,
    pub(crate) probe: CoverageProbe,
    pub(crate) params: Vec<BoundRawParam>,
    pub(crate) param_oids: Vec<u32>,
    pub(crate) rows_affected: u64,
    pub(crate) is_copy_out: bool,
}

struct ExtendedExecContext {
    stmt_name: String,
    sql: String,
    params: Vec<BoundRawParam>,
    param_oids: Vec<u32>,
    already_probed: bool,
}

struct ExtendedDispatch<'a> {
    stmt: &'a WireStmt,
    ctx: &'a ExtendedExecContext,
    frames: &'a [RawFrame],
    desc_stmt_names: &'a [String],
    hold_ready: bool,
}

/// Handle one Extended Query burst terminated by `'S'` (`Sync`) or `'H'` (`Flush`).
pub(crate) async fn handle_extended_burst<S, C>(
    session: &mut SessionState,
    backend: &mut S,
    client: &mut C,
    frames: &[RawFrame],
) -> Result<(), WireError>
where
    S: AsyncRead + AsyncWrite + Unpin,
    C: AsyncRead + AsyncWrite + Unpin,
{
    let Some(last) = frames.last() else {
        return Ok(());
    };
    if last.tag == b'H' {
        return handle_flush_burst(session, backend, client, frames).await;
    }
    if session.in_flush_pipeline {
        return handle_sync_after_flush(session, backend, client, frames).await;
    }

    let exec_indices: Vec<usize> = frames
        .iter()
        .enumerate()
        .filter_map(|(i, f)| (f.tag == b'E').then_some(i))
        .collect();

    if exec_indices.is_empty() || session.tx_status == b'E' {
        return passthrough_sync_burst(session, backend, client, frames).await;
    }
    if exec_indices.len() == 1 {
        let exec_idx = exec_indices[0];
        return execute_single_extended_segment(session, backend, client, frames, exec_idx, false)
            .await
            .map(|_| ());
    }
    execute_multi_extended_burst(session, backend, client, frames, &exec_indices).await
}

async fn passthrough_sync_burst<S, C>(
    session: &mut SessionState,
    backend: &mut S,
    client: &mut C,
    frames: &[RawFrame],
) -> Result<(), WireError>
where
    S: AsyncRead + AsyncWrite + Unpin,
    C: AsyncRead + AsyncWrite + Unpin,
{
    let prev_tx = session.tx_status;
    let (desc_stmt_names, undo) = apply_pre_exec_frames(session, frames)?;
    write_frames(backend, frames).await?;
    let out = relay_until_ready(backend, client, &mut session.tx_status, true).await?;
    if out.had_error {
        undo.restore(session);
        session.pending_deferred_read_probes.clear();
    } else {
        apply_param_descriptions(session, &desc_stmt_names, &out.param_oids);
        apply_close_frames(session, frames)?;
    }
    session.sync_tx_transition(prev_tx, backend, client).await?;
    if !out.had_error && !session.pending_deferred_read_probes.is_empty() {
        drain_deferred_read_probes(session, backend, client).await?;
    }
    write_frame(client, &encode_ready_frame(session.tx_status)).await?;
    Ok(())
}

async fn handle_sync_after_flush<S, C>(
    session: &mut SessionState,
    backend: &mut S,
    client: &mut C,
    frames: &[RawFrame],
) -> Result<(), WireError>
where
    S: AsyncRead + AsyncWrite + Unpin,
    C: AsyncRead + AsyncWrite + Unpin,
{
    let was_errored = session.flush_pipeline_errored;
    session.in_flush_pipeline = false;
    session.flush_pipeline_errored = false;

    let prev_tx = session.tx_status;
    let (desc_stmt_names, undo) = if was_errored || session.tx_status == b'E' {
        (Vec::new(), StateUndo::default())
    } else {
        apply_pre_exec_frames(session, frames)?
    };
    write_frames(backend, frames).await?;
    let out = relay_until_ready(backend, client, &mut session.tx_status, true).await?;

    if was_errored || out.had_error {
        if !was_errored {
            undo.restore(session);
        }
        session.pending_deferred_read_probes.clear();
        session.pending_flush_ddl_refresh = false;
        session.sync_tx_transition(prev_tx, backend, client).await?;
        write_frame(client, &encode_ready_frame(session.tx_status)).await?;
        return Ok(());
    }

    apply_param_descriptions(session, &desc_stmt_names, &out.param_oids);
    process_flush_executes(session, frames, &out.exec_outcomes, true);
    apply_close_frames(session, frames)?;
    session.sync_tx_transition(prev_tx, backend, client).await?;
    if session.pending_flush_ddl_refresh && session.tx_status != b'E' {
        session.pending_flush_ddl_refresh = false;
        session
            .refresh_schema_after_ddl(backend, client, false)
            .await?;
    }
    if !session.pending_deferred_read_probes.is_empty() {
        drain_deferred_read_probes(session, backend, client).await?;
    }
    write_frame(client, &encode_ready_frame(session.tx_status)).await?;
    Ok(())
}

async fn drain_deferred_read_probes<S, C>(
    session: &mut SessionState,
    backend: &mut S,
    client: &mut C,
) -> Result<(), WireError>
where
    S: AsyncRead + AsyncWrite + Unpin,
    C: AsyncWrite + Unpin,
{
    let pending = std::mem::take(&mut session.pending_deferred_read_probes);
    if pending.is_empty() || session.tx_status == b'E' {
        return Ok(());
    }
    let wrapped = session.tx_status == b'I';
    if wrapped {
        exec_silent_control(backend, client, &mut session.tx_status, BEGIN_READ_ONLY).await?;
    }
    for item in pending {
        let outcome = run_shadow_probe(
            backend,
            client,
            &mut session.tx_status,
            &item.probe,
            &item.params,
            &item.param_oids,
        )
        .await?;
        record_query_outcome(
            session,
            &item.stmt,
            &item.lowered,
            &item.probe,
            outcome,
            item.rows_affected,
            item.is_copy_out,
        );
    }
    if wrapped {
        let end_sql = if session.tx_status == b'E' {
            "ROLLBACK"
        } else {
            "COMMIT"
        };
        exec_silent_control(backend, client, &mut session.tx_status, end_sql).await?;
    }
    Ok(())
}

async fn execute_multi_extended_burst<S, C>(
    session: &mut SessionState,
    backend: &mut S,
    client: &mut C,
    frames: &[RawFrame],
    exec_indices: &[usize],
) -> Result<(), WireError>
where
    S: AsyncRead + AsyncWrite + Unpin,
    C: AsyncRead + AsyncWrite + Unpin,
{
    let segments = split_extended_segments(frames, exec_indices);
    let need_implicit_tx = session.tx_status == b'I' && !burst_has_tx_or_non_tx(session, frames);
    if need_implicit_tx {
        exec_silent_control(backend, client, &mut session.tx_status, BEGIN_DEFAULT).await?;
    }

    let mut aborted = false;
    for (seg_frames, rel_exec_idx) in segments {
        let mut with_sync = seg_frames;
        if !matches!(with_sync.last(), Some(f) if f.tag == b'S') {
            with_sync.push(encode_sync_frame());
        }
        let out = execute_single_extended_segment(
            session,
            backend,
            client,
            &with_sync,
            rel_exec_idx,
            true,
        )
        .await?;
        if out.had_error {
            aborted = true;
            break;
        }
    }

    if need_implicit_tx {
        let end_sql = if aborted || session.tx_status == b'E' {
            "ROLLBACK"
        } else {
            "COMMIT"
        };
        exec_silent_control(backend, client, &mut session.tx_status, end_sql).await?;
        if end_sql == "COMMIT" {
            session
                .apply_tx_control_success(TxControlKind::Commit, backend, client)
                .await?;
        } else {
            session.drop_overlay();
        }
    }
    write_frame(client, &encode_ready_frame(session.tx_status)).await?;
    Ok(())
}

fn split_extended_segments(
    frames: &[RawFrame],
    exec_indices: &[usize],
) -> Vec<(Vec<RawFrame>, usize)> {
    let mut segments = Vec::with_capacity(exec_indices.len());
    let mut start = 0usize;
    for (pos, &exec_idx) in exec_indices.iter().enumerate() {
        let is_last = pos + 1 == exec_indices.len();
        let mut end = exec_idx + 1;
        while end < frames.len() && frames[end].tag == b'C' {
            end += 1;
        }
        if is_last {
            end = frames.len();
        }
        segments.push((frames[start..end].to_vec(), exec_idx - start));
        start = end;
    }
    segments
}

fn burst_has_tx_or_non_tx(session: &SessionState, frames: &[RawFrame]) -> bool {
    for frame in frames {
        if frame.tag == b'P' {
            if let Ok(parsed) = parse_parse_msg(&frame.payload) {
                if parse_wire_sql(&parsed.sql, &parsed.param_oids)
                    .iter()
                    .any(|s| {
                        matches!(s.kind, WireStmtKind::TxControl(_)) || s.is_non_transactional()
                    })
                {
                    return true;
                }
            }
        } else if frame.tag == b'B' {
            if let Ok(bind) = parse_bind_msg(&frame.payload) {
                if let Some(info) = session.prepared_stmts.get(&bind.stmt_name) {
                    if parse_wire_sql(&info.sql, &[]).iter().any(|s| {
                        matches!(s.kind, WireStmtKind::TxControl(_)) || s.is_non_transactional()
                    }) {
                        return true;
                    }
                }
            }
        }
    }
    false
}

async fn execute_single_extended_segment<S, C>(
    session: &mut SessionState,
    backend: &mut S,
    client: &mut C,
    frames: &[RawFrame],
    exec_idx: usize,
    hold_ready: bool,
) -> Result<RelayOutcome, WireError>
where
    S: AsyncRead + AsyncWrite + Unpin,
    C: AsyncRead + AsyncWrite + Unpin,
{
    let (mut desc_stmt_names, mut undo) = apply_pre_exec_frames(session, &frames[..=exec_idx])?;
    let (portal_name, _) = parse_execute_msg(&frames[exec_idx].payload)?;
    let resolved = resolve_portal_execution(session, &portal_name);
    if exec_idx + 1 < frames.len() {
        let (tail_descs, tail_undo) = apply_pre_exec_frames(session, &frames[exec_idx + 1..])?;
        desc_stmt_names.extend(tail_descs);
        undo.extend(tail_undo);
    }

    let Some(exec_ctx) = resolved else {
        return forward_unprobed_segment(
            session,
            backend,
            client,
            frames,
            &desc_stmt_names,
            undo,
            hold_ready,
        )
        .await;
    };
    if exec_ctx.already_probed || session.tx_status == b'E' {
        return forward_unprobed_segment(
            session,
            backend,
            client,
            frames,
            &desc_stmt_names,
            undo,
            hold_ready,
        )
        .await;
    }
    let Some(stmt) = parse_wire_sql(&exec_ctx.sql, &exec_ctx.param_oids)
        .into_iter()
        .next()
    else {
        return forward_unprobed_segment(
            session,
            backend,
            client,
            frames,
            &desc_stmt_names,
            undo,
            hold_ready,
        )
        .await;
    };

    let req = ExtendedDispatch {
        stmt: &stmt,
        ctx: &exec_ctx,
        frames,
        desc_stmt_names: &desc_stmt_names,
        hold_ready,
    };
    let out = dispatch_extended_stmt(session, backend, client, &req).await?;

    if out.had_error {
        undo.restore(session);
    } else {
        if out.portal_suspended {
            if let Some(portal) = session.portals.get_mut(&portal_name) {
                portal.probed = true;
            }
        }
        apply_close_frames(session, frames)?;
    }
    Ok(out)
}

async fn forward_unprobed_segment<S, C>(
    session: &mut SessionState,
    backend: &mut S,
    client: &mut C,
    frames: &[RawFrame],
    desc_stmt_names: &[String],
    undo: StateUndo,
    hold_ready: bool,
) -> Result<RelayOutcome, WireError>
where
    S: AsyncRead + AsyncWrite + Unpin,
    C: AsyncRead + AsyncWrite + Unpin,
{
    let prev_tx = session.tx_status;
    write_frames(backend, frames).await?;
    let out = relay_until_ready(backend, client, &mut session.tx_status, true).await?;
    if out.had_error {
        undo.restore(session);
    } else {
        apply_param_descriptions(session, desc_stmt_names, &out.param_oids);
        apply_close_frames(session, frames)?;
    }
    session.sync_tx_transition(prev_tx, backend, client).await?;
    maybe_send_ready(client, session.tx_status, hold_ready).await?;
    Ok(out)
}

fn resolve_portal_execution(
    session: &SessionState,
    portal_name: &str,
) -> Option<ExtendedExecContext> {
    let portal = session.portals.get(portal_name)?;
    let stmt = session.prepared_stmts.get(&portal.stmt_name)?;
    let param_oids = stmt
        .resolved_param_oids
        .clone()
        .unwrap_or_else(|| stmt.declared_param_oids.clone());
    Some(ExtendedExecContext {
        stmt_name: portal.stmt_name.clone(),
        sql: stmt.sql.clone(),
        params: portal.params.clone(),
        param_oids,
        already_probed: portal.probed,
    })
}

async fn dispatch_extended_stmt<S, C>(
    session: &mut SessionState,
    backend: &mut S,
    client: &mut C,
    req: &ExtendedDispatch<'_>,
) -> Result<RelayOutcome, WireError>
where
    S: AsyncRead + AsyncWrite + Unpin,
    C: AsyncRead + AsyncWrite + Unpin,
{
    match &req.stmt.kind {
        WireStmtKind::Query(q) => {
            return run_lowered_extended(session, backend, client, req, q, false).await;
        }
        WireStmtKind::CopyOutQuery(q) => {
            return run_lowered_extended(session, backend, client, req, q, true).await;
        }
        WireStmtKind::Ddl { .. } => session.shared.store.inc_ddl_seen(),
        WireStmtKind::CopyPassthrough {
            is_from_stdin: true,
        } => session.shared.store.inc_copy_in_passthrough(),
        _ => {}
    }
    let prev_tx = session.tx_status;
    write_frames(backend, req.frames).await?;
    let out = relay_until_ready(backend, client, &mut session.tx_status, true).await?;
    if !out.had_error {
        apply_param_descriptions(session, req.desc_stmt_names, &out.param_oids);
        apply_non_query_post_hook(session, req.stmt, backend, client).await?;
    } else {
        session.sync_tx_transition(prev_tx, backend, client).await?;
    }
    maybe_send_ready(client, session.tx_status, req.hold_ready).await?;
    Ok(out)
}

fn compile_with_bound_limits(
    lowered: &LoweredWireQuery,
    ctx: &ExtendedExecContext,
    schema: &pgdorm_compiler::SchemaNullability,
) -> Result<CoverageProbe, pgdorm_compiler::ProbeSkipReason> {
    if lowered.limit_slot.is_none() && lowered.offset_slot.is_none() {
        return compile_wire_coverage_probe(&lowered.ast, schema);
    }
    let decode_slot = |slot_1based: Option<usize>| -> Option<i64> {
        let idx = slot_1based?.checked_sub(1)?;
        let param = ctx.params.get(idx)?;
        let oid = ctx.param_oids.get(idx).copied().unwrap_or(0);
        decode_bound_i64(param, oid)
    };
    let bound_ast = lowered.with_bound_limits(
        decode_slot(lowered.limit_slot),
        decode_slot(lowered.offset_slot),
    );
    compile_wire_coverage_probe(&bound_ast, schema)
}

async fn run_lowered_extended<S, C>(
    session: &mut SessionState,
    backend: &mut S,
    client: &mut C,
    req: &ExtendedDispatch<'_>,
    lowered: &LoweredWireQuery,
    is_copy_out: bool,
) -> Result<RelayOutcome, WireError>
where
    S: AsyncRead + AsyncWrite + Unpin,
    C: AsyncRead + AsyncWrite + Unpin,
{
    if lowered.is_pg_catalog_only && !session.shared.config.include_pg_catalog {
        session.shared.store.inc_excluded_catalog();
        write_frames(backend, req.frames).await?;
        let out =
            relay_until_ready(backend, client, &mut session.tx_status, req.hold_ready).await?;
        apply_param_descriptions(session, req.desc_stmt_names, &out.param_oids);
        return Ok(out);
    }

    session.ensure_fresh_schema(backend, client).await?;
    let schema = session.effective_schema();
    let probe = match compile_with_bound_limits(lowered, req.ctx, &schema) {
        Ok(p) => p,
        Err(reason) => {
            write_frames(backend, req.frames).await?;
            let out = relay_until_ready(backend, client, &mut session.tx_status, true).await?;
            apply_param_descriptions(session, req.desc_stmt_names, &out.param_oids);
            if !out.had_error {
                let reason_str = reason.reason_string();
                session.shared.store.record_unprobeable(UnprobeableRecord {
                    shape_hash: lowered.shape_hash,
                    sql: &lowered.canonical_sql,
                    op_tag: req.stmt.op_tag.as_deref(),
                    reason: &reason_str,
                    raw_sql: &req.stmt.raw_sql,
                });
            }
            if !req.hold_ready {
                write_frame(client, &encode_ready_frame(session.tx_status)).await?;
            }
            return Ok(out);
        }
    };

    if probe.probe_query.is_none() {
        write_frames(backend, req.frames).await?;
        let out = relay_until_ready(backend, client, &mut session.tx_status, true).await?;
        apply_param_descriptions(session, req.desc_stmt_names, &out.param_oids);
        if !out.had_error {
            record_query_outcome(
                session,
                req.stmt,
                lowered,
                &probe,
                WireProbeOutcome::Skipped,
                out.rows_affected,
                is_copy_out,
            );
        }
        if !req.hold_ready {
            write_frame(client, &encode_ready_frame(session.tx_status)).await?;
        }
        return Ok(out);
    }

    run_probed_extended_tx(session, backend, client, req, lowered, &probe, is_copy_out).await
}

async fn run_probed_extended_tx<S, C>(
    session: &mut SessionState,
    backend: &mut S,
    client: &mut C,
    req: &ExtendedDispatch<'_>,
    lowered: &LoweredWireQuery,
    probe: &CoverageProbe,
    is_copy_out: bool,
) -> Result<RelayOutcome, WireError>
where
    S: AsyncRead + AsyncWrite + Unpin,
    C: AsyncRead + AsyncWrite + Unpin,
{
    let wrapped = session.tx_status == b'I';
    if wrapped {
        let begin_sql = match probe.timing {
            ProbeTiming::ReadOnly if !probe.has_row_lock => BEGIN_READ_ONLY,
            _ => BEGIN_DEFAULT,
        };
        exec_silent_control(backend, client, &mut session.tx_status, begin_sql).await?;
    }

    let mut probe_outcome = WireProbeOutcome::Skipped;
    if probe.timing == ProbeTiming::BeforeMain {
        probe_outcome = run_shadow_probe(
            backend,
            client,
            &mut session.tx_status,
            probe,
            &req.ctx.params,
            &req.ctx.param_oids,
        )
        .await?;
    }

    write_frames(backend, req.frames).await?;
    let out = relay_until_ready(backend, client, &mut session.tx_status, true).await?;
    if !out.had_error {
        apply_param_descriptions(session, req.desc_stmt_names, &out.param_oids);
    }

    let effective_oids: Vec<u32> = session
        .prepared_stmts
        .get(&req.ctx.stmt_name)
        .and_then(|s| s.resolved_param_oids.clone())
        .unwrap_or_else(|| req.ctx.param_oids.clone());
    if !out.had_error && probe.timing == ProbeTiming::ReadOnly && session.tx_status == b'T' {
        probe_outcome = run_shadow_probe(
            backend,
            client,
            &mut session.tx_status,
            probe,
            &req.ctx.params,
            &effective_oids,
        )
        .await?;
    }

    if wrapped {
        let end_sql = if out.had_error || session.tx_status == b'E' {
            "ROLLBACK"
        } else {
            "COMMIT"
        };
        exec_silent_control(backend, client, &mut session.tx_status, end_sql).await?;
    }
    if !out.had_error {
        record_query_outcome(
            session,
            req.stmt,
            lowered,
            probe,
            probe_outcome,
            out.rows_affected,
            is_copy_out,
        );
    }
    if !req.hold_ready {
        write_frame(client, &encode_ready_frame(session.tx_status)).await?;
    }
    Ok(out)
}

async fn handle_flush_burst<S, C>(
    session: &mut SessionState,
    backend: &mut S,
    client: &mut C,
    frames: &[RawFrame],
) -> Result<(), WireError>
where
    S: AsyncRead + AsyncWrite + Unpin,
    C: AsyncRead + AsyncWrite + Unpin,
{
    session.in_flush_pipeline = true;
    if session.flush_pipeline_errored {
        write_frames(backend, frames).await?;
        return Ok(());
    }
    let (desc_stmt_names, undo) = apply_pre_exec_frames(session, frames)?;
    let expected = count_expected_flush_completions(frames);
    write_frames(backend, frames).await?;

    let mut completed = 0usize;
    let mut exec_outcomes: Vec<(u64, bool)> = Vec::new();
    let mut had_error = false;
    let mut param_oids: Vec<Vec<u32>> = Vec::new();
    while completed < expected {
        let Some(frame) = RawFrame::read_from(backend).await? else {
            return Err(WireError::Protocol(
                "upstream closed unexpectedly during Flush burst".into(),
            ));
        };
        match frame.tag {
            b'1' | b'2' | b'3' | b'T' | b'n' => {
                completed += 1;
                write_frame(client, &frame).await?;
            }
            b'I' => {
                exec_outcomes.push((0, false));
                completed += 1;
                write_frame(client, &frame).await?;
            }
            b's' => {
                exec_outcomes.push((0, true));
                completed += 1;
                write_frame(client, &frame).await?;
            }
            b'C' => {
                let rows = parse_command_tag_rows(&parse_command_complete_tag(&frame.payload));
                exec_outcomes.push((rows, false));
                completed += 1;
                write_frame(client, &frame).await?;
            }
            b't' => {
                if let Ok(oids) = parse_param_description(&frame.payload) {
                    param_oids.push(oids);
                }
                completed += 1;
                write_frame(client, &frame).await?;
            }
            b'G' => {
                write_frame(client, &frame).await?;
                pump_copy_in(client, backend).await?;
                // PG consumes the burst's trailing Flush ('H') inside CopyGetData, so send a
                // side-effect-free Flush after CopyDone/CopyFail to flush CommandComplete/Error.
                write_frame(backend, &RawFrame::new(b'H', Vec::new())).await?;
            }
            b'E' => {
                had_error = true;
                session.flush_pipeline_errored = true;
                session.pending_deferred_read_probes.clear();
                session.pending_flush_ddl_refresh = false;
                write_frame(client, &frame).await?;
                break;
            }
            _ => {
                write_frame(client, &frame).await?;
            }
        }
    }
    if had_error {
        undo.restore(session);
        return Ok(());
    }
    apply_param_descriptions(session, &desc_stmt_names, &param_oids);
    process_flush_executes(session, frames, &exec_outcomes, false);
    apply_close_frames(session, frames)?;
    Ok(())
}

fn count_expected_flush_completions(frames: &[RawFrame]) -> usize {
    let mut count = 0usize;
    for frame in frames {
        match frame.tag {
            b'P' | b'B' | b'E' | b'C' => count += 1,
            b'D' => {
                count += if frame.payload.first() == Some(&b'S') {
                    2
                } else {
                    1
                };
            }
            _ => {}
        }
    }
    count
}

struct FlushQueryTarget<'a> {
    portal_name: &'a str,
    stmt: &'a WireStmt,
    lowered: &'a LoweredWireQuery,
    rows_affected: u64,
    is_copy_out: bool,
    record_before_main_fallback: bool,
}

fn process_flush_executes(
    session: &mut SessionState,
    frames: &[RawFrame],
    exec_outcomes: &[(u64, bool)],
    record_before_main_fallback: bool,
) {
    let mut exec_idx = 0usize;
    for frame in frames {
        if frame.tag != b'E' {
            continue;
        }
        let (rows_affected, suspended) = exec_outcomes.get(exec_idx).copied().unwrap_or((0, false));
        exec_idx += 1;
        let Ok((portal_name, _)) = parse_execute_msg(&frame.payload) else {
            continue;
        };
        let Some(ctx) = resolve_portal_execution(session, &portal_name) else {
            continue;
        };
        if suspended {
            if let Some(portal) = session.portals.get_mut(&portal_name) {
                portal.probed = true;
            }
        }
        if ctx.already_probed {
            continue;
        }
        let Some(stmt) = parse_wire_sql(&ctx.sql, &ctx.param_oids).into_iter().next() else {
            continue;
        };
        handle_flush_exec_stmt(
            session,
            &portal_name,
            ctx,
            stmt,
            rows_affected,
            record_before_main_fallback,
        );
    }
}

fn handle_flush_exec_stmt(
    session: &mut SessionState,
    portal_name: &str,
    ctx: ExtendedExecContext,
    stmt: WireStmt,
    rows_affected: u64,
    record_before_main_fallback: bool,
) {
    match &stmt.kind {
        WireStmtKind::Query(q) => {
            let target = FlushQueryTarget {
                portal_name,
                stmt: &stmt,
                lowered: q,
                rows_affected,
                is_copy_out: false,
                record_before_main_fallback,
            };
            queue_flush_query_probe(session, ctx, &target);
        }
        WireStmtKind::CopyOutQuery(q) => {
            let target = FlushQueryTarget {
                portal_name,
                stmt: &stmt,
                lowered: q,
                rows_affected,
                is_copy_out: true,
                record_before_main_fallback,
            };
            queue_flush_query_probe(session, ctx, &target);
        }
        WireStmtKind::Ddl { .. } => {
            session.shared.store.inc_ddl_seen();
            session.pending_flush_ddl_refresh = true;
        }
        WireStmtKind::CopyPassthrough {
            is_from_stdin: true,
        } => session.shared.store.inc_copy_in_passthrough(),
        WireStmtKind::Utility {
            kind,
            affects_search_path,
        } => {
            match kind {
                UtilityKind::DiscardAll => {
                    session.prepared_stmts.clear();
                    session.portals.clear();
                    session.local_schema_overlay = None;
                    session.session_schema = None;
                    session.has_custom_search_path = false;
                }
                UtilityKind::DeallocateAll => {
                    session.prepared_stmts.clear();
                    session.portals.clear();
                }
                UtilityKind::DeallocateNamed(name) => {
                    session.prepared_stmts.remove(name);
                }
                _ => {}
            }
            if *affects_search_path {
                session.pending_flush_ddl_refresh = true;
            }
        }
        WireStmtKind::Skipped { reason } => record_skipped_stmt(session, &stmt, reason),
        WireStmtKind::TxControl(_) | WireStmtKind::CopyPassthrough { .. } => {}
    }
}

fn queue_flush_query_probe(
    session: &mut SessionState,
    ctx: ExtendedExecContext,
    target: &FlushQueryTarget<'_>,
) {
    if let Some(portal) = session.portals.get_mut(target.portal_name) {
        portal.probed = true;
    }
    if target.lowered.is_pg_catalog_only && !session.shared.config.include_pg_catalog {
        session.shared.store.inc_excluded_catalog();
        return;
    }
    let schema = session.effective_schema();
    match compile_with_bound_limits(target.lowered, &ctx, &schema) {
        Ok(probe) if probe.timing == ProbeTiming::ReadOnly && probe.probe_query.is_some() => {
            session
                .pending_deferred_read_probes
                .push(DeferredReadProbe {
                    stmt: target.stmt.clone(),
                    lowered: target.lowered.clone(),
                    probe,
                    params: ctx.params,
                    param_oids: ctx.param_oids,
                    rows_affected: target.rows_affected,
                    is_copy_out: target.is_copy_out,
                });
        }
        Ok(probe) if probe.probe_query.is_none() || target.record_before_main_fallback => {
            record_query_outcome(
                session,
                target.stmt,
                target.lowered,
                &probe,
                WireProbeOutcome::Skipped,
                target.rows_affected,
                target.is_copy_out,
            );
        }
        Ok(_) => {}
        Err(reason) => {
            let reason_str = reason.reason_string();
            session.shared.store.record_unprobeable(UnprobeableRecord {
                shape_hash: target.lowered.shape_hash,
                sql: &target.lowered.canonical_sql,
                op_tag: target.stmt.op_tag.as_deref(),
                reason: &reason_str,
                raw_sql: &target.stmt.raw_sql,
            });
        }
    }
}

pub(crate) fn apply_pre_exec_frames(
    session: &mut SessionState,
    frames: &[RawFrame],
) -> Result<(Vec<String>, StateUndo), WireError> {
    let mut desc_stmts = Vec::new();
    let mut undo = StateUndo::default();
    for frame in frames {
        match frame.tag {
            b'P' => {
                let parsed = parse_parse_msg(&frame.payload)?;
                let prev = session.prepared_stmts.insert(
                    parsed.stmt_name.clone(),
                    PreparedStmtInfo {
                        sql: parsed.sql,
                        declared_param_oids: parsed.param_oids,
                        resolved_param_oids: None,
                    },
                );
                undo.stmts.push((parsed.stmt_name, prev));
            }
            b'B' => {
                let bound = parse_bind_msg(&frame.payload)?;
                let prev = session.portals.insert(
                    bound.portal_name.clone(),
                    BoundPortalInfo {
                        stmt_name: bound.stmt_name,
                        params: bound.params,
                        probed: false,
                    },
                );
                undo.portals.push((bound.portal_name, prev));
            }
            b'D' => {
                let (kind, name) = parse_describe_or_close(&frame.payload)?;
                if kind == b'S' {
                    desc_stmts.push(name);
                }
            }
            _ => {}
        }
    }
    Ok((desc_stmts, undo))
}

pub(crate) fn apply_param_descriptions(
    session: &mut SessionState,
    desc_stmt_names: &[String],
    param_oids: &[Vec<u32>],
) {
    for (name, oids) in desc_stmt_names.iter().zip(param_oids.iter()) {
        if let Some(info) = session.prepared_stmts.get_mut(name) {
            info.resolved_param_oids = Some(oids.clone());
        }
    }
}

pub(crate) fn apply_close_frames(
    session: &mut SessionState,
    frames: &[RawFrame],
) -> Result<(), WireError> {
    for frame in frames {
        if frame.tag != b'C' {
            continue;
        }
        let (kind, name) = parse_describe_or_close(&frame.payload)?;
        match kind {
            b'S' => {
                session.prepared_stmts.remove(&name);
            }
            b'P' => {
                session.portals.remove(&name);
            }
            _ => {}
        }
    }
    Ok(())
}
