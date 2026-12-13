//! Pure-Rust PostgreSQL v3 wire-level SQL AST branch coverage parser and loopback proxy.
#![cfg_attr(
    test,
    allow(
        clippy::expect_used,
        clippy::unwrap_used,
        clippy::cognitive_complexity,
        clippy::too_many_lines
    )
)]

pub mod cov_proxy;
pub mod wire_sql;

pub use cov_proxy::{ProxyConfig, ProxyQuerySnapshot, ProxyStats, WireCoverageProxy};
pub use wire_sql::{
    parse_wire_sql, split_sql_statements, LoweredWireQuery, SqlSlice, TxControlKind, UtilityKind,
    WireStmt, WireStmtKind,
};
