# `pgdorm` Test Suite

Every claim `pgdorm` makes is a test: the SQL it emits, the round trips it needs, the query plans it chooses, the migrations it plans, and the examples in the docs. Nothing is mocked — the 4-tier verification pyramid (`unit`, `integration`, `docs`, and `typing` + `architecture`) runs against live PostgreSQL 18/19 and PgBouncer, shares one canonical Dormitory schema (`examples/schema/` via `tests/test_support/dorm.py`), and dogfoods Structural SQL AST Branch Coverage (`--pgdorm-sql-cov`, enforced at `100%` by `sql-coverage-combine`) alongside 100% Python statement and branch coverage.

## Running the tests

| Goal | Command |
| :--- | :--- |
| Quick check, no database | `uv run --no-sync pytest -m "unit or typing or architecture" --snapshot-warn-unused` |
| Live PostgreSQL integration + SQL AST branch coverage | `uv run --no-sync pytest -n 4 --pg=19 -m integration --pgdorm-sql-cov --pgdorm-sql-cov-source=pgdorm` |
| Tutorials & docs (`__wire__/` + `__probes__/` SQL) | `uv run --no-sync pytest -m docs` |
| Full pre-push DAG (100% Python & `100%` `sql-coverage-combine`) | `uv run --no-sync python tools/verify.py --stage pre-push` |
| Refresh this page | `uv run --no-sync pytest --update-readmes` |

Tests that need PostgreSQL start a throwaway container on their own (pass `--pg=18,19` and `--pgbouncer` for the full server/pooler matrix).

## What each kind of test proves

| Folder | Marker | Needs PostgreSQL | Proves that… | Modules |
| :--- | :--- | :---: | :--- | :---: |
| [`tests/unit/`](./unit/) | `unit` | no | Pure logic: SQL compilation, schema rules, migration planning | 206 |
| [`tests/integration/`](./integration/) | `integration` | yes | Every feature against live PostgreSQL 18/19, directly and behind PgBouncer, with 1-RTT, `EXPLAIN`, and SQL AST branch coverage proofs | 190 |
| [`tests/docs/`](./docs/) | `docs` | yes | Every tutorial runs and prints exactly what the docs claim, live `__wire__/` and `__probes__/` SQL included | 4 |
| [`tests/compat/`](./compat/) | `unit` | no | Older release snapshots still load and diff | 1 |
| [`tests/typing/`](./typing/) | `typing` | no | Correct code type-checks; wrong code is rejected | 5 |
| [`tests/architecture/`](./architecture/) | `architecture` | no | Layering, size budgets and repository-wide rules hold | 11 |
| [`tests/test_support/`](./test_support/) | `—` | — | Shared Dormitory schema (`dorm.py`), fixtures, seed data and database helpers (no tests) | 20 |

## Where the code lives

![Codebase SLOC breakdown](../docs/assets/art/diagrams/codebase_loc.svg)

*Non-blank, non-comment SLOC across the repository. The inner ring splits production code into pure-Python subsystems (`python/pgdorm/` plus `python/_pgdorm_pytest/`) alongside Tests, Docs & Examples, and Tools & Bench; the outer ring breaks each down further into the 6 core subsystems and 4 test tiers. Refresh with `uv run --no-sync python tools/archmap loc-chart`.*

## Rules the repository enforces

These hold for every commit; the architecture tests fail otherwise.

| Rule | Checked in |
| :--- | :--- |
| Import layering, facade-only cross-package imports, no sibling cycles (11 contracts in `pyproject.toml`) | `lint-imports` via [`test_archmap.py`](./architecture/test_archmap.py) |
| File-size and cognitive-complexity ratchet (`tools/archmap/budget.toml`) | [`test_archmap.py`](./architecture/test_archmap.py) |
| Architecture diagrams and `tools/archmap/snapshot.json` match the live code | [`test_archmap.py`](./architecture/test_archmap.py) |
| `_`-prefixed private modules, no import of an enclosing package facade, no `if TYPE_CHECKING:` | [`test_layers.py`](./architecture/test_layers.py) |
| Tests import only public facades and form a strict tree (siblings, ancestors, or `tests.test_support`) | [`test_layers.py`](./architecture/test_layers.py) |
| Zero mocking, zero raw SQL, frozen/kw-only/slotted dataclasses & executor/CLI boundaries | [`test_invariants.py`](./architecture/test_invariants.py) |
| Typing-boundary comments, zero internal `TypedDict` & facade `__all__` hygiene | [`test_typing_invariants.py`](./architecture/test_typing_invariants.py) |
| Native PEP 649 annotations (no `from __future__ import annotations`) & CI/hook parity | [`test_ci_parity.py`](./architecture/test_ci_parity.py) |

## Inventory

Every test module, grouped by folder. *Shared helpers* lists what a folder borrows from elsewhere in `tests/`.

<details>
<summary><strong><code>tests/unit/</code></strong> — 7 scopes · 206 modules</summary>

| Scope | Modules | Shared helpers |
| :--- | :--- | :--- |
| [`tests/unit/`](./unit/) | `test_bench_proxy_load`, `test_compat_layer`, `test_coverage_edge_branches`, `test_cte_hoist_unnest_ergonomics`, `test_import_startup`, `test_public_submodules`, `test_py315_features`, `test_testing_helpers` | `test_support`, `test_support.dorm`, `test_support.wire_stubs` |
| [`docs/`](./unit/docs/) | `test_doc_guide_recipes`, `test_doc_guide_snippets` | `test_support.dorm`, `test_support.model_fixtures` |
| [`migrate/`](./unit/migrate/) | `test_app_lint_defer_and_cli_dx`, `test_apply_ddl_lock_policy`, `test_atomic_migration`, `test_backfill_and_partitions`, `test_canon_errors_and_batching`, `test_catalog_edge_cases`, `test_cli_init_and_doctor`, `test_cli_render_hazards_and_renames`, `test_closed_world_and_objects`, `test_column_grants_and_table_storage_params`, `test_comments`, `test_constraint_precheck_and_cleanup`, `test_ddl_wire_features`, `test_declarative_ops_and_enums`, `test_deferrable_fks`, `test_ergonomics`, `test_exec_cli_edge_cases`, `test_hash_mismatch_recovery`, `test_ident_and_type_canonicalization`, `test_migrate_pure`, `test_migrate_surface`, `test_migration_versioning`, `test_multischema_and_enums`, `test_multischema_cli`, `test_not_enforced_constraints`, `test_ops_golden_contracts`, `test_partitioned_index_and_cli_guards`, `test_plan_column_and_diff_contracts`, `test_plan_constraint_contracts`, `test_plan_edge_cases`, `test_plan_index_and_lifecycle_contracts`, `test_plan_objects_and_misc_contracts`, `test_plan_ops_edge_cases`, `test_plan_rbac_and_replay_contracts`, `test_plan_replay_state_and_diff_contracts`, `test_plan_rls_and_table_contracts`, `test_policy_cmd_and_typed_ops`, `test_prerequisites`, `test_range_partition_cutover`, `test_rbac_migrations`, `test_read_only_drift_exclusion`, `test_rebase_and_squash`, `test_render_and_dry_run`, `test_render_multiline_and_partitions`, `test_replay_and_historical_tables`, `test_replay_and_order`, `test_required_extensions`, `test_role_introspection_and_batch_flush`, `test_roundtrip_and_guards`, `test_scaffold_and_constraints`, `test_skills_cli`, `test_snapshot_field_reflection`, `test_snapshot_serde_property`, `test_unified_registry_and_objects` | `test_support.dorm`, `test_support.model_fixtures`, `test_support.model_schema_fixtures`, `test_support.plan_builders`, `test_support.rbac_fixtures`, `test_support.wire_stubs` |
| [`model/`](./unit/model/) | `test_annotated_pydantic_rules`, `test_column_and_temporal_ergonomics`, `test_comments`, `test_constraint_and_generated_rules`, `test_ddl_expr`, `test_enums`, `test_expr_extensions_and_guardrails`, `test_expr_render_stability`, `test_expr_table_scope`, `test_fts_and_trigram`, `test_geom_case_xmax_and_options`, `test_identity_public_id_and_registry`, `test_index_ordering`, `test_interval_and_expr_guards`, `test_jsonb_and_arith_exprs`, `test_model_branch_coverage`, `test_model_schema_branch_coverage`, `test_model_sugar`, `test_model_surface`, `test_policy_of`, `test_rbac_and_rls`, `test_registry_describe`, `test_schema_lint_guardrails`, `test_schema_rules`, `test_secret_and_ergonomics`, `test_setting_and_closed_world`, `test_type_tables_and_sti_rules` | `test_support.abstract_types`, `test_support.dorm`, `test_support.ext_fixtures`, `test_support.external_fk_fixtures`, `test_support.model_fixtures`, `test_support.model_schema_fixtures`, `test_support.pg_catalog`, `test_support.rbac_fixtures` |
| [`query/`](./unit/query/) | `test_asof_and_nearest_joins`, `test_casts_extract_and_custom_arrays`, `test_conflict_agg_and_tx_ergonomics`, `test_conjunction_precedence`, `test_cte_not_null_propagation`, `test_immutable_column_dml_guards`, `test_include_through_dedup`, `test_insert_by_name`, `test_insert_by_name_overrides`, `test_insert_select_and_cte`, `test_into_nested`, `test_into_nested_includes`, `test_into_nested_tables`, `test_into_nested_targets`, `test_into_pydantic_tuple`, `test_into_rows_plus_expr`, `test_json_schema_parity`, `test_json_setop_funcs_and_cte_tags`, `test_keyed_fixpoint_unit`, `test_merge_by_name`, `test_merge_by_name_clauses`, `test_merge_cte_and_window_funcs`, `test_multi_level_includes`, `test_multi_table_dml_and_combinators`, `test_niladic_keywords_unnest_dml_and_copy_in`, `test_predicates_and_func_sources`, `test_prepared_bind_and_system_cols`, `test_query_ast_edge_cases`, `test_query_ast_edge_cases_2`, `test_query_compile`, `test_query_compile_edge_cases`, `test_query_compile_edge_cases_2`, `test_query_compile_edge_cases_3`, `test_query_compile_exprs`, `test_query_compile_guardrails`, `test_query_dml_soundness_and_ergonomics`, `test_query_surface`, `test_query_surface_batch_and_ddl`, `test_range_contains_and_bind_errors`, `test_returning_qualification`, `test_returning_ref_and_on_conflict_stamps`, `test_row_lock_validation`, `test_seek_nullability_and_supplied_upserts`, `test_select_clauses_and_correlation`, `test_semi_anti_joins`, `test_server_json_compiler`, `test_shape_hash_custom_types`, `test_shapes`, `test_sql_fmt`, `test_sti_dml_and_param_limit`, `test_to_one_include`, `test_typed_exprs`, `test_typed_handles_soundness_and_ergonomics`, `test_unnest_alias_guardrails`, `test_update_many` | `test_support.abstract_types`, `test_support.codecs_ddl_fixtures`, `test_support.dorm`, `test_support.ext_fixtures`, `test_support.external_fk_fixtures`, `test_support.model_fixtures`, `test_support.rbac_fixtures` |
| [`runtime/`](./unit/runtime/) | `test_advisory_locks`, `test_codecs_hydration_edge_cases_2`, `test_commit_cancel_and_cleanup`, `test_database_ddl`, `test_describe_and_verify_queries`, `test_drop_partition_and_listener_gap`, `test_encoder_matrix`, `test_exec_pool_edge_cases`, `test_exec_pool_edge_cases_2`, `test_exec_pool_edge_cases_3`, `test_ext_types`, `test_hydrate_nested_fastpath`, `test_include_and_partition_guards`, `test_listen_pooler_detection`, `test_pool_engine_concurrency`, `test_read_path_parity_unit`, `test_role_scoping_and_rbac_bootstrap`, `test_row_program`, `test_runtime_guardrails_and_listen`, `test_runtime_safety_guards`, `test_shortcuts_and_pipelines`, `test_sql_coverage_export`, `test_sql_coverage_extraction`, `test_sql_coverage_helpers`, `test_sql_coverage_inspect`, `test_sql_coverage_inspect_profiles`, `test_sql_coverage_prepared_xdist`, `test_sql_coverage_unit`, `test_sql_coverage_validation`, `test_stmt_index_defer_and_sti_patch`, `test_stream_and_listener_resilience`, `test_telemetry_timing_and_tx_grouping`, `test_tx_cancellation_and_close`, `test_unknown_enum_member_error`, `test_wire_decode_fastpaths`, `test_wire_primitives_edge_cases`, `test_wire_primitives_edge_cases_2` | `test_support.dorm`, `test_support.ext_fixtures`, `test_support.external_fk_fixtures`, `test_support.model_fixtures`, `test_support.model_schema_fixtures`, `test_support.rbac_fixtures`, `test_support.sql_cov_helpers`, `test_support.wire_stubs` |
| [`testing/`](./unit/testing/) | `_plugin_helpers`, `_sql_cov_helpers`, `test_assert_matches`, `test_assert_wire`, `test_discover_annotations`, `test_factory`, `test_native_pg_and_warm_docker`, `test_optional_extra_hints`, `test_registry_fixtures_and_rls_cov`, `test_rollback_and_template_fixtures`, `test_sql_cov_assertions`, `test_sql_cov_compiler_edge_cases`, `test_sql_cov_merge_and_embedded`, `test_sql_cov_runtime_edge_cases`, `test_sql_cov_wcte_volatile_skip_locked`, `test_sql_coverage_attribution`, `test_sql_coverage_large_masks_and_isolation`, `test_sql_coverage_payload_merge`, `test_sql_coverage_plugin_cli`, `test_sql_coverage_plugin_reports`, `test_sql_coverage_plugin_xdist`, `test_testing_helpers_edge_cases`, `test_vet_plans` | `test_support.dorm`, `test_support.model_fixtures`, `test_support.rbac_fixtures`, `test_support.sql_cov_helpers` |

</details>

<details>
<summary><strong><code>tests/integration/</code></strong> — 30 scopes · 190 modules</summary>

| Scope | Modules | Shared helpers |
| :--- | :--- | :--- |
| [`analytics/`](./integration/analytics/) | `test_keyset_and_locks`, `test_rollup_and_grouping`, `test_self_join`, `test_windows_and_qualify` | `test_support.dorm`, `test_support.factories` |
| [`codecs/`](./integration/codecs/) | `test_codec_boundary_invariants`, `test_codec_roundtrip_property`, `test_codecs`, `test_extension_types`, `test_partition_ddl_safety`, `test_pg18_capability_gating`, `test_timestamp_and_schema_drift`, `test_type_decorators_and_enums` | `test_support.codecs_ddl_fixtures`, `test_support.dorm`, `test_support.ext_fixtures`, `test_support.factories`, `test_support.model_fixtures` |
| [`crud/`](./integration/crud/) | `test_crud_verbs`, `test_include_parity_live`, `test_into_include_live`, `test_into_nested_tables_live`, `test_into_projections`, `test_into_pydantic_and_dml`, `test_multi_level_includes_live`, `test_quickstart`, `test_readonly` | `test_support.dorm`, `test_support.factories`, `test_support.model_fixtures` |
| [`ddl/`](./integration/ddl/) | `test_ddl_wire_pg18` | `test_support.dorm` |
| [`docs/`](./integration/docs/) | `test_doc_quickstart_and_library`, `test_field_notes_enums`, `test_field_notes_hydration`, `test_field_notes_uow`, `test_field_notes_wire_json` | `test_support.dorm` |
| [`features/pg18/`](./integration/features/pg18/) | `test_pg18` | `test_support.dorm`, `test_support.factories`, `test_support.model_fixtures` |
| [`features/pg19/`](./integration/features/pg19/) | `test_pg19` | `test_support.dorm` |
| [`graph/`](./integration/graph/) | `test_lateral_and_split`, `test_recursive_cte`, `test_set_ops` | `test_support.dorm`, `test_support.factories` |
| [`migrations/`](./integration/migrations/) | `schema`, `test_adoption_atomicity`, `test_backfill_and_partitions`, `test_canon_privileges_and_scale`, `test_cli`, `test_column_type_change_ordering`, `test_comment_migrations`, `test_constraint_convergence`, `test_crash_recovery_and_dual_pool`, `test_cross_boundary_fk_inheritance`, `test_data_preservation`, `test_deferrable_fks`, `test_drift_model_parity_live`, `test_failed_migration_retry_live`, `test_historical_backfill_and_offline_render`, `test_index_introspection_convergence`, `test_lease_cancellation_live`, `test_lease_recovery_live`, `test_ledger_layout`, `test_locks_and_recovery`, `test_migration_concurrency_and_assimilation`, `test_migration_drift_and_history_integrity`, `test_migration_safety_and_isolation`, `test_migration_sql_coverage`, `test_migration_sql_coverage_completeness`, `test_multischema_and_extensions`, `test_online_cutover_atomic_and_precheck_live`, `test_online_ddl_and_hazards`, `test_online_ddl_maintenance`, `test_online_partitioned_index_and_recovery_live`, `test_pool_mode_roundtrip`, `test_rbac_rls_migrations`, `test_rbac_role_adoption_and_membership`, `test_rebase_and_squash_live`, `test_render_and_dry_run_live`, `test_required_extensions`, `test_rls_drift_and_ordering`, `test_roundtrip_invariant`, `test_schema_evolution_convergence`, `test_starter_e2e`, `test_sync_lifecycle`, `test_table_rename_render_live`, `test_type_roundtrip`, `test_type_table_seed_convergence`, `test_unified_registry_and_objects`, `test_unique_replacement_ordering`, `test_versioned_and_evolution`, `typecheck` | `test_support.dorm`, `test_support.fixtures`, `test_support.model_fixtures`, `test_support.model_schema_fixtures`, `test_support.onboarding`, `test_support.rbac_fixtures`, `test_support.sql` |
| [`model/`](./integration/model/) | `test_model_schema_live` | `test_support.model_schema_fixtures` |
| [`models/`](./integration/models/) | `test_bind_and_system_col_matrix`, `test_index_names`, `test_inheritance_and_hydration_guardrails`, `test_schema_ddl_guardrails`, `test_timestamp_stamps` | `test_support`, `test_support.dorm`, `test_support.factories`, `test_support.model_fixtures` |
| [`models/grid/`](./integration/models/grid/) | `test_grid`, `typecheck` | `test_support.dorm`, `test_support.factories` |
| [`models/inheritance/`](./integration/models/inheritance/) | `test_inheritance`, `typecheck` | `test_support.dorm`, `test_support.factories`, `test_support.model_schema_fixtures` |
| [`models/mixins/`](./integration/models/mixins/) | `test_mixins`, `typecheck` | `test_support.dorm`, `test_support.factories` |
| [`models/partitioning/`](./integration/models/partitioning/) | `test_partitioning`, `typecheck` | `test_support.dorm`, `test_support.factories` |
| [`plans/`](./integration/plans/) | `test_plans` | `test_support.dorm`, `test_support.factories` |
| [`query/`](./integration/query/) | `test_asof_and_nearest_joins`, `test_conjunction_precedence_live`, `test_correlated_subqueries_and_distinct`, `test_expr_cache_and_grouping`, `test_expr_oracle_property`, `test_expr_precedence_oracle`, `test_expr_type_decorator_binding`, `test_expressions_and_json_mode`, `test_expressions_casts_and_enums`, `test_extension_schema_operators`, `test_func_and_unnest_sources_live`, `test_func_grammar_keywords`, `test_func_int_coercion`, `test_include_through_dedup_live`, `test_insert_from_select_by_name_live`, `test_int_true_division`, `test_json_and_algebra_oracle_property`, `test_json_schema_parity_live`, `test_keyset_seek_live`, `test_merge_cte_and_window_funcs`, `test_multi_table_dml_and_lateral`, `test_output_equivalence`, `test_predicates_funcs_and_typed_jsonb`, `test_query_joins_ctes_and_hydration_invariants`, `test_query_sql_boundaries_and_dml_safety`, `test_relational_oracle`, `test_semi_anti_joins`, `test_shapes_live`, `test_table_scope_validation_live`, `test_tuple_membership_unnest` | `test_support.codecs_ddl_fixtures`, `test_support.dorm`, `test_support.ext_fixtures`, `test_support.external_fk_fixtures`, `test_support.factories`, `test_support.model_fixtures`, `test_support.onboarding`, `test_support.rbac_fixtures` |
| [`relations/composite/`](./integration/relations/composite/) | `test_composite`, `typecheck` | `test_support.dorm`, `test_support.factories` |
| [`relations/links/`](./integration/relations/links/) | `test_links` | `test_support.dorm`, `test_support.factories` |
| [`runtime/`](./integration/runtime/) | `test_concurrency_anomalies`, `test_copy_in_keywords_and_unnest_dml`, `test_describe_and_query_verify`, `test_dual_pool_and_rbac_race`, `test_freethreaded_concurrency`, `test_pool_drop_all`, `test_pool_graceful_close`, `test_pool_isolation_and_cancellation`, `test_pooler_isolation_and_recovery`, `test_prepared_col_cache`, `test_query_runtime_and_migrate_features`, `test_rbac_runtime_and_bootstrap`, `test_read_path_parity_live`, `test_read_pool_guardrails`, `test_runtime_safety_live`, `test_shortcuts_and_read_pipeline`, `test_soak_and_recovery`, `test_telemetry_enum_and_locks_live`, `test_tx_lifecycle_and_timeouts`, `test_tx_pipeline_stateful_property`, `test_wire_pipeline_and_codec_framing` | `test_support.codecs_ddl_fixtures`, `test_support.dorm`, `test_support.external_fk_fixtures`, `test_support.factories`, `test_support.model_fixtures`, `test_support.onboarding`, `test_support.rbac_fixtures` |
| [`runtime/cloud/`](./integration/runtime/cloud/) | `test_cloud_pooler_and_smoke`, `test_cloud_tls`, `test_doctor` | `test_support.dorm` |
| [`runtime/listen/`](./integration/runtime/listen/) | `test_listen` | `test_support.dorm` |
| [`runtime/pgbouncer/`](./integration/runtime/pgbouncer/) | `schema`, `test_pgbouncer`, `test_pool_temp_stage_hygiene` | `test_support.dorm`, `test_support.onboarding` |
| [`runtime/pipelining/`](./integration/runtime/pipelining/) | `test_pipelining`, `typecheck` | `test_support.dorm`, `test_support.factories`, `test_support.pg_catalog` |
| [`runtime/telemetry/`](./integration/runtime/telemetry/) | `test_telemetry`, `typecheck` | `test_support.dorm` |
| [`runtime/web/`](./integration/runtime/web/) | `test_web`, `typecheck` | `test_support.dorm` |
| [`runtime/wire/`](./integration/runtime/wire/) | `test_resilience_and_ergonomics`, `test_wire`, `test_wire_protocol_edge_cases`, `typecheck` | `test_support.dorm` |
| [`staging/`](./integration/staging/) | `schema`, `test_staging`, `typecheck` | `test_support.dorm`, `test_support.external_fk_fixtures`, `test_support.factories` |
| [`testing/`](./integration/testing/) | `_branch_helpers`, `_isolation_helpers`, `test_factory_live`, `test_isolated_db_and_reset`, `test_make_db_fixtures_live`, `test_native_pg_and_isolation_modes`, `test_pg_catalog_builtins_parity`, `test_sql_cov_branch_3vl`, `test_sql_cov_branch_cte_setops`, `test_sql_cov_branch_dml`, `test_sql_cov_branch_merge_and_cte_dml`, `test_sql_cov_branch_select_stages`, `test_sql_cov_branch_short_circuit`, `test_sql_cov_live_core`, `test_sql_cov_live_parity_and_xdist`, `test_sql_cov_live_schema_and_prepared`, `test_sql_cov_observability_and_pooler`, `test_sql_cov_pipeline_and_savepoints`, `test_sql_cov_streams_and_side_effects`, `test_sql_coverage_xdist_and_concurrency` | `test_support.dorm`, `test_support.external_fk_fixtures`, `test_support.factories`, `test_support.fixtures`, `test_support.model_fixtures`, `test_support.onboarding`, `test_support.pg_catalog`, `test_support.rbac_fixtures` |
| [`topology/`](./integration/topology/) | `test_keyed_fixpoint` | — |

</details>

<details>
<summary><strong><code>tests/docs/</code></strong> — 1 scope · 4 modules</summary>

| Scope | Modules | Shared helpers |
| :--- | :--- | :--- |
| [`tests/docs/`](./docs/) | `test_docsgen`, `test_examples`, `test_readme_integrity`, `test_reference_and_llms` | — |

</details>

<details>
<summary><strong><code>tests/compat/</code></strong> — 1 scope · 1 module</summary>

| Scope | Modules | Shared helpers |
| :--- | :--- | :--- |
| [`tests/compat/`](./compat/) | `test_snapshot_replay` | `test_support.dorm` |

</details>

<details>
<summary><strong><code>tests/typing/</code></strong> — 1 scope · 5 modules</summary>

| Scope | Modules | Shared helpers |
| :--- | :--- | :--- |
| [`tests/typing/`](./typing/) | `reveal_model_and_runtime`, `reveal_vocabulary`, `test_pyright_surface`, `test_reveal_matrix`, `typecheck_errors` | `test_support.dorm` |

</details>

<details>
<summary><strong><code>tests/architecture/</code></strong> — 1 scope · 11 modules</summary>

| Scope | Modules | Shared helpers |
| :--- | :--- | :--- |
| [`tests/architecture/`](./architecture/) | `_common`, `test_archmap`, `test_cancellation_safety`, `test_ci_parity`, `test_invariants`, `test_layers`, `test_packaging`, `test_readme`, `test_runtime_parity`, `test_schema_consistency`, `test_typing_invariants` | `test_support`, `test_support.hermetic` |

</details>

<details>
<summary><strong><code>tests/test_support/</code></strong> — 2 scopes · 20 modules</summary>

| Scope | Modules | Shared helpers |
| :--- | :--- | :--- |
| [`tests/` (root)](./) | `conftest` | — |
| [`tests/test_support/`](./test_support/) | `__init__`, `abstract_types`, `codecs_ddl_fixtures`, `dorm`, `ext_fixtures`, `external_fk_fixtures`, `factories`, `fixtures`, `hermetic`, `model_fixtures`, `model_schema_fixtures`, `onboarding`, `pg_catalog`, `plan_builders`, `rbac_fixtures`, `readme`, `sql`, `sql_cov_helpers`, `wire_stubs` | — |

</details>

> Verified automatically by `pytest --check-readmes` (437 test modules across 43 scopes checked; 0 cross-branch edges). Regenerate with `uv run --no-sync pytest --update-readmes`.
