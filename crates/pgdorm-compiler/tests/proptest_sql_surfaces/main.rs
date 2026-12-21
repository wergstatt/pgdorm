//! Property-based security audit tests for pgdorm SQL compiler & IR validation surfaces.
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::too_many_lines)]

#[path = "../common/mod.rs"]
mod common;
mod helpers;
mod queries_and_ddl;
mod types_and_params;
