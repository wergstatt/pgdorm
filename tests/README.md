# `pgdorm` Test Suite & Import Architecture

User-facing executable tutorials live in [The Elephant Dormitory](../docs/index.md) (`examples/` + `docs/`). `tests/` focuses on a clean **4-tier test pyramid** with zero mocking.

## Import Hierarchy

![Import Architecture](./imports.svg)

### Enforced AST Invariants ([test_layers.py](./architecture/test_layers.py))

1. **Acyclic core (`python/pgdorm/`)**: Zero circular imports and zero `if TYPE_CHECKING:` escape hatches anywhere in `python/pgdorm/`.
2. **Strict layered subpackages (`_pgdorm` ← `model` ← `query` ← `runtime` ← `migrate` ← `typing` ← `pgdorm` ← `testing`)**: Cross-package imports must flow strictly downward through each subpackage's `__init__.py` facade; internal implementation files are `_`-prefixed and private to their own subpackage. Inside `pgdorm.migrate/`, the same facade-only rule applies across five nested sub-layers (`_catalog` ← `_plan` ← `_exec` ← `_assimilate` ← `_cli`).
3. **Public API boundary (`tests/`)**: Tests import only public facades (`pgdorm`, `pgdorm.model`, `pgdorm.query`, `pgdorm.runtime`, `pgdorm.migrate`, `pgdorm.typing`, `pgdorm.testing`) — never private `pgdorm.*._*` internals.
4. **Strict test tree (`tests/`)**: A module under `tests/<branch>/` may only import siblings in its own directory, strict ancestor helpers, or shared `tests.test_support.*` — never sideways across unrelated test branches.
5. **Zero mocking (`tests/`)**: `unittest.mock`, `mock`, and `pytest_mock` are forbidden; pure logic is tested directly in `tests/unit/`, and workflows run against live PG 18/19.
6. **Immutable slotted records**: Every `@dataclass` in `python/pgdorm/` enforces `frozen=True, kw_only=True, slots=True`.

## Test Pyramid

| Tier | Marker | Scopes | Modules | Purpose |
| :--- | :--- | :---: | :---: | :--- |
| [`tests/unit/`](./unit/) | `unit` | 4 | 17 | Fast pure-Python unit tests (0 Docker, 100% pure-layer gate) |
| [`tests/integration/`](./integration/) | `integration` | 25 | 74 | Granular live PostgreSQL 18/19 & PgBouncer suites (shared Dormitory + micro-schemas) |
| [`tests/docs/`](./docs/) | `docs` | 1 | 2 | Executable Elephant Dormitory examples (`# =>` + wire SQL) & `docsgen` checks |
| [`tests/typing/`](./typing/) | `typing` | 1 | 2 | Positive `assert_type` reveals & dual-checker compile-fail tests (`ty` + `mypy`) |
| [`tests/architecture/`](./architecture/) | `architecture` | 1 | 1 | AST layering, zero-raw-SQL, zero-mocking, and immutable dataclass invariants |
| [`tests/test_support/`](./test_support/) | `—` | 2 | 6 | Root `conftest.py`, shared Elephant Dormitory re-exports, seed factories & 3-tier DB fixtures |

## Test Suite Inventory

<details>
<summary><strong><code>tests/unit/</code></strong> — 4 scopes · 17 modules</summary>

| Scope | Modules | Test Helpers Used | Public `pgdorm` Facades |
| :--- | :--- | :--- | :--- |
| [`tests/unit/`](./unit/) | `test_public_submodules`, `test_py315_features`, `test_testing_helpers` | — | `pgdorm`, `pgdorm.migrate`, `pgdorm.model`, `pgdorm.query`, `pgdorm.runtime`, `pgdorm.testing`, `pgdorm.typing` |
| [`migrate/`](./unit/migrate/) | `test_adoption_and_external`, `test_audit_pure`, `test_codegen_pure`, `test_migrate_pure`, `test_migrate_surface`, `test_p0_adoption_and_bind`, `test_prerequisites`, `test_replay_and_order` | — | `pgdorm`, `pgdorm.migrate` |
| [`model/`](./unit/model/) | `test_model_surface`, `test_schema_rules`, `test_secret_and_ergonomics` | — | `pgdorm`, `pgdorm.migrate`, `pgdorm.model`, `pgdorm.runtime` |
| [`query/`](./unit/query/) | `test_query_compile`, `test_query_surface`, `test_typed_exprs` | — | `pgdorm`, `pgdorm.model`, `pgdorm.query`, `pgdorm.testing`, `pgdorm.typing` |

</details>

<details>
<summary><strong><code>tests/integration/</code></strong> — 25 scopes · 74 modules</summary>

| Scope | Modules | Test Helpers Used | Public `pgdorm` Facades |
| :--- | :--- | :--- | :--- |
| [`analytics/`](./integration/analytics/) | `test_keyset_and_locks`, `test_rollup_and_grouping`, `test_self_join`, `test_windows_and_qualify` | `test_support.dorm`, `test_support.factories` | `pgdorm`, `pgdorm.testing` |
| [`arrow/`](./integration/arrow/) | `schema`, `test_arrow`, `typecheck` | `schema` | `pgdorm`, `pgdorm.migrate`, `pgdorm.testing` |
| [`codecs/`](./integration/codecs/) | `schema`, `test_codecs` | `schema` | `pgdorm`, `pgdorm.testing` |
| [`crud/`](./integration/crud/) | `schema`, `test_crud_verbs`, `test_into_projections`, `test_quickstart`, `test_readonly` | `schema`, `test_support.dorm`, `test_support.factories` | `pgdorm`, `pgdorm.migrate`, `pgdorm.model`, `pgdorm.testing` |
| [`features/pg18/`](./integration/features/pg18/) | `schema`, `test_pg18` | `schema` | `pgdorm`, `pgdorm.testing` |
| [`features/pg19/`](./integration/features/pg19/) | `schema`, `test_pg19` | `schema` | `pgdorm`, `pgdorm.testing` |
| [`graph/`](./integration/graph/) | `test_lateral_and_split`, `test_recursive_cte`, `test_set_ops` | `test_support.dorm`, `test_support.factories` | `pgdorm`, `pgdorm.testing` |
| [`migrations/`](./integration/migrations/) | `schema`, `test_adoption_atomicity`, `test_cli`, `test_locks_and_recovery`, `test_online_ddl_and_hazards`, `test_sync_lifecycle`, `test_type_roundtrip`, `test_versioned_and_evolution`, `typecheck` | `schema`, `test_support.onboarding` | `pgdorm`, `pgdorm.migrate`, `pgdorm.testing` |
| [`migrations/corpora/`](./integration/migrations/corpora/) | `test_corpora` | `test_support.onboarding` | `pgdorm`, `pgdorm.migrate`, `pgdorm.testing` |
| [`migrations/onboarding/`](./integration/migrations/onboarding/) | `test_onboarding_cases`, `test_onboarding_cli` | `test_support.onboarding` | `pgdorm`, `pgdorm.migrate`, `pgdorm.testing` |
| [`models/grid/`](./integration/models/grid/) | `schema`, `test_grid`, `typecheck` | `schema` | `pgdorm`, `pgdorm.migrate`, `pgdorm.testing` |
| [`models/inheritance/`](./integration/models/inheritance/) | `schema`, `test_inheritance`, `typecheck` | `schema` | `pgdorm`, `pgdorm.migrate`, `pgdorm.testing` |
| [`models/mixins/`](./integration/models/mixins/) | `schema`, `test_mixins`, `typecheck` | `schema` | `pgdorm`, `pgdorm.testing` |
| [`models/partitioning/`](./integration/models/partitioning/) | `schema`, `test_partitioning`, `typecheck` | `schema` | `pgdorm`, `pgdorm.testing` |
| [`plans/`](./integration/plans/) | `test_plans` | `test_support.dorm`, `test_support.factories` | `pgdorm`, `pgdorm.testing` |
| [`relations/composite/`](./integration/relations/composite/) | `schema`, `test_composite`, `typecheck` | `schema` | `pgdorm`, `pgdorm.testing` |
| [`relations/links/`](./integration/relations/links/) | `schema`, `test_links` | `schema` | `pgdorm`, `pgdorm.migrate`, `pgdorm.testing` |
| [`runtime/cloud/`](./integration/runtime/cloud/) | `schema`, `test_cloud`, `test_doctor` | `schema` | `pgdorm`, `pgdorm.migrate`, `pgdorm.testing` |
| [`runtime/listen/`](./integration/runtime/listen/) | `schema`, `test_listen` | `schema` | `pgdorm`, `pgdorm.testing` |
| [`runtime/pgbouncer/`](./integration/runtime/pgbouncer/) | `schema`, `test_pgbouncer` | `schema` | `pgdorm`, `pgdorm.testing` |
| [`runtime/pipelining/`](./integration/runtime/pipelining/) | `schema`, `test_pipelining`, `typecheck` | `schema` | `pgdorm`, `pgdorm.migrate`, `pgdorm.testing` |
| [`runtime/telemetry/`](./integration/runtime/telemetry/) | `schema`, `test_telemetry`, `typecheck` | `schema` | `pgdorm`, `pgdorm.testing` |
| [`runtime/web/`](./integration/runtime/web/) | `schema`, `test_web`, `typecheck` | `schema` | `pgdorm`, `pgdorm.testing` |
| [`runtime/wire/`](./integration/runtime/wire/) | `schema`, `test_resilience_and_ergonomics`, `test_wire`, `typecheck` | `schema` | `pgdorm`, `pgdorm.migrate`, `pgdorm.testing` |
| [`staging/`](./integration/staging/) | `schema`, `test_staging`, `typecheck` | `schema` | `pgdorm`, `pgdorm.migrate`, `pgdorm.testing` |

</details>

<details>
<summary><strong><code>tests/docs/</code></strong> — 1 scope · 2 modules</summary>

| Scope | Modules | Test Helpers Used | Public `pgdorm` Facades |
| :--- | :--- | :--- | :--- |
| [`tests/docs/`](./docs/) | `test_docsgen`, `test_examples` | — | `pgdorm`, `pgdorm.migrate`, `pgdorm.testing` |

</details>

<details>
<summary><strong><code>tests/typing/</code></strong> — 1 scope · 2 modules</summary>

| Scope | Modules | Test Helpers Used | Public `pgdorm` Facades |
| :--- | :--- | :--- | :--- |
| [`tests/typing/`](./typing/) | `test_reveal_matrix`, `typecheck_errors` | `test_support.dorm` | `pgdorm` |

</details>

<details>
<summary><strong><code>tests/architecture/</code></strong> — 1 scope · 1 module</summary>

| Scope | Modules | Test Helpers Used | Public `pgdorm` Facades |
| :--- | :--- | :--- | :--- |
| [`tests/architecture/`](./architecture/) | `test_layers` | — | `pgdorm`, `pgdorm.testing` |

</details>

<details>
<summary><strong><code>tests/test_support/</code></strong> — 2 scopes · 6 modules</summary>

| Scope | Modules | Test Helpers Used | Public `pgdorm` Facades |
| :--- | :--- | :--- | :--- |
| [`tests/` (root)](./) | `conftest` | — | `pgdorm`, `pgdorm.migrate`, `pgdorm.testing` |
| [`tests/test_support/`](./test_support/) | `__init__`, `dorm`, `factories`, `fixtures`, `onboarding` | `dorm`, `factories` | `pgdorm`, `pgdorm.testing` |

</details>

> Verified automatically by `pytest --check-readmes` (102 test modules across 34 scopes checked; 0 cross-branch edges). Regenerate with `uv run --no-sync pytest --update-readmes`.
