//! Golden SQL and soundness invariant tests for structural SQL AST branch coverage.
#![allow(clippy::unwrap_used, clippy::too_many_lines)]

#[path = "../common/mod.rs"]
mod common;
#[macro_use]
mod helpers;

mod builtins_catalog_and_dynamic;
mod builtins_volatility_allowlist;
mod case_and_coalesce_basic;
mod coalesce_greatest_group_by;
mod cte_nullability_edge_cases;
mod cte_shadowing_and_nullability;
mod dml_insert_update_delete_golden;
mod dml_locking_and_conflict_dedup;
mod dml_merge_arms;
mod dml_nulls_not_distinct_and_batch;
mod join_and_recursive_cte_nullability;
mod joins_lateral_and_bounded;
mod joins_outer_and_inline_corr;
mod provenance_annotations;
mod provenance_filters_and_ops;
mod set_ops_and_cte_propagation;
mod slots_and_bind_dedup;
mod slots_excluded_and_stages;
mod stages_correlated_and_like_escape;
mod stages_six_stage_and_limits;
mod where_precedence_and_sqlfpc;
mod where_short_circuit_and_3vl;
