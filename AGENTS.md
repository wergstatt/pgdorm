# AGENTS.md — `pgdorm` Engineering Principles & Navigation

`pgdorm` pairs a typed Python 3.15+ ORM surface with a compiled Rust core (`pgdorm-ir`, `pgdorm-erd`, `pgdorm-compiler`, `pgdorm-wire`, `pgdorm-py`) targeting PostgreSQL 18+.

```
Python user code (model/, query/, runtime/)
  └─▶ #[derive(FromPyObject)] FFI specs (pgdorm-py, <= 8 args)
        └─▶ AST -> deterministic SQL + ShapeHash + coverage probes (pgdorm-compiler, SqlWriter)
              └─▶ 1-RTT PG v3 binary wire pipeline + O(batch) Arrow COPY (pgdorm-wire)
                    └─▶ Slot/JSON/Arrow hydration back to Python (hydrate.rs)
```

| Area | Scoped Guide | What lives there |
| :--- | :--- | :--- |
| `crates/` | [crates/AGENTS.md](crates/AGENTS.md) | Rust core (`ir`, `erd`, `compiler`, `wire`, `py`), clippy denies, FFI parity, PG wire invariants |
| `python/pgdorm/` | [python/pgdorm/AGENTS.md](python/pgdorm/AGENTS.md) | Layered facades (`_pgdorm` <- `model/` <- `query/` <- `runtime/` <- `migrate/` <- `typing` <- `pgdorm` <- `testing`), Python 3.15+ typing & ergonomics |
| `tests/` | [tests/AGENTS.md](tests/AGENTS.md) | 4-tier 0-mock test pyramid (`unit/`, `integration/`, `docs/`, `typing/`, `architecture/`), Dormitory-first, 100% coverage gates |
| `docs/` & `examples/` | [examples/AGENTS.md](examples/AGENTS.md) | Executable *Elephant Dormitory* tutorials, cookbook recipes, MkDocs site, marketing positioning |
| `tools/` & `bench/` | *(this file)* | `impact.py`, `verify.py`, `sync.py`, `repo_lint.py`, `archmap/`, `docsgen/`, `release.py`, 8-ORM benchmarks |

---

## Core Mindset: The 3-Rung Opinionated Framework Ladder

`pgdorm` sets strong defaults that enforce PostgreSQL best practices without trapping developers. Whenever designing or modifying a feature, walk this ladder in order:

1. **Opinionated Default (99% case):** Zero boilerplate, 1-RTT pipelined execution, constant O(1) SQL shapes (`= ANY($1)`, `UNNEST ... WITH ORDINALITY`), index-enforced joins (`auto_index_fk = True`), strict 1-to-1 `snake_case` naming, `TypeTable` lookups, single-source `pg.Registry`.
2. **Explicit, Typed, Lintable Escape Hatch:** When a legitimate use case departs from the default, provide an explicit, typed, auditable opt-out (e.g. `.allow_seq_scan(reason=...)`, `pg.logical_fk(...)`, `read_only=True`, `pg.public_id(server_managed=False)`, `immutable=True`, `pg.select_expr(...)`, `pg.func(...)`, `pg.cast(...)`, `pg.exclude(...)`). Never silently drop guardrails or force brittle workarounds.
3. **Zero Raw SQL — Extend the Typed AST/IR Instead:** Public raw SQL execution (`query_raw`, `execute_raw`, `pg.sql`, `pg.raw`, `pg.RunSql`) is **strictly forbidden** (AST-enforced). Do not add stringly-typed SQL fragments (`*_sql: str`) to new Python APIs either — model every PG 18/19 construct through typed Python primitives, `pgdorm-ir`, and `pgdorm-compiler` AST builders. If a capability is missing and out of scope, file a GitLab issue.

---

## CodeGraph Navigation & Fast Verification Loop

Prefer **CodeGraph** over blind grep/glob loops to preserve context and find exact call paths:

- **MCP tools** (in main workspace) or **CLI** (`~/.local/bin/codegraph`, works in every workspace):
  - Prefer exact symbol/stem queries: `codegraph query <name>` (FTS5 across Python + Rust), `codegraph node <symbol>`, `codegraph callers <symbol>`, `codegraph impact <symbol>` (avoid broad natural-language `explore` queries, which return noisy multi-file dumps).
  - Note: CodeGraph indexes functions, methods, classes, structs, enums, and variables — **not** Rust struct fields; `rg` a struct field to get its accessor method, then pass the method to `codegraph callers`.
- **PyO3 FFI Boundary Rule:** Static Tree-sitter edges stop at `python/pgdorm/_pgdorm.pyi` <-> `crates/pgdorm-py/src/`. Whenever editing or tracing across the extension boundary, run `codegraph query <stem>` (e.g. `Returning` to catch both `ReturningRef` and `ReturningItem`) OR run `tools/impact.py` (which bridges `_pgdorm.pyi` <-> `crates/pgdorm-py/src/` automatically).
- **Fast Inner Loop (seconds, 0 Docker):**
  - Inspect impacted crates, FFI hops, and exact tests:
    `uv run --no-sync python tools/impact.py` (or `--files ...` / `--symbol ...`)
  - Run the minimal inner loop (affected `cargo test -p <crate>` + impacted unit `pytest` + scoped `ruff` + `repo_lint`):
    `uv run --no-sync python tools/impact.py --run` (add `--integration` for impacted live-PG tests)
- **Rebuild editable Rust extension** (Homebrew `rustup` before `~/.cargo/bin`; always pass `--no-sync` to `uv run` afterward):
  `PATH="/opt/homebrew/opt/rustup/bin:$PATH" uv run --no-sync maturin develop`
- **Sync generated artifacts** (`gen-erds` -> `docsgen sync` -> `tests/README.md` -> `archmap update`):
  `uv run --no-sync python tools/sync.py` (pass `--live` for PG 19 examples/plans/onboarding snapshots).
- **Ruff & `ty` scope:** Run Ruff only on code directories (`python tests examples tools bench`) — bare `ruff format` touches fenced code inside `docs/**/*.md`. Run `ty` with the explicit target list in `.pre-commit-config.yaml`.
- **Full pre-push DAG (32 tasks, run at stack tip / before push):**
  `uv run --no-sync python tools/verify.py --stage pre-push`

---

## Timeless Essence, Budgets & Toolchain Hygiene

- **Timeless domain essence:** Code, modules, tests, schemas, and comments express timeless PG/domain concepts — never conversation history, waves (`wave2`), priorities (`p0`), ticket/MR numbers (`Issue #10`, `bug_33`), or `*_fixes` / `*_bugs` names (AST-enforced). Put history and issue links in commit messages and MR descriptions.
- **Complexity & size budgets (`tools/archmap/budget.toml`):** Cognitive complexity `<= 15` (`complexipy`, 0 exceptions), `<= 8` non-`self`/`cls` parameters (`function_args = 8`). Grandfathered caps only shrink — never pass `--accept-new-debt` without explicit justification. Keep new/refactored files focused (~300–800 LOC).
- **Stacked Conventional Commits (`jj`) & single release MR:** Never auto-merge MRs into `main` (merging into `main` triggers tagged GitLab Releases and PyPI OIDC publishing). Always run `tools/verify.py --stage pre-push` after any `jj rebase` / `jj duplicate` stack before pushing.
- **CI bash hygiene:** Under `set -o pipefail`, never pipe Python/Rich CLI output directly into `grep -q` (buffer first: `out=$(...) && printf '%s\n' "$out" | grep ... >/dev/null`). Never introduce a new PyPI package name without verifying OIDC Pending Publisher registration first.
- **Multi-workspace isolation (`JJ_Git`):** Isolate parallel workers in `/tmp/pgdorm-ws/<ws>` (`jj workspace add --name <ws> -r <rev> /tmp/pgdorm-ws/<ws>`) with dedicated `CARGO_TARGET_DIR` and standard CPython `3.15` (non-`3.15t`) `.venv`. Parallel workers must not edit shared generated/ratchet files (`tools/archmap/{budget.toml,snapshot.json}`, `docs/assets/art/diagrams/*.svg`); run `tools/sync.py --live` once at the stack tip.
- **Proactive issue filing (`wergstatt/pgdorm` via `glab`):** When spotting suspicious behavior or out-of-scope hazards, check `glab issue list --repo wergstatt/pgdorm` for duplicates and file a crisp issue (`glab issue create`) with `file:line` citations and repro steps.
- **`AGENTS.md` governance & worker feedback:** Workers must not edit `AGENTS.md` files during feature/bugfix tasks unless explicitly assigned. Instead, every worker's final handoff includes a 3-bullet **AGENTS.md Friction Check** (stale guidance with `file:line`, missing fast-loop/guardrail shortcut, proposed 1–2 line patch — or *"None — docs matched reality"*). The orchestrator deduplicates high-signal proposals into GitLab issues labeled `agents-md` (`uv run --no-sync python tools/agents_status.py propose ...`) and holds rewrites until reviewed with the user in a `/grill-me` session. View pending proposals anytime via `uv run --no-sync python tools/agents_status.py`.
