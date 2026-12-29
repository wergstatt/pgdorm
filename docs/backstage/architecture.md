# Backstage — Architecture Map & Code Health

`pgdorm` is a 100%-PostgreSQL pure-Python 3.14+/3.15+ ORM built on three Python ecosystem pillars — **`psycopg>=3.3.10`** (`libpq` / optional `pgdorm[binary]` Cython `pq: binary`, running 1-RTT `autocommit=True` `conn.pipeline()` execution and binary `COPY`), **`pydantic>=2.14.2`** (`pydantic-core` DTO/JSON engine while keeping `pgd.Table` as lightweight `__slots__`), and lazy-loaded **`typer>=0.29.1`** CLIs (`no-typer-rich-outside-cli`) — paired with a typed SQL compiler (`_sql_fmt.py` + PEP 750 `t"..."` templates, `TableInfo` / `TableIrSpec`, `JsonMode.SERVER` decorrelated CTEs) and online migrations (`_pgdm` internal metadata). This page maps how the eight package layers depend on each other and where the code carries debt. Every diagram and table is generated from the live code by `tools/archmap`, assembled from standard tools rather than custom graph code:

- **[grimp](https://github.com/python-grimp/grimp)** builds the Python import graph. It is the engine behind import-linter, and it also knows which imports are `lazy` ([PEP 810](https://peps.python.org/pep-0810/)).
- **[import-linter](https://import-linter.readthedocs.io/)** enforces the layering contracts in `pyproject.toml`.
- **[Graphviz](https://graphviz.org/)** lays the package and module graphs out: `tred` removes implied edges and `dot` draws the layers.
- **[complexipy](https://github.com/rohaquinlop/complexipy)** scores the cognitive complexity of Python functions with SonarSource's rules.

## Codebase footprint

![pgdorm codebase SLOC breakdown](../assets/art/diagrams/codebase_loc.svg)

Non-blank, non-comment SLOC across the repository (excluding vendored `upstream/` fixtures). Production code (`python/pgdorm/` plus `python/_pgdorm_pytest/`) is split across **5 pure-Python subsystems** — migrations & assimilation, typed SQL compiler & query AST, 1-RTT binary wire & runtime, models/schema IR & enums, and SQL coverage & testing toolkit — alongside **4 test tiers** (unit, live PG 18/19 integration, architecture/compat/support, and docs/typing), documentation & executable examples, and tools & benchmarks.

## How to read the maps

- An arrow **A → B** means *A imports B*. Imports only ever point down through the 8-layer `import-linter` spine toward `pgdorm._compat` and `pgdorm.enums`.
- Each map is drawn as a **transitive reduction**: an import that a longer chain of arrows already implies is left out. The full import counts are in the [coupling table](#coupling).
- **Bold blue boxes** are package facades (`__init__.py`). **Tinted rounded clusters** group related sub-layers, and each node on the package map shows its module count and instability (`I = Ce/(Ca+Ce)`). **Dashed arrows** are `lazy` imports. **Dashed grey boxes** are external packages imported by the group.

## Python package layers

![pgdorm Python package layers, from pgdorm.testing down to pgdorm._compat](../assets/art/diagrams/arch-packages.svg)

`lint-imports` and `tests/architecture/` enforce these contracts across all 8 layers (`testing > typing > migrate > runtime > query > model > enums > _compat`) on every commit:

<!-- dorm:arch contracts -->
| Contract | import-linter type |
| :--- | :--- |
| Subpackages flow strictly downward (testing > typing > errors | fn | types > migrate > runtime > query > model > enums > _compat) | `layers` |
| pgdorm.model sub-layers flow strictly downward (_schema > _rules > _fields > _expr) | `layers` |
| pgdorm.query sub-layers flow strictly downward (_internal > _compile > _ast > _clauses) | `layers` |
| pgdorm.runtime sub-layers flow strictly downward (_pool > _exec > _sql_cov > _primitives) | `layers` |
| pgdorm.migrate sub-layers flow strictly downward (_cli > _exec > _plan > _catalog > enums) | `layers` |
| Private `_modules` are imported only inside their own package (cross-package imports use facades) | `private modules` |
| pgdorm.query._internal is only imported by pgdorm.runtime and pgdorm.migrate | `protected` |
| No import cycles between sibling modules at any depth | `acyclic siblings` |
| pgdorm.testing builds only on the root `pgdorm` and `pgdorm.typing` facades | `forbidden` |
| Only pgdorm.testing imports the root `pgdorm` facade (no internal module reaches back up) | `protected` |
| typer and rich are imported only inside pgdorm.migrate._cli | `forbidden` |
<!-- /dorm:arch -->

A few rules have no import-linter contract type and stay as single-pass AST checks in `tools/repo_lint.py`, `tools/repo_hygiene.py`, and `tests/architecture/`:

- an internal module never imports its own package facade;
- every internal `@dataclass` is `frozen=True, kw_only=True, slots=True` (no internal `TypedDict` outside external JSON boundaries);
- the code has zero raw-SQL entry points, zero `if TYPE_CHECKING:` blocks, zero `from __future__ import annotations`, zero `# noqa: S608` (PEP 750 `t"..."` templates in `_sql_fmt.py` reject raw interpolations), and zero mocking;
- unified `<= 800`-LOC and `<= 46,080`-byte ceiling on source and test files (`examples/` exempt);
- **3-Level / Four-Wall Typing Incentives:**
  - `getattr_calls` shrinking ratchet (`<= 95`; prefer unified `TableInfo` / `__pg_meta__`, frozen dataclasses, and Protocols — forbidding `getattr` on `__pg_*` dunders, private attributes, or `or`-chains);
  - `typing_any` and non-punitive `typing_casts` (floor `>= 12`) both require `# typing-boundary: <reason>` comments;
  - `ty_ignores` (`<= 5`, `typing-boundary-ty-ignore` LIVE; `0` in `tools/`; bare `# ty: ignore` and `# type: ignore` forbidden repo-wide);
  - `getattr-never-return` (`__getattr__(self, name: Never) -> Never` on unconditional-raising fallbacks) and pure-AST `typing_public_objects` ratchet (`<= 209`).

## Inside each package

<details markdown="1">
<summary><code>pgdorm.model</code>: tables, columns, schema IR, rules, and expressions</summary>

![Module dependencies inside pgdorm.model](../assets/art/diagrams/arch-model.svg)

</details>

<details markdown="1">
<summary><code>pgdorm.query</code>: the typed query AST, SQL &amp; DDL compiler, and SQL branch coverage extractor</summary>

![Module dependencies inside pgdorm.query](../assets/art/diagrams/arch-query.svg)

</details>

<details markdown="1">
<summary><code>pgdorm.runtime</code>: 1-RTT <code>psycopg</code> binary pipeline execution, pools, transactions, <code>__slots__</code>/Pydantic hydration, telemetry, SQL branch coverage, and the doctor</summary>

![Module dependencies inside pgdorm.runtime](../assets/art/diagrams/arch-runtime.svg)

</details>

<details markdown="1">
<summary><code>pgdorm.migrate</code>: four sub-layers, from catalog snapshots and <code>_pgdm</code> history tracking up to the CLI</summary>

![Module dependencies inside the four pgdorm.migrate sub-layers](../assets/art/diagrams/arch-migrate.svg)

</details>

<details markdown="1">
<summary><code>pgdorm.testing</code>: testing toolkit, local PG cluster harness &amp; pytest SQL branch coverage plugin</summary>

![Module dependencies inside pgdorm.testing](../assets/art/diagrams/arch-testing.svg)

</details>

## Coupling

Afferent coupling (Ca) counts the packages that import a package, and efferent coupling (Ce) counts the packages it imports. Instability, Ce/(Ca+Ce), runs from 0 (everything depends on it, so change it with care) to 1 (nothing depends on it, so it is free to change). In a healthy layering, instability rises as you move up the layers.

<!-- dorm:arch coupling -->
| Package | Modules | Imports (efferent, Ce) | Imported by (afferent, Ca) | Instability |
| :--- | ---: | :--- | ---: | ---: |
| `testing` | 18 | `pgdorm`, `typing` | 0 | 1.00 |
| `pgdorm` | 1 | `types`, `fn`, `errors`, `runtime`, `query`, `model`, `enums` | 1 | 0.88 |
| `typing` | 1 | `migrate`, `migrate.enums`, `runtime`, `query`, `model`, `enums` | 1 | 0.86 |
| `types` | 1 | `model` | 1 | 0.50 |
| `fn` | 1 | `query`, `model` | 1 | 0.67 |
| `errors` | 1 | `runtime`, `query`, `model` | 1 | 0.75 |
| `migrate` | 2 | `migrate._cli`, `migrate._exec`, `migrate._plan`, `migrate._catalog`, `migrate.enums` | 1 | 0.83 |
| `migrate._cli` | 8 | `migrate._exec`, `migrate._plan`, `migrate._catalog`, `migrate.enums`, `runtime`, `model`, `enums` | 1 | 0.88 |
| `migrate._exec` | 16 | `migrate._plan`, `migrate._catalog`, `migrate.enums`, `runtime`, `query`, `query._internal`, `model`, `enums` | 2 | 0.80 |
| `migrate._plan` | 30 | `migrate._catalog`, `migrate.enums`, `query`, `query._internal`, `model`, `enums` | 3 | 0.67 |
| `migrate._catalog` | 16 | `migrate.enums`, `runtime`, `query`, `query._internal`, `model`, `enums`, `_compat` | 4 | 0.64 |
| `migrate.enums` | 1 | `enums` | 6 | 0.14 |
| `runtime` | 1 | `runtime._pool`, `runtime._exec`, `runtime._sql_cov`, `runtime._primitives`, `query` | 6 | 0.45 |
| `runtime._pool` | 8 | `runtime._exec`, `runtime._primitives`, `query`, `query._internal`, `model`, `enums`, `_compat` | 1 | 0.88 |
| `runtime._exec` | 23 | `runtime._sql_cov`, `runtime._primitives`, `query`, `query._internal`, `model`, `enums`, `_compat` | 2 | 0.78 |
| `runtime._sql_cov` | 9 | `runtime._primitives`, `query`, `query._internal`, `model`, `enums` | 2 | 0.71 |
| `runtime._primitives` | 24 | `query`, `query._internal`, `model`, `enums`, `_compat` | 4 | 0.56 |
| `query` | 1 | `query._compile`, `query._ast`, `query._clauses` | 12 | 0.20 |
| `query._internal` | 1 | `query._compile`, `query._clauses` | 7 | 0.22 |
| `query._compile` | 40 | `query._ast`, `query._clauses`, `model`, `enums`, `_compat` | 2 | 0.71 |
| `query._ast` | 18 | `query._clauses`, `model`, `enums`, `_compat` | 2 | 0.67 |
| `query._clauses` | 10 | `model`, `enums`, `_compat` | 4 | 0.43 |
| `model` | 1 | `model._schema`, `model._rules`, `model._fields`, `model._expr` | 16 | 0.20 |
| `model._schema` | 13 | `model._rules`, `model._fields`, `model._expr`, `enums`, `_compat` | 1 | 0.83 |
| `model._rules` | 12 | `model._fields`, `model._expr`, `enums`, `_compat` | 2 | 0.67 |
| `model._fields` | 4 | `model._expr`, `enums`, `_compat` | 3 | 0.50 |
| `model._expr` | 23 | `enums`, `_compat` | 4 | 0.33 |
| `enums` | 1 | — | 18 | 0.00 |
| `_compat` | 1 | — | 11 | 0.00 |

**Most imported from other packages:** `pgdorm.model` (136), `pgdorm.enums` (94), `pgdorm.migrate._catalog` (48), `pgdorm.query._internal` (48), `pgdorm.query._clauses` (46).

**Widest importers:** `pgdorm.migrate._plan` (25), `pgdorm.model._expr` (21), `pgdorm.migrate._plan._diff` (18), `pgdorm.query._compile` (18), `pgdorm.runtime._primitives` (18).
<!-- /dorm:arch -->

## Structural SQL AST branch coverage

Because `pgdorm` compiles every query from a typed pure-Python AST with zero raw SQL, structural SQL branch coverage spans four clean architectural stages with zero overhead when disabled:

<div class="dorm-flow" role="figure" aria-label="Structural SQL AST branch coverage four-stage pure-Python architecture">
  <div class="dorm-flow__steps">
    <div class="dorm-flow__node dorm-flow__node--ok">
      <span class="dorm-flow__kicker">1 · Compiler</span>
      <span class="dorm-flow__title"><code>pgdorm.query.<wbr>_compile.<wbr>_coverage</code></span>
      <span class="dorm-flow__desc">Static 3VL / 6-stage branch catalog &amp; shadow probe SQL</span>
    </div>
    <span class="dorm-flow__arrow" aria-hidden="true"></span>
    <div class="dorm-flow__node">
      <span class="dorm-flow__kicker">2 · Pipeline Runtime</span>
      <span class="dorm-flow__title"><code>pgdorm.runtime.<wbr>_exec.<wbr>_probe</code></span>
      <span class="dorm-flow__desc">1-RTT interleaved <code>SAVEPOINT _pgdorm_cov</code> silent wire slots</span>
    </div>
    <span class="dorm-flow__arrow" aria-hidden="true"></span>
    <div class="dorm-flow__node">
      <span class="dorm-flow__kicker">3 · Coverage Runtime</span>
      <span class="dorm-flow__title"><code>pgdorm.runtime.<wbr>_sql_cov</code></span>
      <span class="dorm-flow__desc"><code>ShapeHash</code> hit recording, probe runner &amp; report codecs</span>
    </div>
    <span class="dorm-flow__arrow" aria-hidden="true"></span>
    <div class="dorm-flow__node dorm-flow__node--amber">
      <span class="dorm-flow__kicker">4 · Testing &amp; Pytest</span>
      <span class="dorm-flow__title"><code>pgdorm.testing</code> + <code>_pgdorm_pytest</code></span>
      <span class="dorm-flow__desc"><code>xdist</code> merge, CI exports &amp; 100% floor</span>
    </div>
  </div>
</div>

- **Compiler (`pgdorm.query._compile._coverage*`):** Extracts a deterministic, value-invariant branch catalog from `(QueryAst, SchemaNullability)` across 6 stages (safety/volatility check, `NOT NULL` 3-valued logic pruning, SELECT/CTE/set-op & DML branch extraction, short-circuit barrier wrapping, shadow probe SQL emission, and `CommandComplete` result-derived hit finalization).
- **Pipeline runtime (`pgdorm.runtime._exec._probe*`):** Interleaves unnamed shadow probes inside self-healing `SAVEPOINT _pgdorm_cov` / `RELEASE SAVEPOINT _pgdorm_cov` slots in the same 1-RTT `conn.pipeline()` `Sync` batch. Probe and wrapper slots are marked `silent=True`, so `pool.trace()`, `TelemetryHook`, `PoolCounters`, prepared-statement caches, and `examples/__wire__/` never drift.
- **Coverage runtime (`pgdorm.runtime._sql_cov`):** Manages active coverage sessions, maps compiled queries by `ShapeHash`, decodes bitmask probe results, serializes worker payloads, and renders JSON, LCOV, Cobertura, and GitLab Code Quality exports with zero overhead when inactive.
- **Testing & pytest plugin (`pgdorm.testing`, `_pgdorm_pytest`):** Hooks pytest collection and `pytest-xdist` controller merging, prints `term-missing` reports, and enforces `pgdorm`'s own `sql_branch_cov` self-dogfooding ratchet in `tools/archmap/budget.toml`. See the [Structural SQL AST Branch Coverage guide](../guide/sql-branch-coverage.md) for usage and CI recipes.

## Complexity & parameter budget

`tools/archmap/budget.toml` turns complexity, signature, typing, and coverage budgets into a ratchet, and `tests/architecture/test_archmap.py` enforces it:

- every Python function must stay within a SonarSource cognitive complexity of 15 with **zero grandfathered exceptions**;
- every Python function must take at most 8 non-`self`/`cls` parameters (with a narrow exemption for `@*.command()` / `@*.callback()` Typer CLI entrypoints; grandfathered caps apply only to public ergonomic `pgdorm` APIs);
- `python tools/archmap update` only ever lowers a cap, so paid-down debt stays paid. Adding new parameter or table debt takes an explicit `--accept-new-debt`, which shows up in review as a `budget.toml` diff.

<!-- dorm:arch budget -->
- **Parameter count:** 0 public Python API functions take more than 8 parameters (0 internal/tools/bench exceptions).
- **Cognitive complexity:** 0 exceptions — every Python function scores ≤ 15 (hard rule).
- **Typing & surface caps:** typing casts ≤ 14, typing `Any` ≤ 17, `# ty: ignore` ≤ 5, public `object` ≤ 195, `pgdorm.__all__` ≤ 112, `pgdorm.migrate.__all__` ≤ 123.
- **Coverage floors:** SQL AST branches ≥ 100.0%, docs example branches ≥ 70.0%.
- **Package line caps (`[package_lines]`):** `migrate` ≤ 22,750, `query` ≤ 23,000, `runtime` ≤ 20,750, `model` ≤ 18,000, `testing` ≤ 5,750, `root` ≤ 1,500 (total cap 91,750 lines).

<details markdown="1">
<summary>Grandfathered functions (parameter-count caps)</summary>

| Function | Cap |
| :--- | ---: |

</details>
<!-- /dorm:arch -->

## Hotspots

Size alone doesn't say where refactoring pays off. Following Adam Tornhill's *Your Code as a Crime Scene*, a **hotspot** is code that is both complex and changed often. The score multiplies the number of commits touching a file (following renames) by its total cognitive complexity. Hotspots move with every commit, so they are not committed here. Run the ranking locally instead:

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
# (needs Graphviz: `brew install graphviz`)
uv run --no-sync python tools/archmap update

# Fail on stale diagrams, a stale snapshot, or budget overruns
uv run --no-sync python tools/archmap check

# Rank refactoring hotspots: commits x cognitive complexity
uv run --no-sync python tools/archmap hotspots
```

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← How This Book Is Built](index.md) |  |
<!-- /dorm:nav -->
