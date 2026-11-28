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

| Tier | Marker | Scope |
| :--- | :--- | :--- |
| `tests/unit/` | `unit` | Fast pure-Python unit tests (0 Docker, 100% pure-layer gate) |
| `tests/integration/` | `integration` | Granular live PostgreSQL 18/19 & PgBouncer suites (shared Dormitory + micro-schemas) |
| `tests/docs/` | `docs` | Executable Elephant Dormitory examples (`# =>` + wire SQL) & `docsgen` checks |
| `tests/typing/` | `typing` | Positive `assert_type` reveals & dual-checker compile-fail tests (`ty` + `mypy`) |
| `tests/architecture/` | `architecture` | AST layering, zero-raw-SQL, zero-mocking, and immutable dataclass invariants |
| `tests/test_support/` | `—` | Shared Elephant Dormitory re-exports, seed factories, markers & 3-tier DB fixtures |

> Verified automatically by `pytest --check-readmes` (98 test modules checked). Regenerate with `uv run --no-sync pytest --update-readmes`.
