//! Deterministic loopback TCP fault-injector tests for `pgdorm-wire`.
//!
//! Real PostgreSQL cannot deterministically inject 1-byte TCP splits, mid-pipeline EOF,
//! async future cancellation mid-flight, or synthetic `26000`/`0A000` retry responses.
//! These tests spin up an ephemeral `tokio::net::TcpListener` on `127.0.0.1:0` strictly
//! for wire-level fault injection.
#![allow(clippy::unwrap_used, clippy::too_many_lines)]

mod auth_handshake;
mod framing_and_cancel;
mod harness;
mod pipeline_and_retries;
mod pool_and_tx;
mod pooler_and_fusion;
mod probes_pipeline;
mod probes_tx_recovery;
mod resilience_and_listener;
