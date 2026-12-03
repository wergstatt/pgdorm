# `pgdorm` Test Suite

A 4-tier test pyramid with zero mocking. User-facing executable tutorials live in [The Elephant Dormitory](../docs/index.md) (`examples/` + `docs/`); the package architecture (import layers, coupling, size & complexity budget, hotspots) is mapped on [Architecture Map & Code Health](../docs/backstage/architecture.md).

## Codebase Footprint

![Codebase SLOC breakdown](../docs/assets/art/diagrams/codebase_loc.svg)

*Non-blank, non-comment SLOC across the repository. Rust crates are split into production code (`crates/*/src/`) vs. tests (`crates/*/tests/` and inline `#[cfg(test)]` blocks). Refresh with `uv run --no-sync python tools/archmap loc-chart`.*

## Test Pyramid

| Tier | Marker | Scopes | Modules | Purpose |
| :--- | :--- | :---: | :---: | :--- |
| [`tests/unit/`](./unit/) | `unit` | 7 | 36 | Fast pure-Python unit tests (0 Docker, 100% pure-layer gate) |
| [`tests/integration/`](./integration/) | `integration` | 28 | 96 | Granular live PostgreSQL 18/19 & PgBouncer suites (shared Dormitory + micro-schemas) |
| [`tests/docs/`](./docs/) | `docs` | 1 | 3 | Executable Elephant Dormitory examples (`# =>` + wire SQL) & `docsgen` checks |
| [`tests/compat/`](./compat/) | `unit` | 1 | 1 | Release snapshots stay loadable & diffable; `tools/compat.py` reuses `tests/docs/` |
| [`tests/cases/`](./cases/) | `cases` | 6 | 21 | Real upstream applications: adoption ladders, migration replays and ported data paths graded by upstream SQL |
| [`tests/typing/`](./typing/) | `typing` | 1 | 2 | Positive `assert_type` reveals & dual-checker compile-fail tests (`ty` + `mypy`) |
| [`tests/architecture/`](./architecture/) | `architecture` | 1 | 7 | import-linter contracts, size & complexity ratchet, fresh architecture maps, and AST invariants |
| [`tests/test_support/`](./test_support/) | `—` | 2 | 7 | Root `conftest.py`, shared Elephant Dormitory re-exports, seed factories & 3-tier DB fixtures |

## Enforced Invariants

| Invariant | Enforced by |
| :--- | :--- |
| Import layering, facade-only cross-package imports, no sibling cycles (6 contracts in `pyproject.toml`) | `lint-imports` via [`test_archmap.py`](./architecture/test_archmap.py) |
| File-size and cognitive-complexity ratchet (`tools/archmap/budget.toml`) | [`test_archmap.py`](./architecture/test_archmap.py) |
| Architecture diagrams and `tools/archmap/snapshot.json` match the live code | [`test_archmap.py`](./architecture/test_archmap.py) |
| `_`-prefixed private modules, no import of an enclosing package facade, no `if TYPE_CHECKING:` | [`test_layers.py`](./architecture/test_layers.py) |
| Tests import only public facades and form a strict tree (siblings, ancestors, or `tests.test_support`) | [`test_layers.py`](./architecture/test_layers.py) |
| Zero mocking, zero raw SQL, frozen/kw-only/slotted dataclasses, FFI arity & executor/CLI boundaries | [`test_invariants.py`](./architecture/test_invariants.py) |
| Zero-`Any`/dead-stub `.pyi`, typing-boundary comments & facade `__all__` hygiene | [`test_typing_invariants.py`](./architecture/test_typing_invariants.py) |
| Native PEP 649 (no `from __future__ import annotations`) & CI/hook typecheck parity | [`test_ci_parity.py`](./architecture/test_ci_parity.py) |

## Test Suite Inventory

<details>
<summary><strong><code>tests/unit/</code></strong> — 7 scopes · 36 modules</summary>

| Scope | Modules | Shared helpers |
| :--- | :--- | :--- |
| [`tests/unit/`](./unit/) | `test_public_submodules`, `test_py315_features`, `test_testing_helpers` | — |
| [`docs/`](./unit/docs/) | `test_doc_guide_snippets` | — |
| [`migrate/`](./unit/migrate/) | `test_adoption_and_external`, `test_audit_pure`, `test_brownfield_bind_and_adoption`, `test_codegen_pure`, `test_ident_and_type_canonicalization`, `test_migrate_pure`, `test_migrate_surface`, `test_onboarding_assimilate_rules`, `test_owned_sequences`, `test_prerequisites`, `test_replay_and_order` | — |
| [`migrations/`](./unit/migrations/) | `test_adoption_expression_rewrite`, `test_deferrable_fks`, `test_view_dependency_hazards` | — |
| [`model/`](./unit/model/) | `test_column_and_temporal_ergonomics`, `test_fts_json_arith`, `test_index_ordering`, `test_model_sugar`, `test_model_surface`, `test_schema_rules`, `test_secret_and_ergonomics` | — |
| [`query/`](./unit/query/) | `test_casts_extract_and_custom_arrays`, `test_insert_by_name`, `test_insert_select_and_cte`, `test_into_nested`, `test_merge_by_name`, `test_multi_table_dml_and_combinators`, `test_query_compile`, `test_query_surface`, `test_select_clauses_and_correlation`, `test_typed_exprs` | — |
| [`runtime/`](./unit/runtime/) | `test_wire_decode_fastpaths` | — |

</details>

<details>
<summary><strong><code>tests/integration/</code></strong> — 28 scopes · 96 modules</summary>

| Scope | Modules | Shared helpers |
| :--- | :--- | :--- |
| [`analytics/`](./integration/analytics/) | `test_keyset_and_locks`, `test_rollup_and_grouping`, `test_self_join`, `test_windows_and_qualify` | `test_support.dorm`, `test_support.factories` |
| [`arrow/`](./integration/arrow/) | `schema`, `test_arrow`, `typecheck` | — |
| [`codecs/`](./integration/codecs/) | `schema`, `test_codecs` | — |
| [`crud/`](./integration/crud/) | `schema`, `test_crud_verbs`, `test_into_projections`, `test_quickstart`, `test_readonly` | `test_support.dorm`, `test_support.factories` |
| [`docs/`](./integration/docs/) | `test_doc_quickstart_and_library`, `test_field_notes_assimilation`, `test_field_notes_enums`, `test_field_notes_hydration`, `test_field_notes_uow`, `test_field_notes_wire_json` | — |
| [`features/pg18/`](./integration/features/pg18/) | `schema`, `test_pg18` | — |
| [`features/pg19/`](./integration/features/pg19/) | `schema`, `test_pg19` | — |
| [`graph/`](./integration/graph/) | `test_lateral_and_split`, `test_recursive_cte`, `test_set_ops` | `test_support.dorm`, `test_support.factories` |
| [`migrations/`](./integration/migrations/) | `schema`, `test_adoption_atomicity`, `test_adoption_expression_rewrite`, `test_brownfield_bind_roundtrip`, `test_cli`, `test_data_preservation`, `test_deferrable_fks`, `test_locks_and_recovery`, `test_online_ddl_and_hazards`, `test_owned_sequences`, `test_pool_mode_roundtrip`, `test_roundtrip_property`, `test_sync_lifecycle`, `test_type_roundtrip`, `test_versioned_and_evolution`, `test_view_dependency_hazards`, `typecheck` | `test_support.ladder`, `test_support.onboarding` |
| [`migrations/corpora/`](./integration/migrations/corpora/) | `test_corpora` | `test_support.onboarding` |
| [`migrations/onboarding/`](./integration/migrations/onboarding/) | `test_onboarding_cases`, `test_onboarding_cli` | `test_support.onboarding` |
| [`models/grid/`](./integration/models/grid/) | `schema`, `test_grid`, `typecheck` | — |
| [`models/inheritance/`](./integration/models/inheritance/) | `schema`, `test_inheritance`, `typecheck` | — |
| [`models/mixins/`](./integration/models/mixins/) | `schema`, `test_mixins`, `typecheck` | — |
| [`models/partitioning/`](./integration/models/partitioning/) | `schema`, `test_partitioning`, `typecheck` | — |
| [`plans/`](./integration/plans/) | `test_plans` | `test_support.dorm`, `test_support.factories` |
| [`query/`](./integration/query/) | `test_correlated_subqueries_and_distinct`, `test_expr_oracle_property`, `test_expressions_and_json_mode`, `test_expressions_casts_and_enums`, `test_multi_table_dml_and_lateral`, `test_output_equivalence`, `test_relational_oracle` | `test_support.onboarding` |
| [`relations/composite/`](./integration/relations/composite/) | `schema`, `test_composite`, `typecheck` | — |
| [`relations/links/`](./integration/relations/links/) | `schema`, `test_links` | — |
| [`runtime/`](./integration/runtime/) | `test_concurrency_anomalies` | — |
| [`runtime/cloud/`](./integration/runtime/cloud/) | `schema`, `test_cloud`, `test_doctor` | — |
| [`runtime/listen/`](./integration/runtime/listen/) | `schema`, `test_listen` | — |
| [`runtime/pgbouncer/`](./integration/runtime/pgbouncer/) | `schema`, `test_pgbouncer` | — |
| [`runtime/pipelining/`](./integration/runtime/pipelining/) | `schema`, `test_pipelining`, `typecheck` | — |
| [`runtime/telemetry/`](./integration/runtime/telemetry/) | `schema`, `test_telemetry`, `typecheck` | — |
| [`runtime/web/`](./integration/runtime/web/) | `schema`, `test_web`, `typecheck` | — |
| [`runtime/wire/`](./integration/runtime/wire/) | `schema`, `test_resilience_and_ergonomics`, `test_wire`, `typecheck` | — |
| [`staging/`](./integration/staging/) | `schema`, `test_staging`, `typecheck` | — |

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
<summary><strong><code>tests/architecture/</code></strong> — 1 scope · 7 modules</summary>

| Scope | Modules | Shared helpers |
| :--- | :--- | :--- |
| [`tests/architecture/`](./architecture/) | `_common`, `test_archmap`, `test_ci_parity`, `test_invariants`, `test_layers`, `test_readme`, `test_typing_invariants` | — |

</details>

<details>
<summary><strong><code>tests/test_support/</code></strong> — 2 scopes · 7 modules</summary>

| Scope | Modules | Shared helpers |
| :--- | :--- | :--- |
| [`tests/` (root)](./) | `conftest` | — |
| [`tests/test_support/`](./test_support/) | `__init__`, `dorm`, `factories`, `fixtures`, `ladder`, `onboarding` | — |

</details>

> Verified automatically by `pytest --check-readmes` (173 test modules across 47 scopes checked; 0 cross-branch edges). Regenerate with `uv run --no-sync pytest --update-readmes`.
