# `pgdorm` Test Suite & Import Architecture

Every test folder under `tests/` is a self-contained **executable specification** (schema + live PostgreSQL 18 integration tests + `syrupy` snapshots + auto-generated `README.md` & pure-Rust `schema.svg`).

## Import Hierarchy

![Import Architecture](./imports.svg)

### Enforced AST Invariants ([test_architecture.py](./test_architecture.py))

1. **Acyclic core (`python/pgdorm/`)**: Zero circular imports and zero `if TYPE_CHECKING:` escape hatches anywhere in `python/pgdorm/`.
2. **Strict layered subpackages (`_pgdorm` ← `model` ← `query` ← `runtime` ← `migrate` ← `typing` ← `pgdorm` ← `testing`)**: Cross-package imports must flow strictly downward through each subpackage's `__init__.py` facade; internal implementation files are `_`-prefixed and private to their own subpackage.
3. **Public API boundary (`tests/`)**: Tests import only public facades (`pgdorm`, `pgdorm.model`, `pgdorm.query`, `pgdorm.runtime`, `pgdorm.migrate`, `pgdorm.typing`, `pgdorm.testing`) — never private `pgdorm.*._*` internals.
4. **Strict test tree (`tests/`)**: A module under `tests/<branch>/` may only import siblings in its own directory or strict ancestor helpers (e.g. `tests/conftest.py`) — never sideways across unrelated test branches.
5. **Immutable slotted records**: Every `@dataclass` in `python/pgdorm/` enforces `frozen=True, kw_only=True, slots=True`.

## Executable Scenarios

| Scenario | Schema | Spec | Typing | Docs |
| :--- | :--- | :--- | :--- | :--- |
| `arrow` | [schema.py](./arrow/schema.py) | [test_arrow.py](./arrow/test_arrow.py) | [typecheck.py](./arrow/typecheck.py) | [README.md](./arrow/README.md) |
| `codecs` | [schema.py](./codecs/schema.py) | [test_codecs.py](./codecs/test_codecs.py) | — | [README.md](./codecs/README.md) |
| `features/pg18` | [schema.py](./features/pg18/schema.py) | [test_pg18.py](./features/pg18/test_pg18.py) | — | [README.md](./features/pg18/README.md) |
| `features/pg19` | [schema.py](./features/pg19/schema.py) | [test_pg19.py](./features/pg19/test_pg19.py) | — | — |
| `migrations` | [schema.py](./migrations/schema.py) | [test_cli.py](./migrations/test_cli.py) | [typecheck.py](./migrations/typecheck.py) | [README.md](./migrations/README.md) |
| `models/grid` | [schema.py](./models/grid/schema.py) | [test_grid.py](./models/grid/test_grid.py) | [typecheck.py](./models/grid/typecheck.py) | [README.md](./models/grid/README.md) |
| `models/inheritance` | [schema.py](./models/inheritance/schema.py) | [test_inheritance.py](./models/inheritance/test_inheritance.py) | [typecheck.py](./models/inheritance/typecheck.py) | [README.md](./models/inheritance/README.md) |
| `models/mixins` | [schema.py](./models/mixins/schema.py) | [test_mixins.py](./models/mixins/test_mixins.py) | [typecheck.py](./models/mixins/typecheck.py) | [README.md](./models/mixins/README.md) |
| `models/partitioning` | [schema.py](./models/partitioning/schema.py) | [test_partitioning.py](./models/partitioning/test_partitioning.py) | [typecheck.py](./models/partitioning/typecheck.py) | [README.md](./models/partitioning/README.md) |
| `pgbouncer` | [schema.py](./pgbouncer/schema.py) | [test_pgbouncer.py](./pgbouncer/test_pgbouncer.py) | — | [README.md](./pgbouncer/README.md) |
| `pipelining` | [schema.py](./pipelining/schema.py) | [test_pipelining.py](./pipelining/test_pipelining.py) | [typecheck.py](./pipelining/typecheck.py) | [README.md](./pipelining/README.md) |
| `quickstart` | [schema.py](./quickstart/schema.py) | [test_quickstart.py](./quickstart/test_quickstart.py) | [typecheck.py](./quickstart/typecheck.py) | [README.md](./quickstart/README.md) |
| `readonly` | [schema.py](./readonly/schema.py) | [test_readonly.py](./readonly/test_readonly.py) | [typecheck.py](./readonly/typecheck.py) | [README.md](./readonly/README.md) |
| `relations/composite` | [schema.py](./relations/composite/schema.py) | [test_composite.py](./relations/composite/test_composite.py) | [typecheck.py](./relations/composite/typecheck.py) | [README.md](./relations/composite/README.md) |
| `relations/links` | [schema.py](./relations/links/schema.py) | [test_links.py](./relations/links/test_links.py) | — | [README.md](./relations/links/README.md) |
| `sql/analytics` | [schema.py](./sql/analytics/schema.py) | [test_analytics.py](./sql/analytics/test_analytics.py) | [typecheck.py](./sql/analytics/typecheck.py) | [README.md](./sql/analytics/README.md) |
| `sql/graph` | [schema.py](./sql/graph/schema.py) | [test_graph.py](./sql/graph/test_graph.py) | [typecheck.py](./sql/graph/typecheck.py) | [README.md](./sql/graph/README.md) |
| `sql/listen` | [schema.py](./sql/listen/schema.py) | [test_listen.py](./sql/listen/test_listen.py) | — | [README.md](./sql/listen/README.md) |
| `staging` | [schema.py](./staging/schema.py) | [test_staging.py](./staging/test_staging.py) | [typecheck.py](./staging/typecheck.py) | [README.md](./staging/README.md) |
| `telemetry` | [schema.py](./telemetry/schema.py) | [test_telemetry.py](./telemetry/test_telemetry.py) | [typecheck.py](./telemetry/typecheck.py) | [README.md](./telemetry/README.md) |
| `web` | [schema.py](./web/schema.py) | [test_web.py](./web/test_web.py) | [typecheck.py](./web/typecheck.py) | [README.md](./web/README.md) |
| `wire` | [schema.py](./wire/schema.py) | [test_wire.py](./wire/test_wire.py) | [typecheck.py](./wire/typecheck.py) | [README.md](./wire/README.md) |

> Verified automatically by `pytest --check-readmes` (70 test modules checked). Regenerate with `uv run --no-sync pytest --update-readmes`.
