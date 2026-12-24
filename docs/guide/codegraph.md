# Postgres CodeGraph

Large repositories span multiple layers — native Rust extensions, typed FFI stubs, Python ORM models (tables, columns, foreign keys, constraints), runtime SQL shapes, tests, and live Markdown documentation. **`pgdorm[codegraph]`** indexes all layers directly into a disposable **`cg` schema** inside PostgreSQL, supports **Copy-on-Write multi-workspace overlays** for parallel development branches and AI agent worktrees, and serves hybrid full-text search, schema inspection, architectural health audits, Graphviz diagrams, and cross-layer path tracing over CLI and a **10-tool MCP server** with **zero raw SQL**.

*Want to prove every SQL branch ran too? Pair CodeGraph with [Structural SQL AST Branch Coverage](sql-branch-coverage.md).*

---

## Why PostgreSQL for a code graph

Instead of maintaining a fragile sidecar index file or running a second database engine, `pgdorm[codegraph]` stores your entire symbol graph inside the PostgreSQL instance your team already runs:

1. **1-RTT typed `pgdorm` queries (zero raw SQL)**: Every read, recursive blast-radius traversal, and batched upsert compiles through `pgdorm`'s typed Rust AST against `CODEGRAPH_REGISTRY` (`cg.*`) — using `NOT MATERIALIZED` overlay CTEs so PostgreSQL pushes predicates directly into covering B-tree, `pg_trgm` GIN, and weighted `TsVector` GIN indexes.
2. **Disposable `UNLOGGED` cache + durable telemetry alongside `_pgdorm` migrations**: All 10 tables live in the isolated `cg` schema. The 5 disposable cache tables (`CodeRepo`, `CodeWorkspace`, `GraphFile`, `SymbolNode`, `SymbolEdge`) are `UNLOGGED` for zero-WAL bulk ingestion, while the 4 `TypeTable` lookups and `QueryLog` telemetry stay durable (`LOGGED`). Your application migrations in `_pgdorm` stay completely untouched, and `init_codegraph(pool, reset=True)` rebuilds the graph from scratch in seconds.
3. **Multi-repository `CodeRepo` isolation**: Index multiple repositories into one PostgreSQL database with strict `(code_repo_id, name)` workspace scoping and cascading deletes.
4. **Live source-of-truth freshness (transparent auto-sync)**: Every MCP and CLI read automatically runs a two-phase stat-first freshness check (`ensure_fresh_sync` + in-memory `StatCache`), skipping the symbol query and write transaction completely when `(size_bytes, mtime_ns)` are clean and updating only dirty files in milliseconds when edits occur. Pass `--no-sync` (CLI) or `auto_sync=False` (MCP) to skip.

---

## 4-layer end-to-end trace

Most code-navigation indexes stop at single-language syntax trees. `pgdorm[codegraph]` links all four layers of a typed database application so a single change immediately surfaces affected source modules, tests, **and** documentation:

<div class="dorm-flow" role="figure" aria-label="4-layer CodeGraph architecture">
  <div class="dorm-flow__steps">
    <div class="dorm-flow__node">
      <span class="dorm-flow__kicker">1 · Rust Core</span>
      <span class="dorm-flow__title"><code>#[pyfunction]</code>, structs &amp; traits</span>
      <span class="dorm-flow__desc">Linked via <code>FFI_BINDS</code></span>
    </div>
    <span class="dorm-flow__arrow" aria-hidden="true"></span>
    <div class="dorm-flow__node">
      <span class="dorm-flow__kicker">2 · PyO3 Boundary</span>
      <span class="dorm-flow__title"><code>.pyi</code> stubs &amp; bindings</span>
      <span class="dorm-flow__desc">Linked via <code>CALLS</code> / <code>IMPORTS</code></span>
    </div>
    <span class="dorm-flow__arrow" aria-hidden="true"></span>
    <div class="dorm-flow__node dorm-flow__node--amber">
      <span class="dorm-flow__kicker">3 · Python &amp; Schema</span>
      <span class="dorm-flow__title"><code>pgd.Table</code> &amp; <code>PG_COLUMN</code></span>
      <span class="dorm-flow__desc"><code>READS_TABLE</code> / <code>WRITES_TABLE</code></span>
    </div>
    <span class="dorm-flow__arrow" aria-hidden="true"></span>
    <div class="dorm-flow__node dorm-flow__node--ok">
      <span class="dorm-flow__kicker">4 · Markdown Docs</span>
      <span class="dorm-flow__title"><code>DOC_SECTION</code> nodes</span>
      <span class="dorm-flow__desc"><code>DOCUMENTS</code> Python &amp; tables</span>
    </div>
  </div>
</div>

| Layer | Node & Edge Kinds | What impact analysis catches |
| :--- | :--- | :--- |
| **Native Rust core** | `STRUCT`, `ENUM`, `TRAIT`, `FUNCTION`, `METHOD`, `VARIABLE`, `FFI_BINDS` | Crate-DAG-scoped callees, `impl` hierarchies (`Self::method` / `Type::method`), `const`/`static` items, and `pub use` re-exports feeding Python bindings |
| **PyO3 FFI boundary** | `FFI_BINDS` (`ProvenanceType.FFI_BRIDGE`) | Exact cross-language hops bridging native Rust code to Python call sites (traversed bidirectionally during path tracing) |
| **Python & `pgd.Table` models** | `PG_TABLE`, `PG_COLUMN`, `PG_CONSTRAINT`, `ENTRYPOINT`, `SQL_SHAPE`, `CLASS`, `FUNCTION`, `METHOD`, `VARIABLE`, `READS_TABLE`, `WRITES_TABLE`, `READS_COLUMN`, `WRITES_COLUMN`, `FK_REFERENCES`, `WITHIN_CONTEXT`, `USES_ESCAPE_HATCH`, `REGISTERS_IN`, `EXECUTES_SHAPE`, `TYPE_ONLY_IMPORT` | Table/column read & write access, foreign keys, constraints, transaction/pipeline/RLS scopes, Rung-2 escape hatches, static complexity/param counts, runtime SQL coverage shapes, entrypoints, `import pgdorm as pgd` aliases, and star re-exports |
| **Live Markdown docs** | `DOC_SECTION`, `DOCUMENTS` (`ProvenanceType.DOC_LINK`) | Explicit code bindings (`dorm:code`, qualified references) and unambiguous exported API mentions pointing to guides and reference sections |

Every edge carries its **source-side `file_path`** in `cg.symbol_edge`, so replacing or deleting a single file cleanly swaps its outgoing edges without rewriting the rest of the graph.

Cross-language resolution stays strictly scoped so unrelated packages never collide:

- **Rust crate-DAG scoping**: Callee lookup resolves in order — same file → explicit `use` imports → same crate → declared workspace `Cargo.toml` dependencies — never via an unscoped global fallback.
- **Python facade & root linking**: Deep `__init__.py` re-export chains, `import X as Y` aliases (such as `import pgdorm as pgd`), star re-exports honoring `__all__`, same-file forward calls, and `tools/` roots all resolve to their canonical definitions.
- **Tiered doc-link precision**: Explicit bindings and qualified symbols link directly; bare inline backtick words attach only to unique exported public symbols, avoiding false matches on internal helpers.

---

## Copy-on-Write multi-workspace overlays

When multiple feature branches or parallel AI agent worktrees operate on the same repository, duplicating a full symbol graph per worktree wastes disk space and sync time.

`pgdorm[codegraph]` solves this with **Copy-on-Write workspace overlays**:

- **`workspace="main"`** holds the base graph (full incremental sync keyed by `file_path`, `(size_bytes, mtime_ns)`, and `content_hash`).
- **Any secondary workspace** (such as `workspace="feature-branch"`) stores **only the delta**:
  - modified or added files (`is_tombstone = False`), and
  - deleted files (`is_tombstone = True`).
  - Files reverted to match `main` automatically prune their overlay row, and syncing a secondary workspace never overwrites `main`'s recorded `cg.code_repo.root_path`.
- **Untouched files are never copied.** Queries resolve the effective view dynamically by combining workspace overrides with non-overridden `main` rows and excluding tombstones.
- **Zero-flag auto-detection & cold-overlay fallback:** Commands automatically detect `.jj/repo` workspaces and `.git` worktrees (`main` for base/standalone checkouts, directory name for secondary checkouts, or `PGDORM_CODEGRAPH_WORKSPACE` override). Fresh secondary workspaces read seamlessly against `main` before their first `sync` (`status` reports `uninitialized overlay; reading base 'main'`).
- **Sub-second incremental `sync`:** Stat metadata skips unchanged files without reading or hashing; dirty files are linked against seeded base symbols so a one-file overlay update completes in a fraction of a second.
- **1-RTT cleanup (`drop-workspace`):** `pgdorm-codegraph drop-workspace <workspace>` deletes a secondary workspace overlay via `ON DELETE CASCADE` without touching `main`.

---

## 60-second setup

Install the optional extra, point `PGDORM_CODEGRAPH_DSN` at a PostgreSQL database, initialize the disposable `cg` schema, and index your repository:

```bash
pip install "pgdorm[codegraph]"
export PGDORM_CODEGRAPH_DSN="postgresql://localhost:5432/pgd"

# Create the disposable `cg` schema (safe alongside `_pgdorm` migrations)
pgdorm-codegraph init

# Index the current repository into `workspace="main"` (with optional VCS churn & SQL coverage telemetry)
pgdorm-codegraph sync --with-metrics --sql-cov sql_cov.json

# Inspect graph counts, schema topology, architectural audit, and Graphviz diagrams
# (on fresh .jj/.git worktrees, reads fall back to `main` automatically before first sync)
pgdorm-codegraph status
pgdorm-codegraph schema Guest
pgdorm-codegraph audit
pgdorm-codegraph viz --mode schema --format dot
pgdorm-codegraph impact Guest
pgdorm-codegraph affected python/myapp/service.py:10-42
pgdorm-codegraph affected --diff
pgdorm-codegraph trace rank_guests compute_score
pgdorm-codegraph stats

# Start the stdio JSON-RPC MCP server for coding agents (10 tools, auto-sync enabled)
pgdorm-codegraph serve --mcp --root /path/to/repo
```

For full subcommand flags and environment details, see the [CLI Reference](../reference/cli.md#pgdorm-codegraph).

### Agent-focused impact & tracing workflows

`pgdorm[codegraph]` formats every response for direct editing and minimal token overhead:

- **Hunk and line-range blast radius (`affected <file:start-end>`, `--diff`, and zero-arg MCP)**: Pass `file.py`, `file.py:42`, `file.py:10-20`, `file.py:10-20,55-60`, or omit `files` / pass `--diff [--rev REV]` (auto-detecting `.jj` and `.git` zero-context diff hunks). Spans resolve to the **innermost-enclosing** symbol (pure deletions match only symbols strictly straddling the anchor line), and output lists **Changed Symbols**, **Unreferenced Symbols** (changed private helpers with zero incoming callers), impacted crates/FFI/tests/docs, and **Suggested Inner-Loop Commands**.
- **Mega-hub dampening & summary-first output**: Transitive impact stops expanding through high-fan-in hubs (threshold `40`) at depth `>= 1` unless the hub itself is the sole queried symbol, listing damped hubs explicitly. Output opens with exact counts (`crates=... ffi=... unit=... integration=... docs=... py=...`), then orders `Rust Crates → FFI Hops → Unit Tests → Integration Tests → Affected Docs → Python Files` with direct depth-1 tests ranked first and per-section caps (`+N more`) so critical crates and tests are never truncated.
- **Shortest cross-layer path (`trace` & `pgdorm_cg_trace`)**: Runs a single cycle-safe recursive CTE across the effective overlay graph (traversing `FFI_BINDS` bidirectionally and excluding test files unless `--include-tests` is passed) to trace the shortest path linking any two Rust, PyO3 FFI, Python, or Markdown symbols.
- **Code-first ranking, `FILE` outlines, & call-site snippets**: `explore` filters out docs and tests by default when code matches exist (`--include-docs` / `--include-tests`), renders verbatim snippets for short containers (`<= 35` lines), and partitions callers as code-first (`[+N tests, +M docs]`). Passing a relative file path to `node` (e.g. `node "python/pgdorm/runtime/_exec/_tx.py"`) renders a structural **Outline** with per-symbol complexity and incoming caller counts. `callers` and `callees` support `--scope {all,code,tests,docs}` and `--show-snippets` (inline `±2`-line call-site context), deduplicate with grouped line lists (`@L12,L18,...`), and record query telemetry in `cg.query_log` (viewable via `pgdorm-codegraph stats`).

### The 10 MCP tools

`pgdorm-codegraph serve --mcp` returns behavioral navigation `instructions` in `initialize` and exposes ten focused, pagination-aware tools over stdio JSON-RPC. Each tool accepts optional `workspace`, `project_path` (for isolated worktrees), and `auto_sync` (default `true`) arguments, prepends a `[cg: <ws> | fresh]` freshness header, and returns token-lean output capped at line boundaries:

| MCP Tool | Purpose |
| :--- | :--- |
| `pgdorm_cg_explore` | Code-first ranked area overview with hybrid GIN `TsVector` + exact-match boosts, health badges, verbatim snippets (including short containers `<= 35` lines), FFI badges, and code-first caller summaries (`include_docs`/`include_tests` opt-in). |
| `pgdorm_cg_node` | File path structural outline (`FILE`, with complexity and caller counts), container member outline (`CLASS`, `STRUCT`, `ENUM`, `TRAIT`, `MODULE`, `PG_TABLE`), or line-numbered source snippet (up to 120 lines) plus health badges, FFI bindings, and partitioned Code/Test/Doc callers. |
| `pgdorm_cg_search` | Paginated hybrid full-text (`TsVector` GIN + `ts_rank`) and substring symbol search across Rust, Python, `pgd.Table`, `PG_COLUMN`, `SQL_SHAPE`, and `DOC_SECTION` nodes. |
| `pgdorm_cg_callers` | Paginated incoming callers and cross-layer references, deduplicated with grouped call-site lines, optional `scope` (`all`/`code`/`tests`/`docs`), and `show_snippets` (`±2`-line call-site context). |
| `pgdorm_cg_callees` | Paginated outgoing calls, table/column reads and writes, and bindings with target definition spans separated from caller call-site lines and optional `show_snippets`. |
| `pgdorm_cg_impact` | Summary-first transitive blast-radius trace with mega-hub dampening and hotspot badges across `CALLS`, `REFERENCES`, `INSTANTIATES`, `EXTENDS`, `IMPLEMENTS`, `FFI_BINDS`, `READS_TABLE`, `WRITES_TABLE`, `READS_COLUMN`, `WRITES_COLUMN`, `FK_REFERENCES`, `REGISTERS_IN`, `EXECUTES_SHAPE`, and `DOCUMENTS`. |
| `pgdorm_cg_affected` | Zero-arg VCS diff blast radius (`diff=true`, optional `rev`) or explicit `files`/`file:start-end` span specs returning Changed Symbols, Unreferenced Symbols, impacted crates/FFI hops/tests/docs, and Suggested Inner-Loop Commands. |
| `pgdorm_cg_trace` | Finds the shortest cycle-safe cross-layer path between `source` and `target` across Rust, PyO3 FFI (`FFI_BINDS` bidirectional), Python, and docs. |
| `pgdorm_cg_schema` | Inspects `PG_TABLE` models, `PG_COLUMN` types/flags, `PG_CONSTRAINT` definitions, outgoing/incoming foreign keys, table readers/writers, and escape hatches. |
| `pgdorm_cg_audit` | Runs architectural health checks: untransacted table writes, Rung-2 escape hatches with reasons, unreferenced `PG_COLUMN`s, uncovered `SQL_SHAPE` branches, and top complexity/churn hotspots. |

---

## Live walkthrough: indexing and CoW overlays

The snippets below are pulled verbatim from [`examples/codegraph_on_postgres.py`](../../examples/codegraph_on_postgres.py) and executed directly against live PostgreSQL.

### 1. Bootstrap the disposable `cg` schema

<!-- dorm:code codegraph_on_postgres#bootstrap_codegraph -->
```python title="examples/codegraph_on_postgres.py · bootstrap_codegraph" hl_lines="6"
async def bootstrap_codegraph(pool: pgd.Pool) -> None:
    # Create the disposable `cg` schema cleanly alongside application migrations (no ledger edits).
    await init_codegraph(pool, reset=True)
    table_names = sorted(t.__pg_table__ for t in CODEGRAPH_REGISTRY.tables)
    print(f"schema={CODEGRAPH_SCHEMA} tables={len(table_names)}")
    # => schema=cg tables=10
```
<!-- /dorm:code -->

### 2. Index the repository into `workspace="main"`

Extract the sample repository's Rust core, PyO3 stub, Python `pgd.Table` model, and Markdown file into `workspace="main"`. *(Because this compact fixture's Markdown doc does not reference a symbol by qualified name, `documents=0` while `ffi=1` and `reads_table=1` resolve across languages.)*

<!-- dorm:code codegraph_on_postgres#index_main_workspace -->
```python title="examples/codegraph_on_postgres.py · index_main_workspace" hl_lines="23 28"
async def index_main_workspace(pool: pgd.Pool, repo_root: Path) -> None:
    # Extract Rust, PyO3 stub, Python `pgd.Table`, and Markdown docs into `workspace="main"`.
    extraction = extract_repository(repo_root)
    stats = await sync_extraction(
        pool,
        repo_key=REPO_KEY,
        root_path=str(repo_root),
        workspace="main",
        result=extraction,
    )
    edge_rows = await pool.all(
        pgd.select(SymbolEdge)
        .columns(SymbolEdge.edge_kind_type_id)
        .join(CodeWorkspace)
        .join(CodeRepo)
        .where((CodeRepo.repo_key == REPO_KEY) & (CodeWorkspace.name == "main"))
    )
    counts = Counter(EdgeKindType(int(row[0])).name for row in edge_rows)
    print(
        f"main: upserted={stats.files_upserted} unchanged={stats.files_unchanged} "
        f"symbols={stats.symbols_written} edges={stats.edges_written}"
    )
    # => main: upserted=5 unchanged=0 symbols=12 edges=21
    print(
        f"cross-layer: ffi={counts['FFI_BINDS']} "
        f"reads_table={counts['READS_TABLE']} documents={counts['DOCUMENTS']}"
    )
    # => cross-layer: ffi=1 reads_table=1 documents=0
```
<!-- /dorm:code -->

### 3. Apply a Copy-on-Write overlay without copying `main`

Modifying one Python file and deleting one Markdown guide writes only **2 delta rows** (1 upsert + 1 tombstone) while leaving all 3 untouched files inherited from `main`:

<!-- dorm:code codegraph_on_postgres#apply_cow_overlay -->
```python title="examples/codegraph_on_postgres.py · apply_cow_overlay" hl_lines="17"
async def apply_cow_overlay(pool: pgd.Pool, repo_root: Path) -> None:
    # Mutate 1 file and delete 1 doc; Copy-on-Write stores only the dirty/tombstoned deltas.
    (repo_root / "python/myapp/service.py").write_text(_SERVICE_MODIFIED_PY, encoding="utf-8")
    (repo_root / "docs/guide/scoring.md").unlink()
    overlay_stats = await sync_extraction(
        pool,
        repo_key=REPO_KEY,
        root_path=str(repo_root),
        workspace="feature-branch",
        result=extract_repository(repo_root),
    )
    print(
        f"overlay: upserted={overlay_stats.files_upserted} "
        f"tombstoned={overlay_stats.files_tombstoned} "
        f"unchanged={overlay_stats.files_unchanged}"
    )
    # => overlay: upserted=1 tombstoned=1 unchanged=3
```
<!-- /dorm:code -->

### 4. Resolve overlay isolation and cross-layer edges in 1 RTT

<!-- dorm:code codegraph_on_postgres#inspect_workspace_isolation -->
```python title="examples/codegraph_on_postgres.py · inspect_workspace_isolation" hl_lines="21"
async def inspect_workspace_isolation(pool: pgd.Pool) -> None:
    # Query `cg.graph_file` in 1 RTT: `main` stays intact, `feature-branch` stores only deltas.
    async with pool.trace() as tr:
        rows = await pool.all(
            pgd.select(GraphFile)
            .columns(CodeWorkspace.name, GraphFile.file_path, GraphFile.is_tombstone)
            .join(CodeWorkspace)
            .join(CodeRepo)
            .where(CodeRepo.repo_key == REPO_KEY)
            .order_by(CodeWorkspace.name.asc(), GraphFile.file_path.asc())
        )
    main_live = {r[1] for r in rows if r[0] == "main" and not r[2]}
    overlay_rows = [(r[1], r[2]) for r in rows if r[0] == "feature-branch"]
    tombstones = {fp for fp, is_tomb in overlay_rows if is_tomb}
    overrides = {fp for fp, is_tomb in overlay_rows if not is_tomb}
    effective_live = (main_live - tombstones) | overrides
    print(
        f"rtts={tr.rtts} main_files={len(main_live)} "
        f"overlay_deltas={len(overlay_rows)} effective_live={len(effective_live)}"
    )
    # => rtts=1 main_files=5 overlay_deltas=2 effective_live=4
```
<!-- /dorm:code -->

<!-- dorm:code codegraph_on_postgres#query_table_callers -->
```python title="examples/codegraph_on_postgres.py · query_table_callers" hl_lines="30 31"
async def query_table_callers(pool: pgd.Pool) -> None:
    # Find every symbol that queries `Guest` or binds to Rust via typed `pgdorm` joins in 1 RTT.
    rows = await pool.all(
        pgd.select(SymbolEdge)
        .columns(
            SymbolEdge.edge_kind_type_id,
            SymbolNode.qualified_name,
            SymbolEdge.target_key,
        )
        .join(
            SymbolNode,
            on=(
                (SymbolEdge.source_key == SymbolNode.symbol_key)
                & (SymbolEdge.code_workspace_id == SymbolNode.code_workspace_id)
            ),
        )
        .join(CodeWorkspace, on=SymbolEdge.code_workspace_id == CodeWorkspace.code_workspace_id)
        .join(CodeRepo)
        .where(
            (CodeRepo.repo_key == REPO_KEY)
            & (CodeWorkspace.name == "main")
            & SymbolEdge.edge_kind_type_id.in_any(
                (EdgeKindType.FFI_BINDS, EdgeKindType.READS_TABLE)
            )
        )
        .order_by(SymbolEdge.edge_kind_type_id.asc(), SymbolNode.qualified_name.asc())
    )
    for kind_id, source_name, target_key in rows:
        print(f"{EdgeKindType(int(kind_id)).name}: {source_name} -> {target_key}")
        # => FFI_BINDS: compute_score -> py:python.myapp._core.compute_score
        # => READS_TABLE: python.myapp.service.rank_guests -> py:myapp.models.Guest
```
<!-- /dorm:code -->

---

## Schema layout (`cg`)

The schema exercises modern PostgreSQL features end-to-end through `pgdorm`'s typed DDL: `UNLOGGED` cache tables + durable `QueryLog`, `pg_trgm` trigram GIN + weighted `setweight` `TsVector` GIN indexes, covering `INCLUDE` indexes for index-only scans, partial indexes (tombstones, ORM/SQL-shape nodes, hotspots, escape hatches, single base workspace), zero-storage `GENERATED ... VIRTUAL` columns (`line_span`, `total_ms`), nullable sparse `JSONB`, fixed-width-first tuple alignment, and declarative `CHECK` constraints.

| Table | Role |
| :--- | :--- |
| `cg.language_type`, `cg.node_kind_type`, `cg.edge_kind_type`, `cg.provenance_type` | Durable `TypeTable` lookup enumerations for languages (`PYTHON`, `RUST`, `MARKDOWN`), 16 node kinds, 19 edge kinds, and 8 provenance tags. |
| `cg.code_repo` | `UNLOGGED` registered repository keyed by `repo_key`, `root_path`, and `schema_version` (`Int4`, `CHECK`-enforced). |
| `cg.code_workspace` | `UNLOGGED` base (`main`, enforced via partial unique index) or Copy-on-Write delta overlay workspace per repository. |
| `cg.graph_file` | `UNLOGGED` indexed file metadata with covering `INCLUDE` index (`content_hash`, `size_bytes`, `mtime_ns`, `language_type_id`, `is_tombstone`), partial tombstone index, and `source_text` snapshot. |
| `cg.symbol_node` | `UNLOGGED` canonical symbol node keyed by `(code_workspace_id, symbol_key)` with sparse nullable `metadata_json`, virtual `line_span`, weighted `setweight` `search_tsv` GIN, multi-column `pg_trgm` GIN (`name`, `qualified_name`, `file_path`), and partial ORM/hotspot indexes. |
| `cg.symbol_edge` | `UNLOGGED` directed edge carrying source-side `file_path`, `Int2` `confidence` (`0..100`), covering `INCLUDE` forward/reverse indexes, and partial `USES_ESCAPE_HATCH` index. |
| `cg.query_log` | Durable (`LOGGED`) per-call CLI/MCP telemetry log recording tool name, query text, hit count, `Int4` sync/query latency (`ms`), virtual `total_ms`, and miss/error status indexed by `(repo_key, created_at DESC)` for `pgdorm-codegraph stats`. |

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← SQL Branch Coverage](sql-branch-coverage.md) | [Testing Your App →](../story/20_testing_your_app.md) |
<!-- /dorm:nav -->
