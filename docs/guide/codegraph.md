# Postgres CodeGraph

Large repositories span multiple layers — native Rust extensions, typed FFI stubs, Python ORM models, tests, and live Markdown documentation. **`pgdorm[codegraph]`** indexes all four layers directly into a disposable **`cg` schema** inside PostgreSQL, supports **Copy-on-Write multi-workspace overlays** for parallel development branches and AI agent worktrees, and serves token-lean impact analysis over CLI and a **7-tool MCP server** with **zero raw SQL**.

*Want to prove every SQL branch ran too? Pair CodeGraph with [Structural SQL AST Branch Coverage](sql-branch-coverage.md).*

---

## Why PostgreSQL for a code graph

Instead of maintaining a fragile sidecar index file or running a second database engine, `pgdorm[codegraph]` stores your entire symbol graph inside the PostgreSQL instance your team already runs:

1. **1-RTT typed `pgdorm` queries (zero raw SQL)**: Every read, recursive blast-radius traversal, and batched upsert compiles through `pgdorm`'s typed Rust AST against `CODEGRAPH_REGISTRY` (`cg.*`) — no stringly-typed SQL fragments and no sidecar query engine.
2. **Disposable `cg` schema alongside `_pgdorm` migrations**: All 9 tables (4 `TypeTable` lookups plus `CodeRepo`, `CodeWorkspace`, `GraphFile`, `SymbolNode`, and `SymbolEdge`) live in the isolated `cg` schema. Your application migrations in `_pgdorm` stay completely untouched, and `init_codegraph(pool, reset=True)` rebuilds the graph from scratch in seconds.
3. **Multi-repository `CodeRepo` isolation**: Index multiple repositories into one PostgreSQL database with strict `(code_repo_id, name)` workspace scoping and cascading deletes.
4. **Live source-of-truth freshness**: Content-hashed incremental sync (`SHA-256`) skips unchanged files and updates only dirty files, symbols, and outgoing edges inside a single transaction.

---

## 4-layer end-to-end trace

Most code-navigation indexes stop at single-language syntax trees. `pgdorm[codegraph]` links all four layers of a typed database application so a single change immediately surfaces affected source modules, tests, **and** documentation:

```mermaid
flowchart LR
    RS["Rust core<br/>(#[pyfunction], structs, traits)"] -->|"FFI_BINDS"| PYI["PyO3 .pyi stubs<br/>& Python bindings"]
    PYI -->|"CALLS / IMPORTS"| PY["Python modules<br/>& services"]
    PY -->|"QUERIES_TABLE"| TBL["pg.Table models<br/>& schemas"]
    MD["Live Markdown docs<br/>(DOC_SECTION)"] -->|"DOCUMENTS"| PY
    MD -->|"DOCUMENTS"| TBL
```

| Layer | Node & Edge Kinds | What impact analysis catches |
| :--- | :--- | :--- |
| **Native Rust core** | `STRUCT`, `ENUM`, `TRAIT`, `FUNCTION`, `METHOD`, `FFI_BINDS` | Which Python stubs and callers break when a Rust function or export changes |
| **PyO3 FFI boundary** | `FFI_BINDS` (`ProvenanceType.FFI_BRIDGE`) | Exact cross-language hops bridging native Rust code to Python call sites |
| **Python & `pg.Table` models** | `PG_TABLE`, `CLASS`, `FUNCTION`, `METHOD`, `QUERIES_TABLE` | Every service, route, and test touching a table schema or helper symbol |
| **Live Markdown docs** | `DOC_SECTION`, `DOCUMENTS` (`ProvenanceType.DOC_LINK`) | Which guides, tutorials, and reference sections need updating after a refactor |

Every edge carries its **source-side `file_path`** in `cg.symbol_edge`, so replacing or deleting a single file cleanly swaps its outgoing edges without rewriting the rest of the graph.

---

## Copy-on-Write multi-workspace overlays

When multiple feature branches or parallel AI agent worktrees operate on the same repository, duplicating a full symbol graph per worktree wastes disk space and sync time.

`pgdorm[codegraph]` solves this with **Copy-on-Write workspace overlays**:

- **`workspace="main"`** holds the base graph (full incremental sync keyed by `file_path` and `content_hash`).
- **Any secondary workspace** (such as `workspace="feature-branch"`) stores **only the delta**:
  - modified or added files (`is_tombstone = False`), and
  - deleted files (`is_tombstone = True`).
- **Untouched files are never copied.** Queries resolve the effective view dynamically by combining workspace overrides with non-overridden `main` rows and excluding tombstones.

---

## 60-second setup

Install the optional extra, point `PGDORM_CODEGRAPH_DSN` at a PostgreSQL database, initialize the disposable `cg` schema, and index your repository:

```bash
pip install "pgdorm[codegraph]"
export PGDORM_CODEGRAPH_DSN="postgresql://localhost:5432/pgd"

# Create the disposable `cg` schema (safe alongside `_pgdorm` migrations)
pgdorm-codegraph init

# Index the current repository into `workspace="main"`
pgdorm-codegraph sync

# Inspect graph counts and trace impact across Rust, Python, tables, and docs
pgdorm-codegraph status
pgdorm-codegraph impact Guest
pgdorm-codegraph affected python/myapp/service.py

# Start the stdio JSON-RPC MCP server for coding agents
pgdorm-codegraph serve --mcp
```

For full subcommand flags and environment details, see the [CLI Reference](../reference/cli.md#pgdorm-codegraph).

### The 7 MCP tools

`pgdorm-codegraph serve --mcp` exposes seven focused, pagination-aware tools over stdio JSON-RPC. Each tool accepts an optional `workspace` argument (default `"main"`) and returns token-lean output capped at line boundaries:

| MCP Tool | Purpose |
| :--- | :--- |
| `pgdorm_cg_explore` | Ranked area overview with key symbols, compact snippets, and local neighborhood (source code prioritized over tests and docs). |
| `pgdorm_cg_node` | Structural member outline for containers (`CLASS`, `STRUCT`, `ENUM`, `TRAIT`, `MODULE`, `PG_TABLE`) or line-numbered source snippet plus direct callers and callees. |
| `pgdorm_cg_search` | Paginated symbol search across Rust, Python, `pg.Table`, and `DOC_SECTION` nodes. |
| `pgdorm_cg_callers` | Paginated incoming callers and cross-layer references for a symbol. |
| `pgdorm_cg_callees` | Paginated outgoing calls, table queries, and bindings for a symbol. |
| `pgdorm_cg_impact` | Recursive blast-radius trace across `CALLS`, `REFERENCES`, `INSTANTIATES`, `EXTENDS`, `IMPLEMENTS`, `FFI_BINDS`, `QUERIES_TABLE`, and `DOCUMENTS`, grouped by Rust files, FFI hops, Python source, tests, and doc sections. |
| `pgdorm_cg_affected` | Maps a list of changed file paths directly to impacted Rust crates, FFI hops, unit and integration tests, and affected Markdown doc sections. |

---

## Live walkthrough: indexing and CoW overlays

The snippets below are pulled verbatim from [`examples/codegraph_on_postgres.py`](../../examples/codegraph_on_postgres.py) and executed directly against live PostgreSQL.

### 1. Bootstrap the disposable `cg` schema

<!-- dorm:code codegraph_on_postgres#bootstrap_codegraph -->
```python title="examples/codegraph_on_postgres.py · bootstrap_codegraph" hl_lines="6"
async def bootstrap_codegraph(pool: pg.Pool) -> None:
    # Create the disposable `cg` schema cleanly alongside application migrations (no ledger edits).
    await init_codegraph(pool, reset=True)
    table_names = sorted(t.__pg_table__ for t in CODEGRAPH_REGISTRY.tables)
    print(f"schema={CODEGRAPH_SCHEMA} tables={len(table_names)}")
    # => schema=cg tables=9
```
<!-- /dorm:code -->

### 2. Index all 4 layers into `workspace="main"`

<!-- dorm:code codegraph_on_postgres#index_main_workspace -->
```python title="examples/codegraph_on_postgres.py · index_main_workspace" hl_lines="23 28"
async def index_main_workspace(pool: pg.Pool, repo_root: Path) -> None:
    # Extract Rust, PyO3 stub, Python `pg.Table`, and Markdown docs into `workspace="main"`.
    extraction = extract_repository(repo_root)
    stats = await sync_extraction(
        pool,
        repo_key=REPO_KEY,
        root_path=str(repo_root),
        workspace="main",
        result=extraction,
    )
    edge_rows = await pool.all(
        pg.select(SymbolEdge)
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
    # => main: upserted=5 unchanged=0 symbols=10 edges=16
    print(
        f"cross-layer: ffi={counts['FFI_BINDS']} "
        f"queries_table={counts['QUERIES_TABLE']} documents={counts['DOCUMENTS']}"
    )
    # => cross-layer: ffi=1 queries_table=1 documents=1
```
<!-- /dorm:code -->

### 3. Apply a Copy-on-Write overlay without copying `main`

Modifying one Python file and deleting one Markdown guide writes only **2 delta rows** (1 upsert + 1 tombstone) while leaving all 3 untouched files inherited from `main`:

<!-- dorm:code codegraph_on_postgres#apply_cow_overlay -->
```python title="examples/codegraph_on_postgres.py · apply_cow_overlay" hl_lines="17"
async def apply_cow_overlay(pool: pg.Pool, repo_root: Path) -> None:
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
async def inspect_workspace_isolation(pool: pg.Pool) -> None:
    # Query `cg.graph_file` in 1 RTT: `main` stays intact, `feature-branch` stores only deltas.
    async with pool.trace() as tr:
        rows = await pool.all(
            pg.select(GraphFile)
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
async def query_table_callers(pool: pg.Pool) -> None:
    # Find every symbol that queries `Guest` or binds to Rust via typed `pgdorm` joins in 1 RTT.
    rows = await pool.all(
        pg.select(SymbolEdge)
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
                (EdgeKindType.FFI_BINDS, EdgeKindType.QUERIES_TABLE)
            )
        )
        .order_by(SymbolEdge.edge_kind_type_id.asc(), SymbolNode.qualified_name.asc())
    )
    for kind_id, source_name, target_key in rows:
        print(f"{EdgeKindType(int(kind_id)).name}: {source_name} -> {target_key}")
        # => FFI_BINDS: compute_score -> py:python.myapp._core.compute_score
        # => QUERIES_TABLE: python.myapp.service.rank_guests -> py:myapp.models.Guest
```
<!-- /dorm:code -->

---

## Schema layout (`cg`)

| Table | Role |
| :--- | :--- |
| `cg.language_type`, `cg.node_kind_type`, `cg.edge_kind_type`, `cg.provenance_type` | `TypeTable` lookup enumerations for languages (`PYTHON`, `RUST`, `MARKDOWN`), 12 node kinds, 10 edge kinds, and 4 provenance tags. |
| `cg.code_repo` | Registered repository keyed by `repo_key`, `root_path`, and `schema_version`. |
| `cg.code_workspace` | Base (`main`) or Copy-on-Write delta overlay workspace per repository. |
| `cg.graph_file` | Indexed file metadata, SHA-256 `content_hash`, `is_tombstone` marker, and `source_text` snapshot. |
| `cg.symbol_node` | Canonical symbol node keyed by `(code_workspace_id, symbol_key)` with line spans and signatures. |
| `cg.symbol_edge` | Directed edge carrying source-side `file_path`, `edge_kind_type_id`, and `provenance_type_id`. |

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← SQL Branch Coverage](sql-branch-coverage.md) | [Testing Your App →](../story/20_testing_your_app.md) |
<!-- /dorm:nav -->
