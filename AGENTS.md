# AGENTS.md — `pgdorm` Engineering Principles & Navigation

`pgdorm` is a 100% pure-Python 3.14+/3.15+ typed ORM targeting PostgreSQL 18+, built on three Python ecosystem pillars — **`psycopg>=3.3.10`** (`libpq` / optional `pgdorm[binary]` Cython `pq: binary`; pure `psycopg` + system `libpq` on free-threaded `3.15t`), **`pydantic>=2.14.2`** (`pydantic-core` JSON/DTO engine while keeping `pgd.Table` as lightweight `__slots__`), and lazy-loaded **`typer>=0.29.1`** CLIs (`no-typer-rich-outside-cli`).

```
Python user code (model/, query/, runtime/)
  └─▶ TableInfo (__pg_meta__) + TableIrSpec + ExprNode.children()/map_children() & O(1) dispatch
        └─▶ Deterministic SQL (_sql_fmt.py + PEP 750 t"..." templates, 0 S608) + ShapeHash + SQL AST coverage probes + JsonMode.SERVER decorrelated CTEs
              └─▶ 1-RTT autocommit=True conn.pipeline() over psycopg/libpq + binary COPY & UNNEST
                    └─▶ Pre-bound __slots__ / Pydantic BaseModel / UTF-8 JSON hydration
```

| Area | Scoped Guide | What lives there |
| :--- | :--- | :--- |
| `python/pgdorm/` | [python/pgdorm/AGENTS.md](python/pgdorm/AGENTS.md) | 9-layer pure-Python package spine (`codegraph` > `testing` > `typing` > `migrate` > `runtime` > `query` > `model` > `enums` > `_compat`), ecosystem pillars, PEP 750 SQL templates, Four-Wall typing |
| `tests/` | [tests/AGENTS.md](tests/AGENTS.md) | 4-tier 0-mock test pyramid (`unit/`, `integration/`, `docs/`, `typing/`, `architecture/`), `NativePgCluster`, 3 live-PG Hypothesis oracles, 100% Python + SQL AST branch coverage |
| `docs/` & `examples/` | [examples/AGENTS.md](examples/AGENTS.md) | Executable *Elephant Dormitory* tutorials, cookbook recipes, MkDocs site, marketing positioning |
| `tools/` & `bench/` | *(this file)* | `impact.py`, `verify.py`, `sync.py`, `profile_bench.py`, `repo_lint.py`, `repo_hygiene.py`, `archmap/`, `docsgen/`, `release.py`, 7-ORM benchmarks |

Internal PostgreSQL metadata schemas are **`_pgdm`** (migrations ledger) and **`_pgdc`** (CodeGraph).

---

## Core Mindset: The 3-Rung Opinionated Framework Ladder

`pgdorm` sets strong defaults that enforce PostgreSQL best practices without trapping developers. Whenever designing or modifying a feature, walk this ladder in order:

1. **Opinionated Default (99% case):** Zero boilerplate, 1-RTT `autocommit=True` `conn.pipeline()` execution, `JsonMode.SERVER` decorrelated CTE JSON aggregation, constant O(1) SQL shapes (`= ANY($1)`, `UNNEST ... WITH ORDINALITY`), index-enforced joins (`FkOptions(auto_index=True)`), strict 1-to-1 `snake_case` naming, `TypeTable` lookups, and single-source `pgd.Registry`.
2. **Explicit, Typed, Lintable Escape Hatch:** When a legitimate use case departs from the default, provide an explicit, typed, auditable opt-out (e.g. `.allow_seq_scan(reason=...)`, `pgd.logical_fk(...)`, `read_only=True`, `pgd.public_id(server_managed=False)`, `immutable=True`, `pgd.select_expr(...)`, `pgd.func(...)`, `pgd.cast(...)`, `pgd.Exclude(...)`, `mode=pgd.enums.JsonMode.CLIENT`). Never silently drop guardrails or force brittle workarounds.
3. **Zero Raw SQL — Extend the Typed AST/IR Instead:** Public raw SQL execution (`query_raw`, `execute_raw`, `pgd.sql`, `pgd.raw`, `pgd.RunSql`) is **strictly forbidden** (AST-enforced). Do not add stringly-typed SQL fragments (`*_sql: str`) to new Python APIs either — model every PostgreSQL 18/19 construct through typed Python primitives, `pgdorm.model` (`TableInfo` / `TableIrSpec` / `ExprNode`), and `pgdorm.query._compile` (`_sql_fmt.py` combinators + PEP 750 `t"..."` templates). If a capability is missing and out of scope, file a GitLab issue.

---

## CodeGraph Navigation & Fast Verification Loop

Use **`pgdorm-codegraph`** (built into `pgdorm`; MCP server and CLI backed by PostgreSQL `_pgdc`) as your default navigation reflex. Every MCP/CLI read **auto-syncs dirty files transparently** (zero manual `sync` needed), returns code before tests/docs, and prints a `[cg: <ws> | fresh]` header.

- **3-Moment CodeGraph Reflex Playbook:**
  1. **Orient** (unfamiliar module, feature, or cross-layer concept): call `pgdorm_cg_explore(query)` for ranked code-first hits + verbatim snippets + code callers (pass `include_docs=True`/`include_tests=True` only when needed), or `pgdorm_cg_node("path/to/file.py")` to get a ~25-line structural outline with complexity and caller counts before reading a large file.
  2. **Pre-Edit** (before renaming, changing a signature, or crossing package layers): call `pgdorm_cg_callers(symbol, scope="code", show_snippets=True)` for deduplicated code callers with inline call-site snippets, `pgdorm_cg_impact(symbol)` for blast radius, or `pgdorm_cg_trace(source, target)` for the shortest cross-layer path.
  3. **Post-Edit** (before choosing tests or committing): call `pgdorm_cg_affected()` with **zero arguments** — it auto-diffs `.jj`/`.git` hunks, auto-syncs, and returns changed symbols, unreferenced private helpers, impacted modules/tests/docs, and exact inner-loop commands.
- **When to use `grep` / `read_file` instead:** Literal error strings, config files (`TOML`/`YAML`/`JSON`), or reading exact line ranges of a file CodeGraph already pinpointed.
- **Worktrees & CLI parity:** On macOS, pass the realpath `project_path="/private/tmp/pgdorm-ws/<ws>"` (`os.path.realpath`) to any MCP tool inside an isolated workspace; CLI mirrors every tool (`uv run --no-sync pgdorm-codegraph explore|node|callers|affected|test|schema|audit|viz|stats ...`; `--no-sync` skips auto-sync).
- **Fast Inner Loop (seconds, 0 Docker):**
  - Selective test execution from current diff (note `jj` tracks `main@origin`):
    `uv run --no-sync pgdorm-codegraph test --from main@origin` (add `--tier unit|integration|docs|all`, `--dry-run`, or `--stack`)
  - Inspect impacted modules and exact tests via `tools/impact.py` (auto-probes local `_pgdc` with line-span diff precision and silent offline fallback):
    `uv run --no-sync python tools/impact.py` (or `--files ...` / `--symbol ...`; `--run` runs impacted unit tests + scoped `ruff` + `repo_lint`; add `--integration` for live-PG tests)
  - Fast guardrail shortcuts: `uv run --no-sync pytest tests/architecture/test_{layers,archmap,typing_invariants,runtime_parity}.py --snapshot-warn-unused` and `uv run --no-sync griffe check pgdorm -s python -a <prev_tag>`.
- **Tachyon 5 kHz benchmark profiling** (run after large runtime, compiler, or codec changes to spot regressions and remaining hotspots; auto-uses Linux native or Docker `CAP_SYS_PTRACE` on macOS with zero `sudo`):
  `uv run --no-sync python tools/profile_bench.py` (or pass scenario names like `bulk_insert copy_ingest` to iterate on a subset; prints per-scenario + global `pgdorm` leaf/inclusive hotspots directly to stdout).
- **Sync generated artifacts** (`gen-erds` -> `archmap update` -> `docsgen sync` -> `tests/README.md`):
  `uv run --no-sync python tools/sync.py` (pass `--live` for PG 19 examples/plans/onboarding snapshots). When `archmap update` renders a new `arch-<pkg>.svg`, add its `<details>` link in `docs/backstage/architecture.md`.
- **Ruff, type checkers & VCS hygiene:** Always pass `jj --no-pager`. Run Ruff only on code directories (`python tests examples tools bench`) — bare `ruff format` touches fenced code inside `docs/**/*.md`. Run `ty check --error unused-ignore-comment` on the explicit target list in `.pre-commit-config.yaml` (and `basedpyright` / `mypy --strict` on `examples tests/typing/test_pyright_surface.py`). In isolated worktrees, include `examples/` in `PYTHONPATH` and pass `--python <venv-py>` to `ty`, `--pythonpath <venv-py>` to `basedpyright`, and `--python-executable <venv-py>` to `mypy`.
- **Full pre-push DAG (27 tasks, supports comma-separated `--only a,b`, run at stack tip / before push):**
  `uv run --no-sync python tools/verify.py --stage pre-push`

---

## Timeless Essence, Budgets & Toolchain Hygiene

- **Timeless domain essence:** Code, modules, tests, schemas, and comments express timeless PostgreSQL/domain concepts — never conversation history, waves, priorities, ticket/MR numbers, or `*_fixes` / `*_bugs` names (AST-enforced). Put history and issue links in commit messages and MR descriptions.
- **Complexity, size & Four-Wall typing budgets (`tools/archmap/budget.toml`, `tools/repo_hygiene.py`, `tools/repo_lint.py`):**
  - **File size:** Unified `<= 800`-LOC and `<= 46,080`-byte ceiling on `.py` source/test files (`examples/` exempt).
  - **Complexity & signatures:** Cognitive complexity `<= 15` (`complexipy`, 0 exceptions); `<= 8` non-`self`/`cls` parameters (`function_args = 8`, narrow `@*.command()` / `@*.callback()` Typer CLI exemption; group knobs into frozen option dataclasses like `TxOptions`, `ExplainOptions`, `StageOptions`, `FkOptions`, `SqlCoverageConfig`).
  - **3-Level / Four-Wall Typing Incentives:**
    - `getattr_calls <= 95` (shrinking ratchet; forbid `getattr` on `__pg_*` dunders, private attrs, or `or`-chains — use `TableInfo`, frozen dataclasses, or Protocols).
    - `typing_any <= 18` (every `Any` in `python/pgdorm/` requires `# typing-boundary: <reason>`).
    - `typing_casts <= 16` with non-punitive floor `>= 12` (every `cast(...)` requires `# typing-boundary: <reason>`; never force unsafe workarounds just to zero out legitimate boundary casts).
    - `ty_ignores <= 5` (`typing-boundary-ty-ignore` LIVE — every `# ty: ignore[rule]` in `python/pgdorm/` needs `# typing-boundary: <reason>`; bare `# ty: ignore` and `# type: ignore` are forbidden repo-wide; `0` ignores in `tools/`).
    - `getattr-never-return`: unconditional-raising `__getattr__` must be annotated `__getattr__(self, name: Never) -> Never`.
    - Pure-AST `typing_public_objects <= 209` (ratcheted cap on non-exempt public-API `object` annotations).
  - Ratchets only tighten — never pass `--accept-new-debt` without explicit justification.
- **Container-scoped subprocess hermeticity (`tools/repo_lint_subproc.py` + `tests/test_support/hermetic.py`):** Bare `trixie-slim` CI containers lack `git`, `jj`, `dot`, `tred`, and `glab`. Unit/integration tests must never spawn unallowlisted host CLIs (use `sys.executable` / `#!{sys.executable}` shims in `tmp_path/bin`).
- **Stacked Conventional Commits (`jj`) & single release MR:** Never auto-merge MRs into `main` (merging into `main` triggers tagged GitLab Releases and PyPI OIDC publishing). Always run `tools/verify.py --stage pre-push` after any `jj --no-pager rebase` / `jj --no-pager duplicate` stack before pushing. Never touch host PostgreSQL on `localhost:5432`.
- **CI bash hygiene:** Under `set -o pipefail`, never pipe Python/Rich CLI output directly into `grep -q` (buffer first: `out=$(...) && printf '%s\n' "$out" | grep ... >/dev/null`). Never introduce a new PyPI package name without verifying OIDC Pending Publisher registration first.
- **Multi-workspace isolation (`JJ_Git`) & free-threaded `3.15t`:** Isolate parallel workers with `uv run --no-sync python tools/ws.py add <ws> -r <rev>` (creates `/private/tmp/pgdorm-ws/<ws>` on macOS via `os.path.realpath`, syncs `_pgdc` overlay, and cleans up via `tools/ws.py clean <ws>`). On macOS free-threaded `3.15t` runs (pure `psycopg` + system `libpq`), invoke `python -m pytest` with `DYLD_FALLBACK_LIBRARY_PATH` pointing at the Homebrew `libpq` directory. Parallel workers must not edit shared generated/ratchet files (`tools/archmap/{budget.toml,snapshot.json}`, `docs/assets/art/diagrams/*.svg`, `docs/urls.txt`, `tests/README.md`); run `tools/sync.py --live` once at the stack tip.
- **Proactive issue filing (`wergstatt/pgdorm` via `glab`):** When spotting suspicious behavior or out-of-scope hazards, check `glab issue list --repo wergstatt/pgdorm` for duplicates and file a crisp issue (`glab issue create`) with `file:line` citations and repro steps.
- **`AGENTS.md` & CodeGraph friction feedback:** Workers must not edit `AGENTS.md` files during feature/bugfix tasks unless explicitly assigned. Instead, every worker's final handoff includes a 3-bullet **AGENTS.md & CodeGraph Friction Check** (stale guidance with `file:line`, any CodeGraph miss/latency friction — inspect aggregate hit rates via `pgdorm-codegraph stats` — and a proposed 1–2 line patch, or *"None — docs and CodeGraph matched reality"*). The orchestrator deduplicates high-signal proposals into GitLab issues labeled `agents-md` (`uv run --no-sync python tools/agents_status.py propose ...`) and holds rewrites until reviewed with the user in a `/grill-me` session. View pending proposals anytime via `uv run --no-sync python tools/agents_status.py`.
