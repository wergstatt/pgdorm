//! Deterministic loopback TCP fault-injector tests for `pgdorm-wire`.
//!
//! Real PostgreSQL cannot deterministically inject 1-byte TCP splits, mid-pipeline EOF,
//! async future cancellation mid-flight, or synthetic `26000`/`0A000` retry responses.
//! These tests spin up an ephemeral `tokio::net::TcpListener` on `127.0.0.1:0` strictly
//! for wire-level fault injection.
#![allow(clippy::unwrap_used, clippy::too_many_lines)]

mod auth_handshake;
mod cloud_resilience;
mod copy_in;
mod copy_in_cancel;
mod dsn_and_session_attrs;
mod framing_and_cancel;
mod harness;
mod harness_replies;
mod listener_reconnect;
mod pipeline_and_retries;
mod pipeline_reconcile;
mod pool_and_tx;
mod pool_and_tx_guards;
mod pool_and_tx_server;
mod pooler_and_fusion;
mod probes_abort_recovery;
mod probes_pipeline;
mod probes_streams;
mod probes_tx_recovery;
mod sasl_and_stream_errors;
mod write_safety_and_pooler;
