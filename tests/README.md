# `pgdorm` Test Suite

Every claim pgdorm makes is a test: the SQL it emits, the round trips it needs, the migrations it plans and the examples in the docs. Nothing is mocked; anything that talks to a database talks to a real PostgreSQL server.

## Running the tests

| Goal | Command |
| :--- | :--- |
| Quick check, no database | `uv run --no-sync pytest -m "unit or typing or architecture"` |
| Everything except docs and cases | `uv run --no-sync pytest -m "not docs and not cases"` |
| Tutorials and real-app cases | `uv run --no-sync pytest -m "docs or cases"` |
| Refresh this page | `uv run --no-sync pytest --update-readmes` |

Tests that need PostgreSQL start a throwaway container on their own.

## What each kind of test proves

| Folder | Marker | Needs PostgreSQL | Proves that… | Modules |
| :--- | :--- | :---: | :--- | :---: |
| [`tests/unit/`](./unit/) | `unit` | no | Pure logic: SQL compilation, schema rules, migration planning | 67 |
| [`tests/integration/`](./integration/) | `integration` | yes | Every feature against a real PostgreSQL server, directly and behind PgBouncer | 117 |
| [`tests/docs/`](./docs/) | `docs` | yes | Every tutorial runs and prints exactly what the docs claim, SQL included | 3 |
| [`tests/compat/`](./compat/) | `unit` | no | Older release snapshots still load and diff | 1 |
| [`tests/typing/`](./typing/) | `typing` | no | Correct code type-checks; wrong code is rejected | 2 |
| [`tests/architecture/`](./architecture/) | `architecture` | no | Layering, size budgets and repository-wide rules hold | 9 |
| [`tests/test_support/`](./test_support/) | `—` | — | Shared fixtures, seed data and database helpers (no tests) | 9 |

## Where the code lives

![Codebase SLOC breakdown](../docs/assets/art/diagrams/codebase_loc.svg)

*Non-blank, non-comment lines. The inner ring groups the repository; the outer ring splits it further. Both the library and its tests are split into the ORM (model, query, runtime) and the migration engine (`migrate`). Rust test code includes inline `#[cfg(test)]` blocks. Refresh with `uv run --no-sync python tools/archmap loc-chart`.*

## Rules the repository enforces

These hold for every commit; the architecture tests fail otherwise.

| Rule | Checked in |
| :--- | :--- |
| Import layering, facade-only cross-package imports, no sibling cycles (6 contracts in `pyproject.toml`) | `lint-imports` via [`test_archmap.py`](./architecture/test_archmap.py) |
| File-size and cognitive-complexity ratchet (`tools/archmap/budget.toml`) | [`test_archmap.py`](./architecture/test_archmap.py) |
| Architecture diagrams and `tools/archmap/snapshot.json` match the live code | [`test_archmap.py`](./architecture/test_archmap.py) |
| `_`-prefixed private modules, no import of an enclosing package facade, no `if TYPE_CHECKING:` | [`test_layers.py`](./architecture/test_layers.py) |
| Tests import only public facades and form a strict tree (siblings, ancestors, or `tests.test_support`) | [`test_layers.py`](./architecture/test_layers.py) |
| Zero mocking, zero raw SQL, frozen/kw-only/slotted dataclasses, FFI arity & executor/CLI boundaries | [`test_invariants.py`](./architecture/test_invariants.py) |
| Zero-`Any`/dead-stub `.pyi`, typing-boundary comments & facade `__all__` hygiene | [`test_typing_invariants.py`](./architecture/test_typing_invariants.py) |
| Native PEP 649 annotations (no `from __future__ import annotations`) & CI/hook parity | [`test_ci_parity.py`](./architecture/test_ci_parity.py) |

## Inventory

Every test module, grouped by folder. *Shared helpers* lists what a folder borrows from elsewhere in `tests/`.

<details>
<summary><strong><code>tests/unit/</code></strong> — 10 scopes · 67 modules</summary>

| Scope | Modules | Shared helpers |
| :--- | :--- | :--- |
| [`tests/unit/`](./unit/) | `test_cte_hoist_unnest_ergonomics`, `test_public_submodules`, `test_py315_features`, `test_sql_coverage_plugin`, `test_sql_coverage_reporting_and_attribution`, `test_testing_helpers` | `test_support.dorm` |
| [`docs/`](./unit/docs/) | `test_doc_guide_snippets` | `test_support.dorm` |
| [`migrate/`](./unit/migrate/) | `test_adoption_and_external`, `test_audit_pure`, `test_brownfield_bind_and_adoption`, `test_closed_world_and_objects`, `test_codegen_pure`, `test_ddl_wire_features`, `test_defaults_and_serial_conversion`, `test_ergonomics`, `test_ident_and_type_canonicalization`, `test_index_canon_enum_backfill_and_composite_fk`, `test_migrate_pure`, `test_migrate_surface`, `test_migration_versioning`, `test_multischema_and_enums`, `test_multischema_cli`, `test_not_enforced_constraints`, `test_onboarding_assimilate_rules`, `test_owned_sequences`, `test_prerequisites`, `test_programmable_objects_plan`, `test_replay_and_order`, `test_required_extensions`, `test_scaffold_and_constraints`, `test_scaffold_hardening`, `test_scaffold_predicate_precedence` | `test_support.dorm` |
| [`migrations/`](./unit/migrations/) | `test_adoption_expression_rewrite`, `test_deferrable_fks`, `test_view_dependency_hazards` | `test_support.dorm` |
| [`model/`](./unit/model/) | `test_column_and_temporal_ergonomics`, `test_ddl_expr`, `test_enums`, `test_fts_json_arith`, `test_index_ordering`, `test_json_targets`, `test_model_sugar`, `test_model_surface`, `test_schema_rules`, `test_secret_and_ergonomics` | `test_support.dorm` |
| [`query/`](./unit/query/) | `test_asof_and_nearest_joins`, `test_casts_extract_and_custom_arrays`, `test_insert_by_name`, `test_insert_select_and_cte`, `test_into_nested`, `test_into_pydantic_tuple`, `test_joined_subtypes`, `test_merge_by_name`, `test_multi_table_dml_and_combinators`, `test_query_compile`, `test_query_surface`, `test_range_contains_and_bind_errors`, `test_select_clauses_and_correlation`, `test_semi_anti_joins`, `test_shape_hash_custom_types`, `test_typed_exprs` | `test_support.dorm` |
| [`routine/`](./unit/routine/) | `test_routine` | `test_support.dorm` |
| [`runtime/`](./unit/runtime/) | `test_database_ddl`, `test_sql_coverage_unit`, `test_wire_decode_fastpaths` | `test_support.dorm` |
| [`trigger/`](./unit/trigger/) | `test_trigger_unit` | `test_support.dorm` |
| [`view/`](./unit/view/) | `test_view` | `test_support.dorm` |

</details>

<details>
<summary><strong><code>tests/integration/</code></strong> — 34 scopes · 117 modules</summary>

| Scope | Modules | Shared helpers |
| :--- | :--- | :--- |
| [`analytics/`](./integration/analytics/) | `test_keyset_and_locks`, `test_rollup_and_grouping`, `test_self_join`, `test_windows_and_qualify` | `test_support.dorm`, `test_support.factories` |
| [`arrow/`](./integration/arrow/) | `test_arrow`, `test_arrow_codec_roundtrip_invariants`, `typecheck` | `test_support.dorm`, `test_support.factories` |
| [`codecs/`](./integration/codecs/) | `test_codec_boundary_invariants`, `test_codecs`, `test_pg18_capability_gating` | `test_support.dorm`, `test_support.factories` |
| [`crud/`](./integration/crud/) | `test_crud_verbs`, `test_into_projections`, `test_quickstart`, `test_readonly` | `test_support.dorm`, `test_support.factories` |
| [`ddl/`](./integration/ddl/) | `test_ddl_wire_pg18` | `test_support.dorm` |
| [`docs/`](./integration/docs/) | `test_doc_quickstart_and_library`, `test_field_notes_assimilation`, `test_field_notes_enums`, `test_field_notes_hydration`, `test_field_notes_uow`, `test_field_notes_wire_json` | `test_support.dorm` |
| [`features/pg18/`](./integration/features/pg18/) | `test_pg18` | `test_support.dorm`, `test_support.factories` |
| [`features/pg19/`](./integration/features/pg19/) | `test_pg19` | `test_support.dorm` |
| [`graph/`](./integration/graph/) | `test_lateral_and_split`, `test_recursive_cte`, `test_set_ops` | `test_support.dorm`, `test_support.factories` |
| [`migrate/`](./integration/migrate/) | `test_constraint_convergence`, `test_multischema_and_extensions` | `test_support.dorm`, `test_support.onboarding` |
| [`migrations/`](./integration/migrations/) | `schema`, `test_adoption_atomicity`, `test_adoption_expression_rewrite`, `test_brownfield_bind_roundtrip`, `test_cli`, `test_data_preservation`, `test_defaults_and_serial_conversion`, `test_deferrable_fks`, `test_ledger_layout`, `test_locks_and_recovery`, `test_migration_concurrency_and_assimilation`, `test_migration_drift_and_history_integrity`, `test_migration_safety_and_isolation`, `test_online_ddl_and_hazards`, `test_owned_sequences`, `test_pool_mode_roundtrip`, `test_required_extensions`, `test_roundtrip_property`, `test_starter_e2e`, `test_sync_lifecycle`, `test_type_roundtrip`, `test_versioned_and_evolution`, `test_view_dependency_hazards`, `typecheck` | `test_support.dorm`, `test_support.fixtures`, `test_support.ladder`, `test_support.onboarding`, `test_support.sql` |
| [`migrations/onboarding/`](./integration/migrations/onboarding/) | `test_onboarding_cases`, `test_onboarding_cli`, `test_plan_canon_backfill_and_composite_fk` | `test_support.dorm`, `test_support.onboarding`, `test_support.sql` |
| [`models/`](./integration/models/) | `test_index_names`, `test_inheritance_and_hydration_guardrails`, `test_schema_ddl_guardrails`, `test_timestamp_stamps` | `test_support`, `test_support.dorm`, `test_support.factories` |
| [`models/grid/`](./integration/models/grid/) | `test_grid`, `typecheck` | `test_support.dorm`, `test_support.factories` |
| [`models/inheritance/`](./integration/models/inheritance/) | `test_inheritance`, `typecheck` | `test_support.dorm`, `test_support.factories` |
| [`models/mixins/`](./integration/models/mixins/) | `test_mixins`, `typecheck` | `test_support.dorm`, `test_support.factories` |
| [`models/partitioning/`](./integration/models/partitioning/) | `test_partitioning`, `typecheck` | `test_support.dorm`, `test_support.factories` |
| [`plans/`](./integration/plans/) | `test_plans` | `test_support.dorm`, `test_support.factories` |
| [`query/`](./integration/query/) | `test_asof_and_nearest_joins`, `test_correlated_subqueries_and_distinct`, `test_expr_oracle_property`, `test_expressions_and_json_mode`, `test_expressions_casts_and_enums`, `test_joined_subtypes`, `test_multi_table_dml_and_lateral`, `test_output_equivalence`, `test_query_joins_ctes_and_hydration_invariants`, `test_query_sql_boundaries_and_dml_safety`, `test_relational_oracle`, `test_semi_anti_joins` | `test_support.dorm`, `test_support.factories`, `test_support.onboarding` |
| [`relations/composite/`](./integration/relations/composite/) | `test_composite`, `typecheck` | `test_support.dorm`, `test_support.factories` |
| [`relations/links/`](./integration/relations/links/) | `test_links` | `test_support.dorm`, `test_support.factories` |
| [`routine/`](./integration/routine/) | `test_routine_guardrails_live`, `test_routine_pg` | `test_support.dorm` |
| [`runtime/`](./integration/runtime/) | `test_concurrency_anomalies`, `test_pool_drop_all`, `test_pool_isolation_and_cancellation`, `test_pooler_isolation_and_recovery`, `test_read_pool_guardrails`, `test_wire_pipeline_and_codec_framing` | `test_support.dorm`, `test_support.factories` |
| [`runtime/cloud/`](./integration/runtime/cloud/) | `test_cloud`, `test_doctor` | `test_support.dorm`, `test_support.factories` |
| [`runtime/listen/`](./integration/runtime/listen/) | `test_listen` | `test_support.dorm` |
| [`runtime/pgbouncer/`](./integration/runtime/pgbouncer/) | `schema`, `test_pgbouncer`, `test_pool_temp_stage_hygiene` | `test_support.dorm`, `test_support.onboarding` |
| [`runtime/pipelining/`](./integration/runtime/pipelining/) | `test_pipelining`, `typecheck` | `test_support.dorm`, `test_support.factories`, `test_support.pg_catalog` |
| [`runtime/telemetry/`](./integration/runtime/telemetry/) | `test_telemetry`, `typecheck` | `test_support.dorm` |
| [`runtime/web/`](./integration/runtime/web/) | `test_web`, `typecheck` | `test_support.dorm` |
| [`runtime/wire/`](./integration/runtime/wire/) | `test_resilience_and_ergonomics`, `test_wire`, `typecheck` | `test_support.dorm` |
| [`staging/`](./integration/staging/) | `schema`, `test_staging`, `typecheck` | `test_support.dorm`, `test_support.factories` |
| [`testing/`](./integration/testing/) | `test_sql_branch_coverage_live`, `test_sql_coverage_branch_semantics`, `test_sql_coverage_isolation_and_observability`, `test_sql_coverage_xdist_and_concurrency` | `test_support.dorm`, `test_support.factories`, `test_support.fixtures`, `test_support.pg_catalog` |
| [`trigger/`](./integration/trigger/) | `test_trigger_and_plpgsql_invariants`, `test_trigger_pg` | `test_support.dorm`, `test_support.factories` |
| [`view/`](./integration/view/) | `test_view_invariants_live`, `test_view_live` | `test_support.dorm`, `test_support.factories` |

</details>

<details>
<summary><strong><code>tests/docs/</code></strong> — 1 scope · 3 modules</summary>

| Scope | Modules | Shared helpers |
| :--- | :--- | :--- |
| [`tests/docs/`](./docs/) | `test_docsgen`, `test_examples`, `test_reference_and_llms` | — |

</details>

<details>
<summary><strong><code>tests/compat/</code></strong> — 1 scope · 1 module</summary>

| Scope | Modules | Shared helpers |
| :--- | :--- | :--- |
| [`tests/compat/`](./compat/) | `test_snapshot_replay` | `test_support.dorm` |

</details>

<details>
<summary><strong><code>tests/typing/</code></strong> — 1 scope · 2 modules</summary>

| Scope | Modules | Shared helpers |
| :--- | :--- | :--- |
| [`tests/typing/`](./typing/) | `test_reveal_matrix`, `typecheck_errors` | `test_support.dorm` |

</details>

<details>
<summary><strong><code>tests/architecture/</code></strong> — 1 scope · 9 modules</summary>

| Scope | Modules | Shared helpers |
| :--- | :--- | :--- |
| [`tests/architecture/`](./architecture/) | `_common`, `test_archmap`, `test_ci_parity`, `test_invariants`, `test_layers`, `test_packaging`, `test_readme`, `test_schema_consistency`, `test_typing_invariants` | — |

</details>

<details>
<summary><strong><code>tests/test_support/</code></strong> — 2 scopes · 9 modules</summary>

| Scope | Modules | Shared helpers |
| :--- | :--- | :--- |
| [`tests/` (root)](./) | `conftest` | — |
| [`tests/test_support/`](./test_support/) | `__init__`, `dorm`, `factories`, `fixtures`, `ladder`, `onboarding`, `pg_catalog`, `sql` | — |

</details>

> Verified automatically by `pytest --check-readmes` (208 test modules across 50 scopes checked; 0 cross-branch edges). Regenerate with `uv run --no-sync pytest --update-readmes`.
