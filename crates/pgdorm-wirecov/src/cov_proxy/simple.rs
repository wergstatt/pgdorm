//! Simple Query (`'Q'`) single and multi-statement wire interception.

use crate::wire_sql::{parse_wire_sql, LoweredWireQuery, TxControlKind, WireStmt, WireStmtKind};
use pgdorm_compiler::{
    compile_wire_coverage_probe, finalize_probe_hits, CoverageProbe, ProbeTiming,
};
use tokio::io::{AsyncRead, AsyncWrite, AsyncWriteExt};

use crate::cov_proxy::frame::{
    encode_query_frame, encode_ready_frame, parse_command_complete_tag, parse_param_description,
    parse_query_sql, write_frame, RawFrame,
};
use crate::cov_proxy::probe_exec::{exec_silent_control, run_shadow_probe};
use crate::cov_proxy::session::SessionState;
use crate::cov_proxy::store::{hash_raw_sql, ProbedRecord, UnprobeableRecord};
use pgdorm_wire::conn::parse_command_tag_rows;
use pgdorm_wire::conn::probe::WireProbeOutcome;
use pgdorm_wire::error::WireError;

const BEGIN_READ_ONLY: &str = "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY";
const BEGIN_DEFAULT: &str = "BEGIN";

/// Outcome of relaying a single backend execution through `ReadyForQuery`.
#[derive(Debug, Default)]
pub(crate) struct RelayOutcome {
    pub(crate) rows_affected: u64,
    pub(crate) had_error: bool,
    pub(crate) portal_suspended: bool,
    pub(crate) param_oids: Vec<Vec<u32>>,
    pub(crate) exec_outcomes: Vec<(u64, bool)>,
}

struct SimpleLoweredTarget<'a> {
    stmt: &'a WireStmt,
    lowered: &'a LoweredWireQuery,
    frame: &'a RawFrame,
    hold_ready: bool,
    is_copy_out: bool,
}

/// Relay backend frames directly to `client` until `ReadyForQuery ('Z')`.
///
/// Streams `RowDescription`/`DataRow`/`CopyOut`/`Notice`/`Notification` in real time without
/// buffering, pumps client `CopyData`/`CopyDone`/`CopyFail` on `CopyInResponse ('G')`, and
/// optionally holds the final `ReadyForQuery` frame.
pub(crate) async fn relay_until_ready<S, C>(
    backend: &mut S,
    client: &mut C,
    tx_status: &mut u8,
    hold_ready: bool,
) -> Result<RelayOutcome, WireError>
where
    S: AsyncRead + AsyncWrite + Unpin,
    C: AsyncRead + AsyncWrite + Unpin,
{
    let mut outcome = RelayOutcome::default();
    loop {
        let Some(frame) = RawFrame::read_from(backend).await? else {
            return Err(WireError::Protocol(
                "upstream closed unexpectedly while relaying query response".into(),
            ));
        };
        match frame.tag {
            b'C' => {
                let tag = parse_command_complete_tag(&frame.payload);
                outcome.rows_affected = parse_command_tag_rows(&tag);
                outcome.exec_outcomes.push((outcome.rows_affected, false));
                write_frame(client, &frame).await?;
            }
            b'I' => {
                outcome.exec_outcomes.push((0, false));
                write_frame(client, &frame).await?;
            }
            b's' => {
                outcome.portal_suspended = true;
                outcome.exec_outcomes.push((0, true));
                write_frame(client, &frame).await?;
            }
            b't' => {
                if let Ok(oids) = parse_param_description(&frame.payload) {
                    outcome.param_oids.push(oids);
                }
                write_frame(client, &frame).await?;
            }
            b'E' => {
                outcome.had_error = true;
                write_frame(client, &frame).await?;
            }
            b'G' => {
                write_frame(client, &frame).await?;
                pump_copy_in(client, backend).await?;
            }
            b'Z' => {
                if let Some(&status) = frame.payload.first() {
                    *tx_status = status;
                }
                if !hold_ready {
                    write_frame(client, &frame).await?;
                }
                break;
            }
            _ => {
                write_frame(client, &frame).await?;
            }
        }
    }
    Ok(outcome)
}

pub(crate) async fn pump_copy_in<C, S>(client: &mut C, backend: &mut S) -> Result<(), WireError>
where
    C: AsyncRead + Unpin,
    S: AsyncWrite + Unpin,
{
    loop {
        let Some(frame) = RawFrame::read_from(client).await? else {
            return Err(WireError::Protocol(
                "client closed unexpectedly during COPY FROM STDIN".into(),
            ));
        };
        let done = matches!(frame.tag, b'c' | b'f');
        let bytes = frame.encode();
        backend.write_all(&bytes).await?;
        if done {
            backend.flush().await?;
            break;
        }
    }
    Ok(())
}

/// Handle one client Simple Query (`'Q'`) frame.
pub(crate) async fn handle_simple_query<S, C>(
    session: &mut SessionState,
    backend: &mut S,
    client: &mut C,
    frame: &RawFrame,
) -> Result<(), WireError>
where
    S: AsyncRead + AsyncWrite + Unpin,
    C: AsyncRead + AsyncWrite + Unpin,
{
    session.prepared_stmts.remove("");
    session.portals.remove("");
    if session.tx_status == b'E' {
        let prev_tx = session.tx_status;
        write_frame(backend, frame).await?;
        relay_until_ready(backend, client, &mut session.tx_status, true).await?;
        session.sync_tx_transition(prev_tx, backend, client).await?;
        write_frame(client, &encode_ready_frame(session.tx_status)).await?;
        return Ok(());
    }
    let raw_sql = parse_query_sql(&frame.payload)?;
    let stmts = parse_wire_sql(&raw_sql, &[]);
    if stmts.is_empty() {
        write_frame(backend, frame).await?;
        relay_until_ready(backend, client, &mut session.tx_status, false).await?;
        return Ok(());
    }
    if stmts.len() == 1 {
        let stmt = &stmts[0];
        execute_single_simple(session, backend, client, stmt, frame, false).await?;
        return Ok(());
    }
    execute_multi_simple(session, backend, client, &stmts).await
}

async fn execute_multi_simple<S, C>(
    session: &mut SessionState,
    backend: &mut S,
    client: &mut C,
    stmts: &[WireStmt],
) -> Result<(), WireError>
where
    S: AsyncRead + AsyncWrite + Unpin,
    C: AsyncRead + AsyncWrite + Unpin,
{
    let has_tx_ctrl = stmts
        .iter()
        .any(|s| matches!(s.kind, WireStmtKind::TxControl(_)));
    let has_non_tx = stmts.iter().any(WireStmt::is_non_transactional);
    let need_implicit_tx = session.tx_status == b'I' && !has_tx_ctrl && !has_non_tx;

    if need_implicit_tx {
        exec_silent_control(backend, client, &mut session.tx_status, BEGIN_DEFAULT).await?;
    }

    let mut aborted = false;
    for stmt in stmts {
        let sub_frame = encode_query_frame(&stmt.raw_sql);
        let outcome =
            execute_single_simple(session, backend, client, stmt, &sub_frame, true).await?;
        if outcome.had_error {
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

pub(crate) async fn maybe_send_ready<C: AsyncWrite + Unpin>(
    client: &mut C,
    tx_status: u8,
    hold_ready: bool,
) -> Result<(), WireError> {
    if !hold_ready {
        write_frame(client, &encode_ready_frame(tx_status)).await?;
    }
    Ok(())
}

pub(crate) fn record_skipped_stmt(
    session: &SessionState,
    stmt: &WireStmt,
    reason: &pgdorm_compiler::ProbeSkipReason,
) {
    let reason_str = reason.reason_string();
    session.shared.store.record_unprobeable(UnprobeableRecord {
        shape_hash: hash_raw_sql(&stmt.raw_sql),
        sql: &stmt.raw_sql,
        op_tag: stmt.op_tag.as_deref(),
        reason: &reason_str,
        raw_sql: &stmt.raw_sql,
    });
}

async fn execute_single_simple<S, C>(
    session: &mut SessionState,
    backend: &mut S,
    client: &mut C,
    stmt: &WireStmt,
    frame: &RawFrame,
    hold_ready: bool,
) -> Result<RelayOutcome, WireError>
where
    S: AsyncRead + AsyncWrite + Unpin,
    C: AsyncRead + AsyncWrite + Unpin,
{
    match &stmt.kind {
        WireStmtKind::Query(q) => {
            let target = SimpleLoweredTarget {
                stmt,
                lowered: q,
                frame,
                hold_ready,
                is_copy_out: false,
            };
            return execute_lowered_simple(session, backend, client, &target).await;
        }
        WireStmtKind::CopyOutQuery(q) => {
            let target = SimpleLoweredTarget {
                stmt,
                lowered: q,
                frame,
                hold_ready,
                is_copy_out: true,
            };
            return execute_lowered_simple(session, backend, client, &target).await;
        }
        WireStmtKind::Ddl { .. } => session.shared.store.inc_ddl_seen(),
        WireStmtKind::CopyPassthrough {
            is_from_stdin: true,
        } => session.shared.store.inc_copy_in_passthrough(),
        _ => {}
    }
    let prev_tx = session.tx_status;
    write_frame(backend, frame).await?;
    let out = relay_until_ready(backend, client, &mut session.tx_status, true).await?;
    if !out.had_error {
        apply_non_query_post_hook(session, stmt, backend, client).await?;
    } else {
        session.sync_tx_transition(prev_tx, backend, client).await?;
    }
    maybe_send_ready(client, session.tx_status, hold_ready).await?;
    Ok(out)
}

pub(crate) fn is_temp_ddl_sql(raw_sql: &str) -> bool {
    let mut words = raw_sql
        .split(|c: char| !(c.is_ascii_alphanumeric() || c == '_'))
        .filter(|w| !w.is_empty());
    let first = words.next().unwrap_or("");
    let second = words.next().unwrap_or("");
    first.eq_ignore_ascii_case("create")
        && (second.eq_ignore_ascii_case("temp")
            || second.eq_ignore_ascii_case("temporary")
            || second.eq_ignore_ascii_case("local"))
}

pub(crate) async fn apply_non_query_post_hook<S, C>(
    session: &mut SessionState,
    stmt: &WireStmt,
    backend: &mut S,
    client: &mut C,
) -> Result<(), WireError>
where
    S: AsyncRead + AsyncWrite + Unpin,
    C: AsyncWrite + Unpin,
{
    match &stmt.kind {
        WireStmtKind::TxControl(kind) => {
            session
                .apply_tx_control_success(*kind, backend, client)
                .await?;
        }
        WireStmtKind::Utility {
            kind,
            affects_search_path,
        } => {
            session
                .apply_utility_success(kind, *affects_search_path, backend, client)
                .await?;
        }
        WireStmtKind::Ddl { .. } => {
            let is_temp = is_temp_ddl_sql(&stmt.raw_sql);
            session
                .refresh_schema_after_ddl(backend, client, is_temp)
                .await?;
        }
        WireStmtKind::Skipped { reason } => record_skipped_stmt(session, stmt, reason),
        WireStmtKind::CopyPassthrough { .. }
        | WireStmtKind::Query(_)
        | WireStmtKind::CopyOutQuery(_) => {}
    }
    Ok(())
}

async fn execute_lowered_simple<S, C>(
    session: &mut SessionState,
    backend: &mut S,
    client: &mut C,
    target: &SimpleLoweredTarget<'_>,
) -> Result<RelayOutcome, WireError>
where
    S: AsyncRead + AsyncWrite + Unpin,
    C: AsyncRead + AsyncWrite + Unpin,
{
    if target.lowered.is_pg_catalog_only && !session.shared.config.include_pg_catalog {
        session.shared.store.inc_excluded_catalog();
        write_frame(backend, target.frame).await?;
        return relay_until_ready(backend, client, &mut session.tx_status, target.hold_ready).await;
    }

    session.ensure_fresh_schema(backend, client).await?;
    let schema = session.effective_schema();
    let probe = match compile_wire_coverage_probe(&target.lowered.ast, &schema) {
        Ok(p) => p,
        Err(reason) => {
            write_frame(backend, target.frame).await?;
            let out = relay_until_ready(backend, client, &mut session.tx_status, true).await?;
            if !out.had_error {
                let reason_str = reason.reason_string();
                session.shared.store.record_unprobeable(UnprobeableRecord {
                    shape_hash: target.lowered.shape_hash,
                    sql: &target.lowered.canonical_sql,
                    op_tag: target.stmt.op_tag.as_deref(),
                    reason: &reason_str,
                    raw_sql: &target.stmt.raw_sql,
                });
            }
            if !target.hold_ready {
                write_frame(client, &encode_ready_frame(session.tx_status)).await?;
            }
            return Ok(out);
        }
    };

    if probe.probe_query.is_none() {
        write_frame(backend, target.frame).await?;
        let out = relay_until_ready(backend, client, &mut session.tx_status, true).await?;
        if !out.had_error {
            record_query_outcome(
                session,
                target.stmt,
                target.lowered,
                &probe,
                WireProbeOutcome::Skipped,
                out.rows_affected,
                target.is_copy_out,
            );
        }
        if !target.hold_ready {
            write_frame(client, &encode_ready_frame(session.tx_status)).await?;
        }
        return Ok(out);
    }

    run_probed_simple_tx(session, backend, client, target, &probe).await
}

async fn run_probed_simple_tx<S, C>(
    session: &mut SessionState,
    backend: &mut S,
    client: &mut C,
    target: &SimpleLoweredTarget<'_>,
    probe: &CoverageProbe,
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
        probe_outcome =
            run_shadow_probe(backend, client, &mut session.tx_status, probe, &[], &[]).await?;
    }

    write_frame(backend, target.frame).await?;
    let out = relay_until_ready(backend, client, &mut session.tx_status, true).await?;

    if !out.had_error && probe.timing == ProbeTiming::ReadOnly && session.tx_status == b'T' {
        probe_outcome =
            run_shadow_probe(backend, client, &mut session.tx_status, probe, &[], &[]).await?;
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
            target.stmt,
            target.lowered,
            probe,
            probe_outcome,
            out.rows_affected,
            target.is_copy_out,
        );
    }
    if !target.hold_ready {
        write_frame(client, &encode_ready_frame(session.tx_status)).await?;
    }
    Ok(out)
}

pub(crate) fn record_query_outcome(
    session: &SessionState,
    stmt: &WireStmt,
    lowered: &LoweredWireQuery,
    probe: &CoverageProbe,
    outcome: WireProbeOutcome,
    rows_affected: u64,
    is_copy_out: bool,
) {
    if is_copy_out {
        session.shared.store.inc_copy_out_unwrapped();
    }
    let (hits, err_msg) = match outcome {
        WireProbeOutcome::Hits {
            sql_hits,
            attempted_rows,
        } => (
            finalize_probe_hits(probe, &sql_hits, rows_affected, attempted_rows),
            None,
        ),
        WireProbeOutcome::Error(msg) => (
            finalize_probe_hits(probe, &[], rows_affected, None),
            Some(msg),
        ),
        WireProbeOutcome::Skipped => (finalize_probe_hits(probe, &[], rows_affected, None), None),
    };
    let probe_sql = session
        .shared
        .config
        .capture_probe_sql
        .then(|| probe.probe_query.as_ref().map(|q| q.sql.as_str()))
        .flatten();
    session.shared.store.record_probed(ProbedRecord {
        shape_hash: lowered.shape_hash,
        sql: &lowered.canonical_sql,
        op_tag: stmt.op_tag.as_deref(),
        branches: &probe.branches,
        hits: &hits,
        probe_error: err_msg.as_deref(),
        probe_sql,
        probe_timing: probe.probe_query.as_ref().map(|_| probe.timing),
        raw_sql: &stmt.raw_sql,
    });
}
