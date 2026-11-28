# Backstage — Architecture Map & Code Health

`pgdorm` is a Rust core with a thin Python surface. This page maps how the pieces depend on each other and where the code carries debt. Every diagram and table is generated from the live code by `tools/archmap`, which is assembled from standard tools rather than custom graph code:

- **[grimp](https://github.com/python-grimp/grimp)** builds the Python import graph. It is the engine behind import-linter, and it also knows which imports are `lazy` ([PEP 810](https://peps.python.org/pep-0810/)).
- **[import-linter](https://import-linter.readthedocs.io/)** enforces the layering contracts in `pyproject.toml`.
- **[cargo-modules](https://github.com/regexident/cargo-modules)** resolves Rust `use` items with rust-analyzer.
- **[Graphviz](https://graphviz.org/)** lays the graphs out: `tred` removes implied edges and `dot` draws the layers.
- **[complexipy](https://github.com/rohaquinlop/complexipy)** scores the cognitive complexity of Python functions with SonarSource's rules.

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
| Subpackages flow strictly downward (testing > typing > migrate > runtime > query > model) | `layers` |
| pgdorm.migrate sub-layers flow strictly downward (_cli > _assimilate > _exec > _plan > _catalog) | `layers` |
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
| `pgdorm` | 1 | `runtime`, `query`, `model`, `_pgdorm` | 1 | 0.80 |
| `typing` | 1 | `migrate`, `runtime`, `query`, `model`, `_pgdorm` | 0 | 1.00 |
| `migrate` | 2 | `migrate._cli`, `migrate._assimilate`, `migrate._exec`, `migrate._plan`, `migrate._catalog` | 1 | 0.83 |
| `migrate._cli` | 4 | `migrate._assimilate`, `migrate._exec`, `migrate._plan`, `migrate._catalog`, `runtime`, `model` | 1 | 0.86 |
| `migrate._assimilate` | 8 | `migrate._exec`, `migrate._plan`, `migrate._catalog`, `runtime`, `query`, `model`, `_pgdorm` | 2 | 0.78 |
| `migrate._exec` | 4 | `migrate._plan`, `migrate._catalog`, `runtime`, `query`, `model`, `_pgdorm` | 3 | 0.67 |
| `migrate._plan` | 9 | `migrate._catalog`, `runtime`, `model`, `_pgdorm` | 4 | 0.50 |
| `migrate._catalog` | 6 | `runtime`, `query`, `model`, `_pgdorm` | 5 | 0.44 |
| `runtime` | 9 | `query`, `model`, `_pgdorm` | 7 | 0.30 |
| `query` | 12 | `model`, `_pgdorm` | 6 | 0.25 |
| `model` | 11 | `_pgdorm` | 9 | 0.10 |

**Most imported from other packages:** `pgdorm.model` (34), `pgdorm._pgdorm` (25), `pgdorm.migrate._catalog` (20), `pgdorm.query` (12), `pgdorm.runtime` (11).

**Widest importers:** `pgdorm.migrate._assimilate._runner` (12), `pgdorm.query` (10), `pgdorm.query._compile` (10), `pgdorm.runtime._pool` (9), `pgdorm.migrate._cli._app` (8).
<!-- /dorm:arch -->

## Rust crates

![Cargo workspace crates and how they depend on each other](../assets/art/diagrams/arch-crates.svg)

<!-- dorm:arch crates -->
| Crate | Workspace crates used | External dependencies |
| :--- | :--- | :--- |
| `pgdorm-compiler` | `pgdorm-ir` | `itoa` |
| `pgdorm-ir` | — | `thiserror`, `uuid` |
| `pgdorm-py` | `pgdorm-compiler`, `pgdorm-ir`, `pgdorm-wire` | `arrow`, `pyo3`, `tokio`, `uuid` |
| `pgdorm-wire` | `pgdorm-compiler`, `pgdorm-ir` | `arrow`, `bytes`, `fallible-iterator`, `itoa`, `lru`, `parking_lot`, `postgres-protocol`, `rustls`, `sha2`, `thiserror`, `tokio`, `uuid` |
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
- **File size:** 28 Python modules and 27 Rust files are over the 350-line budget.
- **Cognitive complexity:** 47 Python functions score over 15.

<details markdown="1">
<summary>Grandfathered functions (cognitive-complexity caps)</summary>

| Function | Cap |
| :--- | ---: |
| `pgdorm/migrate/_assimilate/_codegen.py::scaffold_models` | 171 |
| `pgdorm/migrate/_assimilate/_audit.py::analyze_onboarding` | 107 |
| `pgdorm/migrate/_assimilate/_audit_pg.py::introspect_catalog_extras` | 83 |
| `pgdorm/migrate/_catalog/_from_pg.py::introspect_schema` | 79 |
| `pgdorm/model/_table.py::Table::__init_subclass__` | 78 |
| `pgdorm/migrate/_catalog/_from_tables.py::snapshot_from_tables` | 68 |
| `pgdorm/migrate/_plan/_order.py::op_provides` | 65 |
| `pgdorm/migrate/_assimilate/_adoption.py::suggest_adoption_map` | 61 |
| `pgdorm/migrate/_plan/_diff.py::_diff_table_constraints` | 58 |
| `pgdorm/migrate/_plan/_diff.py::_diff_table_columns` | 57 |
| `pgdorm/migrate/_plan/_replay.py::apply_op` | 51 |
| `pgdorm/model/_meta.py::TableMeta::__new__` | 46 |
| `pgdorm/model/_types.py::resolve_pg_type` | 45 |
| `pgdorm/migrate/_cli/_app.py::_dispatch` | 44 |
| `pgdorm/model/_rules.py::resolve_constraints` | 44 |
| `pgdorm/migrate/_plan/_order.py::op_requires` | 39 |
| `pgdorm/migrate/_assimilate/_adoption.py::detect_rename_impacts` | 38 |
| `pgdorm/migrate/_assimilate/_adoption.py::build_adoption_ops` | 37 |
| `pgdorm/runtime/_doctor.py::doctor` | 37 |
| `pgdorm/model/_inheritance.py::init_cti_subclass` | 36 |
| `pgdorm/migrate/_assimilate/_adoption.py::validate_adoption_map` | 34 |
| `pgdorm/model/_pydantic.py::build_table_core_schema` | 34 |
| `pgdorm/query/_joins.py::resolve_join` | 32 |
| `pgdorm/query/_cti.py::compile_cti_insert` | 31 |
| `pgdorm/migrate/_assimilate/_audit.py::_detect_type_table_candidates` | 30 |
| `pgdorm/runtime/_trace.py::ExplainPlan::format_structure` | 27 |
| `pgdorm/model/_rules.py::validate_schema_set` | 25 |
| `pgdorm/migrate/_assimilate/_external.py::render_phased_sql` | 24 |
| `pgdorm/query/_compile.py::_result_formats_for_stmt` | 23 |
| `pgdorm/migrate/_assimilate/_codegen.py::_render_adoption_map` | 22 |
| `pgdorm/query/_compile_select.py::compile_select` | 22 |
| `pgdorm/migrate/_plan/_order.py::_defer_cross_op_fks` | 21 |
| `pgdorm/query/_cti.py::compile_insert_subtype` | 21 |
| `pgdorm/migrate/_assimilate/_codegen.py::_project_table` | 20 |
| `pgdorm/migrate/_assimilate/_codegen.py::_topo_order_tables` | 19 |
| `pgdorm/migrate/_catalog/_canon.py::canonicalize_snapshot_with_pg` | 19 |
| `pgdorm/migrate/_plan/_hazards.py::analyze_op_hazards` | 19 |
| `pgdorm/migrate/_plan/_hazards.py::is_safe_type_widening` | 19 |
| `pgdorm/model/_rules.py::resolve_type_table_seeds` | 19 |
| `pgdorm/model/_table.py::Table::_register_mixin` | 19 |
| `pgdorm/query/_dml.py::_build_on_conflict_do_update` | 19 |
| `pgdorm/migrate/_assimilate/_codegen.py::_render_type_table_enum` | 17 |
| `pgdorm/migrate/_catalog/_models.py::SchemaSnapshot::unvalidated_constraints` | 17 |
| `pgdorm/migrate/_exec/_runner.py::_run_tx_group` | 17 |
| `pgdorm/migrate/_exec/_runner.py::upgrade_schema` | 17 |
| `pgdorm/model/_inheritance.py::build_inheritance_checks` | 17 |
| `pgdorm/migrate/_plan/_diff.py::_topo_sort_tables` | 16 |

</details>

<details markdown="1">
<summary>Grandfathered files (line caps)</summary>

| File | Cap |
| :--- | ---: |
| `crates/pgdorm-ir/src/erd.rs` | 1216 |
| `python/pgdorm/migrate/_assimilate/_audit.py` | 976 |
| `crates/pgdorm-compiler/src/ddl_ops.rs` | 787 |
| `crates/pgdorm-compiler/src/compose.rs` | 775 |
| `python/pgdorm/migrate/_assimilate/_codegen.py` | 745 |
| `crates/pgdorm-wire/src/config.rs` | 714 |
| `python/pgdorm/runtime/_pool.py` | 711 |
| `crates/pgdorm-compiler/src/emit/mod.rs` | 703 |
| `python/pgdorm/migrate/_catalog/_models.py` | 680 |
| `crates/pgdorm-py/src/query/mod.rs` | 678 |
| `python/pgdorm/migrate/_assimilate/_adoption.py` | 678 |
| `python/pgdorm/model/_types.py` | 678 |
| `crates/pgdorm-wire/src/conn/mod.rs` | 672 |
| `python/pgdorm/migrate/_exec/_runner.py` | 629 |
| `python/pgdorm/model/_table.py` | 622 |
| `crates/pgdorm-wire/src/transport.rs` | 618 |
| `python/pgdorm/model/_expr.py` | 614 |
| `python/pgdorm/query/_select.py` | 613 |
| `crates/pgdorm-py/src/query/compose.rs` | 607 |
| `crates/pgdorm-py/src/hydrate.rs` | 598 |
| `python/pgdorm/migrate/_plan/_ops.py` | 596 |
| `crates/pgdorm-compiler/src/writer.rs` | 592 |
| `crates/pgdorm-compiler/src/ast.rs` | 572 |
| `python/pgdorm/migrate/_plan/_order.py` | 569 |
| `crates/pgdorm-py/src/pool/mod.rs` | 549 |
| `crates/pgdorm-wire/src/pool.rs` | 542 |
| `python/pgdorm/model/_rules.py` | 535 |
| `crates/pgdorm-wire/src/json.rs` | 530 |
| `python/pgdorm/model/_columns.py` | 525 |
| `python/pgdorm/migrate/_plan/_diff.py` | 523 |
| `crates/pgdorm-py/src/ddl.rs` | 522 |
| `python/pgdorm/migrate/_cli/_app.py` | 522 |
| `crates/pgdorm-wire/src/conn/pipeline.rs` | 520 |
| `crates/pgdorm-py/src/convert.rs` | 510 |
| `python/pgdorm/runtime/_executors.py` | 509 |
| `crates/pgdorm-wire/src/arrow/copy_in.rs` | 467 |
| `python/pgdorm/migrate/_catalog/_from_pg.py` | 465 |
| `python/pgdorm/migrate/_exec/_ledger.py` | 454 |
| `crates/pgdorm-ir/src/schema.rs` | 442 |
| `python/pgdorm/migrate/_plan/_ddl_ops.py` | 440 |
| `python/pgdorm/migrate/_plan/_ddl.py` | 435 |
| `crates/pgdorm-wire/src/stream.rs` | 425 |
| `crates/pgdorm-wire/src/tx.rs` | 425 |
| `crates/pgdorm-wire/src/codec/mod.rs` | 424 |
| `python/pgdorm/migrate/_plan/_replay.py` | 412 |
| `crates/pgdorm-wire/src/arrow/mod.rs` | 407 |
| `crates/pgdorm-py/src/expr.rs` | 406 |
| `python/pgdorm/migrate/_assimilate/_audit_pg.py` | 405 |
| `python/pgdorm/migrate/_assimilate/_rules.py` | 397 |
| `python/pgdorm/__init__.py` | 396 |
| `python/pgdorm/query/_compile.py` | 390 |
| `python/pgdorm/migrate/__init__.py` | 387 |
| `python/pgdorm/runtime/_doctor.py` | 384 |
| `crates/pgdorm-wire/src/copy.rs` | 381 |
| `crates/pgdorm-ir/src/numeric.rs` | 366 |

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
| [← How This Book Is Built](index.md) |  |
<!-- /dorm:nav -->
