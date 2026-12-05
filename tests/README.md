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
| [`tests/unit/`](./unit/) | `unit` | no | Pure logic: SQL compilation, schema rules, migration planning | 45 |
| [`tests/integration/`](./integration/) | `integration` | yes | Every feature against a real PostgreSQL server, directly and behind PgBouncer | 100 |
| [`tests/docs/`](./docs/) | `docs` | yes | Every tutorial runs and prints exactly what the docs claim, SQL included | 3 |
| [`tests/compat/`](./compat/) | `unit` | no | Older release snapshots still load and diff | 1 |
| [`tests/cases/`](./cases/) | `cases` | yes | Real open-source applications adopted step by step, graded by their own SQL | 21 |
| [`tests/typing/`](./typing/) | `typing` | no | Correct code type-checks; wrong code is rejected | 2 |
| [`tests/architecture/`](./architecture/) | `architecture` | no | Layering, size budgets and repository-wide rules hold | 9 |
| [`tests/test_support/`](./test_support/) | `—` | — | Shared fixtures, seed data and database helpers (no tests) | 7 |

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
<summary><strong><code>tests/unit/</code></strong> — 7 scopes · 45 modules</summary>

| Scope | Modules | Shared helpers |
| :--- | :--- | :--- |
| [`tests/unit/`](./unit/) | `test_public_submodules`, `test_py315_features`, `test_testing_helpers` | — |
| [`docs/`](./unit/docs/) | `test_doc_guide_snippets` | `test_support.dorm` |
| [`migrate/`](./unit/migrate/) | `test_adoption_and_external`, `test_audit_pure`, `test_brownfield_bind_and_adoption`, `test_codegen_pure`, `test_ergonomics`, `test_ident_and_type_canonicalization`, `test_migrate_pure`, `test_migrate_surface`, `test_migration_versioning`, `test_onboarding_assimilate_rules`, `test_owned_sequences`, `test_prerequisites`, `test_replay_and_order`, `test_required_extensions` | — |
| [`migrations/`](./unit/migrations/) | `test_adoption_expression_rewrite`, `test_deferrable_fks`, `test_view_dependency_hazards` | — |
| [`model/`](./unit/model/) | `test_column_and_temporal_ergonomics`, `test_ddl_expr`, `test_enums`, `test_fts_json_arith`, `test_index_ordering`, `test_json_targets`, `test_model_sugar`, `test_model_surface`, `test_schema_rules`, `test_secret_and_ergonomics` | `test_support.dorm` |
| [`query/`](./unit/query/) | `test_asof_and_nearest_joins`, `test_casts_extract_and_custom_arrays`, `test_insert_by_name`, `test_insert_select_and_cte`, `test_into_nested`, `test_joined_subtypes`, `test_merge_by_name`, `test_multi_table_dml_and_combinators`, `test_query_compile`, `test_query_surface`, `test_select_clauses_and_correlation`, `test_semi_anti_joins`, `test_typed_exprs` | `test_support.dorm` |
| [`runtime/`](./unit/runtime/) | `test_wire_decode_fastpaths` | — |

</details>

<details>
<summary><strong><code>tests/integration/</code></strong> — 28 scopes · 100 modules</summary>

| Scope | Modules | Shared helpers |
| :--- | :--- | :--- |
| [`analytics/`](./integration/analytics/) | `test_keyset_and_locks`, `test_rollup_and_grouping`, `test_self_join`, `test_windows_and_qualify` | `test_support.dorm`, `test_support.factories` |
| [`arrow/`](./integration/arrow/) | `schema`, `test_arrow`, `typecheck` | — |
| [`codecs/`](./integration/codecs/) | `schema`, `test_codecs` | — |
| [`crud/`](./integration/crud/) | `test_crud_verbs`, `test_into_projections`, `test_quickstart`, `test_readonly` | `test_support.dorm`, `test_support.factories` |
| [`docs/`](./integration/docs/) | `test_doc_quickstart_and_library`, `test_field_notes_assimilation`, `test_field_notes_enums`, `test_field_notes_hydration`, `test_field_notes_uow`, `test_field_notes_wire_json` | — |
| [`features/pg18/`](./integration/features/pg18/) | `schema`, `test_pg18` | `test_support.dorm`, `test_support.factories` |
| [`features/pg19/`](./integration/features/pg19/) | `schema`, `test_pg19` | — |
| [`graph/`](./integration/graph/) | `test_lateral_and_split`, `test_recursive_cte`, `test_set_ops` | `test_support.dorm`, `test_support.factories` |
| [`migrations/`](./integration/migrations/) | `schema`, `test_adoption_atomicity`, `test_adoption_expression_rewrite`, `test_brownfield_bind_roundtrip`, `test_cli`, `test_data_preservation`, `test_deferrable_fks`, `test_ledger_layout`, `test_locks_and_recovery`, `test_online_ddl_and_hazards`, `test_owned_sequences`, `test_pool_mode_roundtrip`, `test_required_extensions`, `test_roundtrip_property`, `test_starter_e2e`, `test_sync_lifecycle`, `test_type_roundtrip`, `test_versioned_and_evolution`, `test_view_dependency_hazards`, `typecheck` | `test_support.ladder`, `test_support.onboarding` |
| [`migrations/onboarding/`](./integration/migrations/onboarding/) | `test_onboarding_cases`, `test_onboarding_cli` | `test_support.onboarding` |
| [`models/`](./integration/models/) | `test_index_names`, `test_timestamp_stamps` | `test_support`, `test_support.dorm`, `test_support.factories` |
| [`models/grid/`](./integration/models/grid/) | `schema`, `test_grid`, `typecheck` | — |
| [`models/inheritance/`](./integration/models/inheritance/) | `test_inheritance`, `typecheck` | `test_support.dorm`, `test_support.factories` |
| [`models/mixins/`](./integration/models/mixins/) | `schema`, `test_mixins`, `typecheck` | — |
| [`models/partitioning/`](./integration/models/partitioning/) | `test_partitioning`, `typecheck` | `test_support.dorm`, `test_support.factories` |
| [`plans/`](./integration/plans/) | `test_plans` | `test_support.dorm`, `test_support.factories` |
| [`query/`](./integration/query/) | `test_asof_and_nearest_joins`, `test_correlated_subqueries_and_distinct`, `test_expr_oracle_property`, `test_expressions_and_json_mode`, `test_expressions_casts_and_enums`, `test_joined_subtypes`, `test_multi_table_dml_and_lateral`, `test_output_equivalence`, `test_relational_oracle`, `test_semi_anti_joins` | `test_support.dorm`, `test_support.factories`, `test_support.onboarding` |
| [`relations/composite/`](./integration/relations/composite/) | `test_composite`, `typecheck` | `test_support.dorm`, `test_support.factories` |
| [`relations/links/`](./integration/relations/links/) | `schema`, `test_links` | `test_support.dorm`, `test_support.factories` |
| [`runtime/`](./integration/runtime/) | `test_concurrency_anomalies`, `test_pool_drop_all` | `test_support.dorm` |
| [`runtime/cloud/`](./integration/runtime/cloud/) | `schema`, `test_cloud`, `test_doctor` | — |
| [`runtime/listen/`](./integration/runtime/listen/) | `schema`, `test_listen` | — |
| [`runtime/pgbouncer/`](./integration/runtime/pgbouncer/) | `schema`, `test_pgbouncer` | — |
| [`runtime/pipelining/`](./integration/runtime/pipelining/) | `schema`, `test_pipelining`, `typecheck` | — |
| [`runtime/telemetry/`](./integration/runtime/telemetry/) | `schema`, `test_telemetry`, `typecheck` | — |
| [`runtime/web/`](./integration/runtime/web/) | `schema`, `test_web`, `typecheck` | — |
| [`runtime/wire/`](./integration/runtime/wire/) | `schema`, `test_resilience_and_ergonomics`, `test_wire`, `typecheck` | — |
| [`staging/`](./integration/staging/) | `schema`, `test_staging`, `typecheck` | `test_support.dorm`, `test_support.factories` |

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
<summary><strong><code>tests/cases/</code></strong> — 6 scopes · 21 modules</summary>

| Scope | Modules | Shared helpers |
| :--- | :--- | :--- |
| [`tests/cases/`](./cases/) | `test_giants_conformance` | — |
| [`apscheduler/`](./cases/apscheduler/) | `datastore`, `test_conformance`, `test_ladder`, `test_their_code` | `test_support.ladder` |
| [`eventsourcing/`](./cases/eventsourcing/) | `recorder`, `test_conformance`, `test_ladder`, `test_their_code` | `test_support.ladder` |
| [`fastapi_users/`](./cases/fastapi_users/) | `db`, `test_conformance`, `test_ladder`, `test_their_code` | `test_support.ladder` |
| [`langgraph/`](./cases/langgraph/) | `saver`, `test_conformance`, `test_ladder`, `test_their_code` | `test_support.ladder` |
| [`langgraph_store/`](./cases/langgraph_store/) | `store`, `test_conformance`, `test_ladder`, `test_their_code` | `test_support.ladder` |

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
<summary><strong><code>tests/test_support/</code></strong> — 2 scopes · 7 modules</summary>

| Scope | Modules | Shared helpers |
| :--- | :--- | :--- |
| [`tests/` (root)](./) | `conftest` | — |
| [`tests/test_support/`](./test_support/) | `__init__`, `dorm`, `factories`, `fixtures`, `ladder`, `onboarding` | — |

</details>

> Verified automatically by `pytest --check-readmes` (188 test modules across 47 scopes checked; 0 cross-branch edges). Regenerate with `uv run --no-sync pytest --update-readmes`.
