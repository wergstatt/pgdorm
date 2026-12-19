//! Golden SQL and soundness invariant tests for structural SQL AST branch coverage.
#![allow(clippy::unwrap_used, clippy::too_many_lines)]

#[macro_use]
mod helpers;

mod builtins_and_volatility;
mod case_coalesce_nullif;
mod ctes_and_set_ops;
mod dml_insert_update_delete;
mod dml_merge_and_locking;
mod joins_and_subqueries;
mod provenance_and_operators;
mod slots_and_binds;
mod stages_and_edge_cases;
mod where_and_predicates;
