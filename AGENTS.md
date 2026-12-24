# AGENTS.md — `pgdorm` Engineering Principles & Navigation

`pgdorm` pairs a typed Python 3.15+ ORM surface with a compiled Rust core (`pgdorm-ir`, `pgdorm-erd`, `pgdorm-compiler`, `pgdorm-wire`, `pgdorm-py`) targeting PostgreSQL 18+.

```
Python user code (model/, query/, runtime/)
  └─▶ #[derive(FromPyObject)] FFI specs (pgdorm-py, <= 8 args)
        └─▶ AST -> deterministic SQL + ShapeHash + coverage probes (pgdorm-compiler, SqlWriter)
              └─▶ 1-RTT PG v3 binary wire pipeline + native binary PGCOPY (copy_in) & UNNEST (pgdorm-wire)
                    └─▶ Slot/JSON hydration back to Python (hydrate.rs)
```

| Area | Scoped Guide | What lives there |
| :--- | :--- | :--- |
| `crates/` | [crates/AGENTS.md](crates/AGENTS.md) | Rust core (`ir`, `erd`, `compiler`, `wire`, `py`), clippy denies, FFI parity, PG wire invariants |
| `python/pgdorm/` | [python/pgdorm/AGENTS.md](python/pgdorm/AGENTS.md) | Layered facades (`_pgdorm` <- `model/` <- `query/` <- `runtime/` <- `migrate/` <- `typing` <- `pgdorm` <- `testing` <- `codegraph/`), Python 3.15+ typing & ergonomics |
| `tests/` | [tests/AGENTS.md](tests/AGENTS.md) | 4-tier 0-mock test pyramid (`unit/`, `integration/`, `docs/`, `typing/`, `architecture/`), Dormitory-first, 100% coverage gates |
| `docs/` & `examples/` | [examples/AGENTS.md](examples/AGENTS.md) | Executable *Elephant Dormitory* tutorials, cookbook recipes, MkDocs site, marketing positioning |
| `tools/` & `bench/` | *(this file)* | `impact.py`, `verify.py`, `sync.py`, `repo_lint.py`, `archmap/`, `docsgen/`, `release.py`, 5-ORM benchmarks |

---

## Core Mindset: The 3-Rung Opinionated Framework Ladder

`pgdorm` sets strong defaults that enforce PostgreSQL best practices without trapping developers. Whenever designing or modifying a feature, walk this ladder in order:

1. **Opinionated Default (99% case):** Zero boilerplate, 1-RTT pipelined execution, constant O(1) SQL shapes (`= ANY($1)`, `UNNEST ... WITH ORDINALITY`), index-enforced joins (`FkOptions(auto_index=True)`), strict 1-to-1 `snake_case` naming, `TypeTable` lookups, single-source `pgd.Registry`.
2. **Explicit, Typed, Lintable Escape Hatch:** When a legitimate use case departs from the default, provide an explicit, typed, auditable opt-out (e.g. `.allow_seq_scan(reason=...)`, `pgd.logical_fk(...)`, `read_only=True`, `pgd.public_id(server_managed=False)`, `immutable=True`, `pgd.select_expr(...)`, `pgd.func(...)`, `pgd.cast(...)`, `pgd.exclude(...)`). Never silently drop guardrails or force brittle workarounds.
3. **Zero Raw SQL — Extend the Typed AST/IR Instead:** Public raw SQL execution (`query_raw`, `execute_raw`, `pgd.sql`, `pgd.raw`, `pgd.RunSql`) is **strictly forbidden** (AST-enforced). Do not add stringly-typed SQL fragments (`*_sql: str`) to new Python APIs either — model every PG 18/19 construct through typed Python primitives, `pgdorm-ir`, and `pgdorm-compiler` AST builders. If a capability is missing and out of scope, file a GitLab issue.

---

## CodeGraph Navigation & Fast Verification Loop

Use **`pgdorm[codegraph]`** (`pgdorm-codegraph` MCP server on PostgreSQL `pgd.cg`) as your default navigation reflex. Every MCP/CLI read **auto-syncs dirty files transparently** (zero manual `sync` needed), returns code before tests/docs, and prints a `[cg: <ws> | fresh]` header.

- **3-Moment CodeGraph Reflex Playbook:**
  1. **Orient** (unfamiliar module, feature, or cross-layer concept): call `pgdorm_cg_explore(query)` for ranked code-first hits + verbatim snippets + code callers (pass `include_docs=True`/`include_tests=True` only when needed), or `pgdorm_cg_node("path/to/file.py")` to get a ~25-line structural outline with complexity and caller counts before reading a 450-line file.
  2. **Pre-Edit** (before renaming, changing a signature, or crossing Rust ↔ PyO3 ↔ Python): call `pgdorm_cg_callers(symbol, scope="code", show_snippets=True)` for deduplicated code callers with inline call-site snippets, `pgdorm_cg_impact(symbol)` for blast radius, or `pgdorm_cg_trace(source, target)` for the shortest cross-layer path.
  3. **Post-Edit** (before choosing tests or committing): call `pgdorm_cg_affected()` with **zero arguments** — it auto-diffs `.jj`/`.git` hunks, auto-syncs, and returns changed symbols, unreferenced private helpers, impacted crates/FFI/tests/docs, and exact inner-loop commands.
- **When to use `grep` / `read_file` instead:** Literal error strings, config files (`TOML`/`YAML`/`JSON`), or reading exact line ranges of a file CodeGraph already pinpointed.
- **Worktrees & CLI parity:** Pass `project_path="/tmp/pgdorm-ws/<ws>"` to any MCP tool inside an isolated workspace; CLI mirrors every tool (`uv run --no-sync pgdorm-codegraph explore|node|callers|affected|schema|audit|viz|stats ...`; `--no-sync` skips auto-sync).
- **Fast Inner Loop (seconds, 0 Docker):**
  - Inspect impacted crates, FFI hops, and exact tests (auto-probes local `pgd` with line-span diff precision and silent offline fallback):
    `uv run --no-sync python tools/impact.py` (or `--files ...` / `--symbol ...`)
  - Run the minimal inner loop (affected `cargo test -p <crate>` + impacted unit `pytest` + scoped `ruff` + `repo_lint`):
    `uv run --no-sync python tools/impact.py --run` (add `--integration` for impacted live-PG tests)
  - Fast guardrail shortcuts: `pytest tests/architecture/test_{layers,archmap,typing_invariants,runtime_parity}.py`, `tools/rust_cov_check.py --json-path <llvm.json> --diff-base <rev>`, and `griffe check pgdorm -s python -a <prev_tag>`.
- **Rebuild editable Rust extension** (Homebrew `rustup` before `~/.cargo/bin`; always pass `--no-sync` to `uv run` afterward; in `/tmp/pgdorm-ws/<ws>`, build with `maturin build --locked --out dist` + unpack `.so` or refresh via `tools/ws.py seed --target /tmp/pgdorm-ws/<ws>`):
  `PATH="/opt/homebrew/opt/rustup/bin:$PATH" uv run --no-sync maturin develop`
  Never prefix `PATH="/opt/homebrew/opt/rustup/bin:$PATH"` onto `pytest` or `tools/verify.py` (host `cargo` in `pytest`'s `PATH` triggers `hermetic.py` inside `test_archmap.py`; `verify.py` injects Rust `PATH` only for Rust tasks).
- **Sync generated artifacts** (`gen-erds` -> `archmap update` -> `docsgen sync` -> `tests/README.md`):
  `uv run --no-sync python tools/sync.py` (pass `--live` for PG 19 examples/plans/onboarding snapshots). When `archmap update` renders a new `arch-<pkg>.svg`, add its `<details>` link in `docs/backstage/architecture.md`.
- **Ruff, `ty` & VCS hygiene:** Always pass `jj --no-pager`. Run Ruff only on code directories (`python tests examples tools bench`) — bare `ruff format` touches fenced code inside `docs/**/*.md`. Run `ty` with the explicit target list in `.pre-commit-config.yaml` (in `/tmp/pgdorm-ws/*`, pass `--python /Users/jawerg/wergstatt/pgdorm/.venv/bin/python`).
- **Full pre-push DAG (34 tasks, supports comma-separated `--only a,b`, run at stack tip / before push):**
  `uv run --no-sync python tools/verify.py --stage pre-push`

---

## Timeless Essence, Budgets & Toolchain Hygiene

- **Timeless domain essence:** Code, modules, tests, schemas, and comments express timeless PG/domain concepts — never conversation history, waves (`wave2`), priorities (`p0`), ticket/MR numbers (`Issue #10`, `bug_33`), or `*_fixes` / `*_bugs` names (AST-enforced). Put history and issue links in commit messages and MR descriptions.
- **Complexity & size budgets (`tools/archmap/budget.toml` & `tools/repo_hygiene.py`):** Cognitive complexity `<= 15` (`complexipy`, 0 exceptions), `<= 8` non-`self`/`cls` parameters (`function_args = 8`, 0 grandfathered exceptions; group knobs into frozen option dataclasses like `TxOptions`/`ExplainOptions`/`StageOptions`/`FkOptions`/`SqlCoverageConfig`), enforced `<= 450`-line source ceiling on `python/` and `crates/` (with shrinking grandfather caps in `tools/repo_hygiene.py`), and `<= 800` lines / `<= 46,080` bytes repo-wide. Grandfathered caps only shrink — never pass `--accept-new-debt` without explicit justification.
- **Container-scoped subprocess hermeticity (`tools/repo_lint_subproc.py` + `tests/test_support/hermetic.py`):** Bare `trixie-slim` CI containers lack `git`, `jj`, `dot`, `tred`, `cargo`, and `glab`. Unit/integration tests must never spawn unallowlisted host CLIs (use `sys.executable` / `#!{sys.executable}` shims in `tmp_path/bin`).
- **Stacked Conventional Commits (`jj`) & single release MR:** Never auto-merge MRs into `main` (merging into `main` triggers tagged GitLab Releases and PyPI OIDC publishing). Always run `tools/verify.py --stage pre-push` after any `jj --no-pager rebase` / `jj --no-pager duplicate` stack before pushing.
- **CI bash hygiene:** Under `set -o pipefail`, never pipe Python/Rich CLI output directly into `grep -q` (buffer first: `out=$(...) && printf '%s\n' "$out" | grep ... >/dev/null`). Never introduce a new PyPI package name without verifying OIDC Pending Publisher registration first.
- **Multi-workspace isolation (`JJ_Git`):** Isolate parallel workers with `uv run --no-sync python tools/ws.py add <ws> -r <rev>` (creates `/tmp/pgdorm-ws/<ws>`, seeds `_pgdorm*.so`, and cleans up `cg` overlays via `tools/ws.py clean <ws>`) with dedicated `CARGO_TARGET_DIR=/tmp/pgdorm-ws/<ws>/target` and standard CPython `3.15` (non-`3.15t`) `.venv`. Parallel workers must not edit shared generated/ratchet files (`tools/archmap/{budget.toml,snapshot.json}`, `docs/assets/art/diagrams/*.svg`, `docs/urls.txt`, `tests/README.md`); run `tools/sync.py --live` once at the stack tip.
- **Proactive issue filing (`wergstatt/pgdorm` via `glab`):** When spotting suspicious behavior or out-of-scope hazards, check `glab issue list --repo wergstatt/pgdorm` for duplicates and file a crisp issue (`glab issue create`) with `file:line` citations and repro steps.
- **`AGENTS.md` & CodeGraph friction feedback:** Workers must not edit `AGENTS.md` files during feature/bugfix tasks unless explicitly assigned. Instead, every worker's final handoff includes a 3-bullet **AGENTS.md & CodeGraph Friction Check** (stale guidance with `file:line`, any CodeGraph miss/latency friction — inspect aggregate hit rates via `pgdorm-codegraph stats` — and a proposed 1–2 line patch, or *"None — docs and CodeGraph matched reality"*). The orchestrator deduplicates high-signal proposals into GitLab issues labeled `agents-md` (`uv run --no-sync python tools/agents_status.py propose ...`) and holds rewrites until reviewed with the user in a `/grill-me` session. View pending proposals anytime via `uv run --no-sync python tools/agents_status.py`.
