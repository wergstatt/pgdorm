//! Golden SQL snapshot tests for `INSERT`, `UPDATE`, `DELETE`, `MERGE`, and writable CTEs.

#[path = "../common/mod.rs"]
mod common;
#[macro_use]
mod helpers;

mod insert_update_delete;
mod merge;
