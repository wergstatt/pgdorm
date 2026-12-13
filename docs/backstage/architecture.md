# Backstage — Architecture Map & Code Health

`pgdorm` is a Rust core with a thin Python surface. This page maps how the pieces depend on each other and where the code carries debt. Every diagram and table is generated from the live code by `tools/archmap`, which is assembled from standard tools rather than custom graph code:

- **[grimp](https://github.com/python-grimp/grimp)** builds the Python import graph. It is the engine behind import-linter, and it also knows which imports are `lazy` ([PEP 810](https://peps.python.org/pep-0810/)).
- **[import-linter](https://import-linter.readthedocs.io/)** enforces the layering contracts in `pyproject.toml`.
- **[cargo-modules](https://github.com/regexident/cargo-modules)** resolves Rust `use` items with rust-analyzer.
- **[Graphviz](https://graphviz.org/)** lays the graphs out: `tred` removes implied edges and `dot` draws the layers.
- **[complexipy](https://github.com/rohaquinlop/complexipy)** scores the cognitive complexity of Python functions with SonarSource's rules.

## Codebase footprint

![pgdorm codebase SLOC breakdown](../assets/art/diagrams/codebase_loc.svg)

Non-blank, non-comment SLOC across the repository (excluding vendored `upstream/` fixtures). Production code is split cleanly into **Rust** (`crates/*/src/`, separating inline `#[cfg(test)]` blocks into tests) and **Python** (`python/pgdorm/` plus `python/_pgdorm_pytest/`), with **SQL branch coverage** surfaced as a first-class slice across Rust, Python, and the test suite.

## How to read the maps

- An arrow **A → B** means *A imports B*. Imports only ever point down, toward the Rust core.
- Each map is drawn as a **transitive reduction**: an import that a longer chain of arrows already implies is left out. The full import counts are in the [coupling table](#coupling).
- **Bold blue boxes** are package facades (`__init__.py` or `lib.rs`). **Dashed arrows** are `lazy` imports. **Dashed grey boxes** are other packages that the modules import.

## Python package layers

![pgdorm Python package layers, from pgdorm.testing down to the Rust extension](../assets/art/diagrams/arch-packages.svg)

`lint-imports` and `tests/architecture/` enforce these contracts on every commit:

<!-- dorm:arch contracts -->
| Contract | import-linter type |
| :--- | :--- |
| Subpackages flow strictly downward (testing > typing > migrate > runtime > view | trigger > plpgsql | routine > query > model > enums) | `layers` |
| pgdorm.migrate sub-layers flow strictly downward (_cli > _assimilate > _exec > _plan > _catalog > enums) | `layers` |
| Private `_modules` are imported only inside their own package (cross-package imports use facades) | `private modules` |
| No import cycles between sibling modules at any depth | `acyclic siblings` |
| pgdorm.testing builds only on the root `pgdorm` and `pgdorm.typing` facades | `forbidden` |
| Only pgdorm.testing imports the root `pgdorm` facade (no internal module reaches back up) | `protected` |
<!-- /dorm:arch -->

A few rules have no import-linter contract type and stay as AST checks in `tests/architecture/test_layers.py`:

- an internal module never imports its own package facade;
- every `@dataclass` is `frozen=True, kw_only=True, slots=True`;
- the code has zero raw-SQL entry points, zero `if TYPE_CHECKING:` blocks and zero mocking;
- every `typing.cast` carries a `# typing-boundary:` comment.

## Inside each package

<details markdown="1">
<summary><code>pgdorm.model</code>: tables, columns, types and expressions</summary>

![Module dependencies inside pgdorm.model](../assets/art/diagrams/arch-model.svg)

</details>

<details markdown="1">
<summary><code>pgdorm.query</code>: the typed query builder and compiler bridge</summary>

![Module dependencies inside pgdorm.query](../assets/art/diagrams/arch-query.svg)

</details>

<details markdown="1">
<summary><code>pgdorm.view</code>: typed SQL views and materialized views</summary>

![Module dependencies inside pgdorm.view](../assets/art/diagrams/arch-view.svg)

</details>

<details markdown="1">
<summary><code>pgdorm.routine</code>: SQL-standard functions and stored procedures</summary>

![Module dependencies inside pgdorm.routine](../assets/art/diagrams/arch-routine.svg)

</details>

<details markdown="1">
<summary><code>pgdorm.plpgsql</code>: typed PL/pgSQL AST and trigger function compiler</summary>

![Module dependencies inside pgdorm.plpgsql](../assets/art/diagrams/arch-plpgsql.svg)

</details>

<details markdown="1">
<summary><code>pgdorm.trigger</code>: table triggers, presets, and mixin hooks</summary>

![Module dependencies inside pgdorm.trigger](../assets/art/diagrams/arch-trigger.svg)

</details>

<details markdown="1">
<summary><code>pgdorm.runtime</code>: pools, transactions, telemetry, SQL branch coverage, and the doctor</summary>

![Module dependencies inside pgdorm.runtime](../assets/art/diagrams/arch-runtime.svg)

</details>

<details markdown="1">
<summary><code>pgdorm.migrate</code>: five sub-layers, from catalog snapshots up to the CLI</summary>

![Module dependencies inside the five pgdorm.migrate sub-layers](../assets/art/diagrams/arch-migrate.svg)

</details>

<details markdown="1">
<summary><code>pgdorm.testing</code>: testing toolkit &amp; pytest SQL branch coverage plugin</summary>

![Module dependencies inside pgdorm.testing](../assets/art/diagrams/arch-testing.svg)

</details>

## Coupling

Afferent coupling (Ca) counts the packages that import a package, and efferent coupling (Ce) counts the packages it imports. Instability, Ce/(Ca+Ce), runs from 0 (everything depends on it, so change it with care) to 1 (nothing depends on it, so it is free to change). In a healthy layering, instability rises as you move up the layers.

<!-- dorm:arch coupling -->
| Package | Modules | Imports (efferent, Ce) | Imported by (afferent, Ca) | Instability |
| :--- | ---: | :--- | ---: | ---: |
| `testing` | 2 | `pgdorm`, `typing` | 0 | 1.00 |
| `pgdorm` | 1 | `runtime`, `trigger`, `view`, `routine`, `plpgsql`, `query`, `model`, `enums`, `_pgdorm` | 1 | 0.90 |
| `typing` | 1 | `migrate`, `migrate.enums`, `runtime`, `trigger`, `view`, `routine`, `plpgsql`, `query`, `model`, `enums`, `_pgdorm` | 1 | 0.92 |
| `migrate` | 2 | `migrate._cli`, `migrate._assimilate`, `migrate._exec`, `migrate._plan`, `migrate._catalog`, `migrate.enums` | 1 | 0.86 |
| `migrate._cli` | 8 | `migrate._assimilate`, `migrate._exec`, `migrate._plan`, `migrate._catalog`, `migrate.enums`, `runtime`, `model`, `enums`, `_pgdorm` | 1 | 0.90 |
| `migrate._assimilate` | 16 | `migrate._exec`, `migrate._plan`, `migrate._catalog`, `migrate.enums`, `runtime`, `query`, `model`, `enums`, `_pgdorm` | 2 | 0.82 |
| `migrate._exec` | 8 | `migrate._plan`, `migrate._catalog`, `runtime`, `query`, `model`, `enums`, `_pgdorm` | 3 | 0.70 |
| `migrate._plan` | 19 | `migrate._catalog`, `migrate.enums`, `runtime`, `trigger`, `view`, `routine`, `model`, `enums`, `_pgdorm` | 4 | 0.69 |
| `migrate._catalog` | 13 | `runtime`, `query`, `model`, `enums`, `_pgdorm` | 5 | 0.50 |
| `migrate.enums` | 1 | `enums` | 5 | 0.17 |
| `runtime` | 13 | `trigger`, `view`, `routine`, `query`, `model`, `enums`, `_pgdorm` | 7 | 0.50 |
| `trigger` | 3 | `plpgsql`, `query`, `model`, `enums`, `_pgdorm` | 4 | 0.56 |
| `view` | 2 | `query`, `model`, `enums`, `_pgdorm` | 4 | 0.50 |
| `routine` | 2 | `query`, `model`, `enums`, `_pgdorm` | 4 | 0.50 |
| `plpgsql` | 3 | `query`, `model`, `_pgdorm` | 3 | 0.50 |
| `query` | 19 | `model`, `enums`, `_pgdorm` | 10 | 0.23 |
| `model` | 23 | `enums`, `_pgdorm` | 13 | 0.13 |
| `enums` | 1 | — | 14 | 0.00 |

**Most imported from other packages:** `pgdorm._pgdorm` (65), `pgdorm.model` (65), `pgdorm.enums` (57), `pgdorm.migrate._catalog` (42), `pgdorm.query` (27).

**Widest importers:** `pgdorm.model` (19), `pgdorm.migrate._assimilate._runner` (16), `pgdorm.model._table` (15), `pgdorm.query` (13), `pgdorm.query._compile` (13).
<!-- /dorm:arch -->

## Rust crates

![Cargo workspace crates and how they depend on each other](../assets/art/diagrams/arch-crates.svg)

<!-- dorm:arch crates -->
| Crate | Workspace crates used | External dependencies |
| :--- | :--- | :--- |
| `pgdorm-compiler` | `pgdorm-ir` | `itoa`, `siphasher`, `thiserror` |
| `pgdorm-erd` | `pgdorm-ir` | — |
| `pgdorm-ir` | — | `sha2`, `thiserror`, `uuid` |
| `pgdorm-py` | `pgdorm-compiler`, `pgdorm-erd`, `pgdorm-ir`, `pgdorm-wire` | `arrow`, `parking_lot`, `pyo3`, `tokio`, `uuid` |
| `pgdorm-wire` | `pgdorm-compiler`, `pgdorm-ir` | `arrow`, `bytes`, `fallible-iterator`, `itoa`, `lru`, `parking_lot`, `postgres-protocol`, `rustls`, `ryu`, `sha2`, `thiserror`, `tokio`, `uuid` |
| `pgdorm-wirecov` | `pgdorm-compiler`, `pgdorm-ir`, `pgdorm-wire` | `bytes`, `itoa`, `parking_lot`, `postgres-protocol`, `sqlparser`, `tokio` |
| `pgdorm-wirecov-py` | `pgdorm-compiler`, `pgdorm-ir`, `pgdorm-wire`, `pgdorm-wirecov` | `pyo3` |
<!-- /dorm:arch -->

`cargo machete` reports no unused dependencies in the workspace.

<details markdown="1">
<summary><code>pgdorm-ir</code>: schema IR, types, and values</summary>

![Module dependencies inside the pgdorm-ir crate](../assets/art/diagrams/arch-rust-ir.svg)

</details>

<details markdown="1">
<summary><code>pgdorm-erd</code>: pure-Rust SVG Entity-Relationship Diagram renderer</summary>

![Module dependencies inside the pgdorm-erd crate](../assets/art/diagrams/arch-rust-erd.svg)

</details>

<details markdown="1">
<summary><code>pgdorm-compiler</code>: SQL AST, writer, DDL emitter, and SQL branch coverage probes</summary>

![Module dependencies inside the pgdorm-compiler crate](../assets/art/diagrams/arch-rust-compiler.svg)

</details>

<details markdown="1">
<summary><code>pgdorm-wire</code>: the Tokio PostgreSQL v3 binary wire client &amp; interleaved SQL coverage probe slots</summary>

![Module dependencies inside the pgdorm-wire crate](../assets/art/diagrams/arch-rust-wire.svg)

</details>

<details markdown="1">
<summary><code>pgdorm-wirecov</code>: optional PostgreSQL v3 wire SQL parser &amp; loopback coverage proxy (shipped via <code>pgdorm-wirecov</code>)</summary>

![Module dependencies inside the pgdorm-wirecov crate](../assets/art/diagrams/arch-rust-wirecov.svg)

</details>

<details markdown="1">
<summary><code>pgdorm-py</code>: the PyO3 bindings behind <code>pgdorm._pgdorm</code></summary>

![Module dependencies inside the pgdorm-py crate](../assets/art/diagrams/arch-rust-py.svg)

</details>

## Structural SQL AST branch coverage

Because `pgdorm` compiles every query from a typed Rust AST with zero raw SQL, structural SQL branch coverage spans four clean architectural layers with zero overhead when disabled:

<div class="dorm-flow" role="figure" aria-label="Structural SQL AST branch coverage four-layer architecture">
  <div class="dorm-flow__steps">
    <div class="dorm-flow__node dorm-flow__node--ok">
      <span class="dorm-flow__kicker">1 · Compiler</span>
      <span class="dorm-flow__title"><code>pgdorm-compiler::coverage</code></span>
      <span class="dorm-flow__desc">Static 3VL / 6-stage branch catalog &amp; shadow probe SQL</span>
    </div>
    <span class="dorm-flow__arrow" aria-hidden="true"></span>
    <div class="dorm-flow__node">
      <span class="dorm-flow__kicker">2 · Wire Engine</span>
      <span class="dorm-flow__title"><code>pgdorm-wire::conn::probe</code></span>
      <span class="dorm-flow__desc">1-RTT interleaved <code>SAVEPOINT _pgdorm_cov</code> invisible slots</span>
    </div>
    <span class="dorm-flow__arrow" aria-hidden="true"></span>
    <div class="dorm-flow__node dorm-flow__node--rust">
      <span class="dorm-flow__kicker">3 · FFI Boundary</span>
      <span class="dorm-flow__title"><code>pgdorm-py::<wbr>query::<wbr>coverage</code></span>
      <span class="dorm-flow__desc">Zero-overhead optional <code>AttachedProbe</code> FFI handle</span>
    </div>
    <span class="dorm-flow__arrow" aria-hidden="true"></span>
    <div class="dorm-flow__node dorm-flow__node--amber">
      <span class="dorm-flow__kicker">4 · Python &amp; Pytest</span>
      <span class="dorm-flow__title"><code>_pgdorm_pytest</code> + <code>pgdorm.runtime</code></span>
      <span class="dorm-flow__desc"><code>xdist</code> merge, CI exports &amp; 99% floor</span>
    </div>
  </div>
</div>

- **Compiler (`pgdorm-compiler::coverage`):** Extracts a deterministic, value-invariant branch catalog from `(QueryAst, SchemaNullability)` across 6 stages (safety/volatility check, `NOT NULL` 3-valued logic pruning, SELECT/CTE/set-op & DML branch extraction, short-circuit barrier wrapping, shadow probe SQL emission, and `CommandComplete` result-derived hit finalization).
- **Wire engine (`pgdorm-wire::conn::probe`):** Interleaves unnamed shadow probes inside self-healing `SAVEPOINT _pgdorm_cov` / `RELEASE SAVEPOINT _pgdorm_cov` slots in the same 1-RTT pipeline `Sync` batch. Probe and wrapper slots are classified as non-visible (`SlotKind::is_visible() == false`), so `pool.trace()`, `TelemetryHook`, `PoolCounters`, prepared-statement caches, and `examples/__wire__/` never drift.
- **FFI boundary (`pgdorm-py::query::coverage`):** Attaches an optional `Option<Arc<AttachedProbe>>` handle onto compiled queries only when coverage is active; in production the field stays `None` with zero allocations or stack inspection.
- **Python runtime & pytest plugin (`pgdorm.runtime._sql_cov*`, `pgdorm.testing`, `_pgdorm_pytest`):** Aggregates branch hits by `ShapeHash`, merges `pytest-xdist` worker payloads on the controller, renders `term-missing` / JSON reports, and enforces `pgdorm`'s own `sql_branch_cov` self-dogfooding ratchet in `tools/archmap/budget.toml`. See the [Structural SQL AST Branch Coverage guide](../guide/sql-branch-coverage.md) for usage and CI recipes.

## Complexity & parameter budget

`tools/archmap/budget.toml` turns complexity, signature, boundary, and coverage budgets into a ratchet, and `tests/architecture/test_archmap.py` enforces it:

- every Python function must stay within a SonarSource cognitive complexity of 15 with **zero grandfathered exceptions**;
- every Python function must take at most 8 non-`self`/`cls` parameters (grandfathered caps apply only to public ergonomic `pgdorm` APIs);
- `python tools/archmap update` only ever lowers a cap, so paid-down debt stays paid. Adding new parameter or table debt takes an explicit `--accept-new-debt`, which shows up in review as a `budget.toml` diff.

<!-- dorm:arch budget -->
- **Parameter count:** 10 public Python API functions take more than 8 parameters (0 internal/tools/bench exceptions).
- **Cognitive complexity:** 0 exceptions — every Python function scores ≤ 15 (hard rule).
- **Boundary & surface caps:** FFI call arity ≤ 8, typing casts ≤ 18, `_pgdorm.pyi` `object` annotations ≤ 4, `pgdorm.__all__` ≤ 196, `pgdorm.migrate.__all__` ≤ 165.
- **Coverage floors:** SQL AST branches ≥ 100.0%, docs example branches ≥ 70.0%, added/modified Rust lines ≥ 90.0%.

<details markdown="1">
<summary>Grandfathered functions (parameter-count caps)</summary>

| Function | Cap |
| :--- | ---: |
| `pgdorm/runtime/_read_pool.py::ReadPool::connect` | 16 |
| `pgdorm/migrate/_assimilate/_runner.py::scaffold_from_db` | 12 |
| `pgdorm/migrate/_exec/_runner.py::upgrade_schema` | 12 |
| `pgdorm/migrate/_exec/_runner.py::sync_schema` | 11 |
| `pgdorm/model/_fields.py::col` | 11 |
| `pgdorm/model/_table.py::Table::__init_subclass__` | 11 |
| `pgdorm/migrate/_assimilate/_adoption.py::suggest_adoption_map` | 9 |
| `pgdorm/model/_fields.py::fk` | 9 |
| `pgdorm/model/_fields.py::self_fk` | 9 |
| `pgdorm/runtime/_pool.py::Pool::retry_transaction` | 9 |

</details>
<!-- /dorm:arch -->

## Hotspots

Size alone doesn't say where refactoring pays off. Following Adam Tornhill's *Your Code as a Crime Scene*, a **hotspot** is code that is both complex and changed often. The score multiplies the number of commits touching a file (following renames) by its total cognitive complexity, or by its line count for Rust. Hotspots move with every commit, so they are not committed here. Run the ranking locally instead:

```bash
uv run --no-sync python tools/archmap hotspots
```

## Commands

```bash
# Check the import contracts (add --verbose to see every import chain)
uv run --no-sync lint-imports

# Browse and drill into the import graph in your browser (adds uvicorn for this run only)
uv run --no-sync --with uvicorn import-linter explore pgdorm

# Re-render stale diagrams, refresh snapshot.json + this page, and tighten budget.toml
# (needs Graphviz: `brew install graphviz`; cargo-modules for the Rust module maps)
uv run --no-sync python tools/archmap update

# Fail on stale diagrams, a stale snapshot or budget overruns (--rust also re-checks the cargo-modules maps)
uv run --no-sync python tools/archmap check --rust

# Rank refactoring hotspots: commits x cognitive complexity
uv run --no-sync python tools/archmap hotspots
```

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← How This Book Is Built](index.md) | [1 · Unit of Work & Identity Map →](../story/field_notes_uow_and_identity_map.md) |
<!-- /dorm:nav -->
