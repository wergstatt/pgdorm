# Backstage — Architecture Map & Code Health

`pgdorm` is a Rust core with a thin Python surface. This page maps how the pieces depend on each other and where the code carries debt. Every diagram and table is generated from the live code by `tools/archmap`, which is assembled from standard tools rather than custom graph code:

- **[grimp](https://github.com/python-grimp/grimp)** builds the Python import graph. It is the engine behind import-linter, and it also knows which imports are `lazy` ([PEP 810](https://peps.python.org/pep-0810/)).
- **[import-linter](https://import-linter.readthedocs.io/)** enforces the layering contracts in `pyproject.toml`.
- **[cargo-modules](https://github.com/regexident/cargo-modules)** resolves Rust `use` items with rust-analyzer.
- **[Graphviz](https://graphviz.org/)** lays the graphs out: `tred` removes implied edges and `dot` draws the layers.
- **[complexipy](https://github.com/rohaquinlop/complexipy)** scores the cognitive complexity of Python functions with SonarSource's rules.

## Codebase footprint

![pgdorm codebase SLOC breakdown](../assets/art/diagrams/codebase_loc.svg)

Non-blank, non-comment SLOC across the repository (excluding vendored `upstream/` fixtures). Rust crates are split into production code (`crates/*/src/`) vs. tests (`crates/*/tests/` and inline `#[cfg(test)]` blocks).

## How to read the maps

- An arrow **A → B** means *A imports B*. Imports only ever point down, toward the Rust core.
- Each map is drawn as a **transitive reduction**: an import that a longer chain of arrows already implies is left out. The full import counts are in the [coupling table](#coupling).
- **Box borders** encode file size against the [budget](#size-complexity-budget): plain up to 350 lines, orange for 351–600 lines, red above 600.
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
| pgdorm.testing builds only on the root `pgdorm` facade | `forbidden` |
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
<summary><code>pgdorm.runtime</code>: pools, transactions, telemetry and the doctor</summary>

![Module dependencies inside pgdorm.runtime](../assets/art/diagrams/arch-runtime.svg)

</details>

<details markdown="1">
<summary><code>pgdorm.migrate</code>: five sub-layers, from catalog snapshots up to the CLI</summary>

![Module dependencies inside the five pgdorm.migrate sub-layers](../assets/art/diagrams/arch-migrate.svg)

</details>

## Coupling

Afferent coupling (Ca) counts the packages that import a package, and efferent coupling (Ce) counts the packages it imports. Instability, Ce/(Ca+Ce), runs from 0 (everything depends on it, so change it with care) to 1 (nothing depends on it, so it is free to change). In a healthy layering, instability rises as you move up the layers.

<!-- dorm:arch coupling -->
| Package | Modules | Imports (efferent, Ce) | Imported by (afferent, Ca) | Instability |
| :--- | ---: | :--- | ---: | ---: |
| `testing` | 1 | `pgdorm` | 0 | 1.00 |
| `pgdorm` | 1 | `runtime`, `trigger`, `view`, `routine`, `plpgsql`, `query`, `model`, `enums`, `_pgdorm` | 1 | 0.90 |
| `typing` | 1 | `migrate`, `migrate.enums`, `runtime`, `trigger`, `view`, `routine`, `plpgsql`, `query`, `model`, `enums`, `_pgdorm` | 0 | 1.00 |
| `migrate` | 2 | `migrate._cli`, `migrate._assimilate`, `migrate._exec`, `migrate._plan`, `migrate._catalog`, `migrate.enums` | 1 | 0.86 |
| `migrate._cli` | 8 | `migrate._assimilate`, `migrate._exec`, `migrate._plan`, `migrate._catalog`, `migrate.enums`, `runtime`, `model`, `enums` | 1 | 0.89 |
| `migrate._assimilate` | 22 | `migrate._exec`, `migrate._plan`, `migrate._catalog`, `migrate.enums`, `runtime`, `query`, `model`, `enums`, `_pgdorm` | 2 | 0.82 |
| `migrate._exec` | 8 | `migrate._plan`, `migrate._catalog`, `runtime`, `query`, `model`, `enums`, `_pgdorm` | 3 | 0.70 |
| `migrate._plan` | 27 | `migrate._catalog`, `migrate.enums`, `runtime`, `trigger`, `view`, `routine`, `model`, `enums`, `_pgdorm` | 4 | 0.69 |
| `migrate._catalog` | 14 | `runtime`, `query`, `model`, `enums`, `_pgdorm` | 5 | 0.50 |
| `migrate.enums` | 1 | — | 5 | 0.00 |
| `runtime` | 12 | `trigger`, `view`, `query`, `model`, `enums`, `_pgdorm` | 7 | 0.46 |
| `trigger` | 5 | `plpgsql`, `query`, `model`, `enums`, `_pgdorm` | 4 | 0.56 |
| `view` | 4 | `query`, `model`, `enums`, `_pgdorm` | 4 | 0.50 |
| `routine` | 2 | `query`, `model`, `enums`, `_pgdorm` | 3 | 0.57 |
| `plpgsql` | 3 | `query`, `model`, `_pgdorm` | 3 | 0.50 |
| `query` | 24 | `model`, `enums`, `_pgdorm` | 10 | 0.23 |
| `model` | 34 | `enums`, `_pgdorm` | 13 | 0.13 |
| `enums` | 1 | — | 13 | 0.00 |

**Most imported from other packages:** `pgdorm._pgdorm` (70), `pgdorm.model` (70), `pgdorm.migrate._catalog` (55), `pgdorm.enums` (54), `pgdorm.migrate.enums` (28).

**Widest importers:** `pgdorm.model` (23), `pgdorm.model._table` (17), `pgdorm.migrate._assimilate._runner` (15), `pgdorm.runtime._pool` (14), `pgdorm.query` (13).
<!-- /dorm:arch -->

## Rust crates

![Cargo workspace crates and how they depend on each other](../assets/art/diagrams/arch-crates.svg)

<!-- dorm:arch crates -->
| Crate | Workspace crates used | External dependencies |
| :--- | :--- | :--- |
| `pgdorm-compiler` | `pgdorm-ir` | `itoa`, `siphasher` |
| `pgdorm-ir` | — | `sha2`, `thiserror`, `uuid` |
| `pgdorm-py` | `pgdorm-compiler`, `pgdorm-ir`, `pgdorm-wire` | `arrow`, `parking_lot`, `pyo3`, `tokio`, `uuid` |
| `pgdorm-wire` | `pgdorm-compiler`, `pgdorm-ir` | `arrow`, `bytes`, `fallible-iterator`, `itoa`, `lru`, `parking_lot`, `postgres-protocol`, `rustls`, `ryu`, `sha2`, `thiserror`, `tokio`, `uuid` |
<!-- /dorm:arch -->

`cargo machete` reports no unused dependencies in the workspace.

<details markdown="1">
<summary><code>pgdorm-ir</code>: schema IR, types, values and the ERD renderer</summary>

![Module dependencies inside the pgdorm-ir crate](../assets/art/diagrams/arch-rust-ir.svg)

</details>

<details markdown="1">
<summary><code>pgdorm-compiler</code>: SQL AST, writer and DDL emitter</summary>

![Module dependencies inside the pgdorm-compiler crate](../assets/art/diagrams/arch-rust-compiler.svg)

</details>

<details markdown="1">
<summary><code>pgdorm-wire</code>: the Tokio PostgreSQL v3 binary wire client</summary>

![Module dependencies inside the pgdorm-wire crate](../assets/art/diagrams/arch-rust-wire.svg)

</details>

<details markdown="1">
<summary><code>pgdorm-py</code>: the PyO3 bindings behind <code>pgdorm._pgdorm</code></summary>

![Module dependencies inside the pgdorm-py crate](../assets/art/diagrams/arch-rust-py.svg)

</details>

## Size & complexity budget

`AGENTS.md` asks for focused modules of about 150–350 lines. `tools/archmap/budget.toml` turns that into a ratchet, and `tests/architecture/test_archmap.py` enforces it:

- a new file must stay within 350 lines, and a new function within a cognitive complexity of 15;
- existing overruns are *grandfathered* at their current size and must not grow;
- `python tools/archmap update` only ever lowers a cap, so paid-down debt stays paid. Adding new debt takes an explicit `--accept-new-debt`, which shows up in review as a `budget.toml` diff.

<!-- dorm:arch budget -->
- **File size:** 28 Python modules and 20 Rust files are over the 350-line budget.
- **Cognitive complexity:** 31 Python functions score over 15.

<details markdown="1">
<summary>Grandfathered functions (cognitive-complexity caps)</summary>

| Function | Cap |
| :--- | ---: |
| `tools/docsgen/bench.py::chart_files` | 113 |
| `bench/orm_benchmarks/pgdorm_bench.py::run_pgdorm_suite` | 82 |
| `tools/docsgen/assimilation_compare.py::_parse_adoption_map` | 68 |
| `tools/docsgen/bench.py::_render_scenario_table` | 63 |
| `tools/docsgen/assimilation_compare.py::_class_tablename` | 50 |
| `tools/docsgen/assimilation_compare.py::_split_sql_statements` | 37 |
| `bench/proxy.py::PgWireProxy::_parse_frontend_frames` | 36 |
| `tools/docsgen/assimilation_compare.py::_parse_scaffold` | 36 |
| `pgdorm/query/_cti.py::compile_cti_insert` | 31 |
| `pgdorm/migrate/_assimilate/_external.py::render_phased_sql` | 24 |
| `tools/docsgen/bench.py::render_value` | 24 |
| `tools/docsgen/bench_code.py::_extract_adapter_snippets` | 24 |
| `pgdorm/query/_compile.py::_result_formats_for_stmt` | 23 |
| `tools/docsgen/assimilation.py::render_case_part` | 23 |
| `tools/docsgen/assimilation_compare.py::_parse_py_source` | 22 |
| `tools/release.py::_cmd_pre_push` | 22 |
| `pgdorm/migrate/_plan/_order.py::_defer_cross_op_fks` | 21 |
| `pgdorm/query/_cti.py::compile_insert_subtype` | 21 |
| `pgdorm/runtime/_extensions.py::create_all_tables` | 21 |
| `pgdorm/migrate/_plan/_objects.py::_plan_routines` | 20 |
| `tools/archmap/dot.py::modules_dot` | 20 |
| `pgdorm/model/_table.py::Table::_finalize_table_columns` | 19 |
| `bench/metrics.py::measure_work` | 18 |
| `tools/docsgen/assimilation_compare.py::render_compare` | 18 |
| `tools/docsgen/lint.py::check_markdown` | 18 |
| `tools/docsgen/sync.py::render_mkdocs_nav` | 18 |
| `tools/docsgen/wire.py::render_book_sql` | 18 |
| `pgdorm/query/_joins.py::resolve_join` | 17 |
| `tools/docsgen/art.py::_eyes` | 17 |
| `pgdorm/migrate/_plan/_objects.py::_plan_views` | 16 |
| `tools/docsgen/lint.py::check_registry` | 16 |

</details>

<details markdown="1">
<summary>Grandfathered files (line caps)</summary>

| File | Cap |
| :--- | ---: |
| `tools/docsgen/bench.py` | 982 |
| `crates/pgdorm-wire/src/config.rs` | 710 |
| `bench/worker.py` | 675 |
| `crates/pgdorm-wire/src/conn/mod.rs` | 671 |
| `python/pgdorm/runtime/_pool.py` | 666 |
| `tools/docsgen/story.py` | 621 |
| `crates/pgdorm-wire/src/transport.rs` | 615 |
| `tools/release.py` | 606 |
| `tools/docsgen/assimilation_compare.py` | 589 |
| `python/pgdorm/model/_expr.py` | 565 |
| `crates/pgdorm-compiler/src/compose.rs` | 540 |
| `python/pgdorm/migrate/_exec/_runner.py` | 540 |
| `crates/pgdorm-compiler/src/emit/mod.rs` | 523 |
| `crates/pgdorm-wire/src/conn/pipeline.rs` | 488 |
| `crates/pgdorm-py/src/ddl.rs` | 486 |
| `python/pgdorm/runtime/_executors.py` | 483 |
| `python/pgdorm/model/_table.py` | 478 |
| `bench/adapters/django_adapter.py` | 473 |
| `crates/pgdorm-wire/src/arrow/copy_in.rs` | 459 |
| `crates/pgdorm-py/src/pool/mod.rs` | 455 |
| `crates/pgdorm-py/src/query/compose.rs` | 441 |
| `bench/adapters/pgdorm_adapter.py` | 430 |
| `crates/pgdorm-wire/src/tx.rs` | 422 |
| `crates/pgdorm-compiler/src/ddl_ops/ast.rs` | 415 |
| `crates/pgdorm-py/src/ddl_objects.rs` | 415 |
| `bench/adapters/piccolo_adapter.py` | 414 |
| `python/pgdorm/query/_select.py` | 407 |
| `python/pgdorm/migrate/_catalog/_from_pg.py` | 403 |
| `python/pgdorm/migrate/_assimilate/_audit_pg.py` | 398 |
| `crates/pgdorm-wire/src/pool.rs` | 396 |
| `bench/orm_benchmarks/pgdorm_bench.py` | 388 |
| `bench/adapters/tortoise_adapter.py` | 385 |
| `crates/pgdorm-wire/src/codec/mod.rs` | 385 |
| `bench/orm_benchmarks/run.py` | 381 |
| `bench/adapters/peewee_adapter.py` | 378 |
| `crates/pgdorm-wire/src/copy.rs` | 378 |
| `python/pgdorm/migrate/_assimilate/_rules.py` | 377 |
| `tools/docsgen/bench_orm.py` | 374 |
| `crates/pgdorm-wire/src/arrow/mod.rs` | 371 |
| `python/pgdorm/model/_types.py` | 371 |
| `python/pgdorm/query/_compile_select.py` | 370 |
| `crates/pgdorm-py/src/convert.rs` | 367 |
| `python/pgdorm/model/_columns.py` | 366 |
| `tools/docsgen/bench_code.py` | 366 |
| `crates/pgdorm-ir/src/numeric.rs` | 363 |
| `python/pgdorm/routine/_function.py` | 354 |
| `crates/pgdorm-py/src/query/mod.rs` | 352 |
| `python/pgdorm/runtime/_doctor.py` | 351 |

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
