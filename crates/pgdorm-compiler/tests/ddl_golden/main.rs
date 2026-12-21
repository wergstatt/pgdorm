//! Canonical PostgreSQL 18+ DDL golden snapshot and validation tests.
#![allow(clippy::cognitive_complexity, clippy::too_many_lines)]

#[path = "../common/mod.rs"]
mod common;
#[macro_use]
mod helpers;

mod collations_and_maintenance;
mod comments_and_indexes;
mod core_ddl;
mod security_and_rbac;
mod tables_and_constraints;
