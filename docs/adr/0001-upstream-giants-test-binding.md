# Bind Upstream Giant Test Suites via a 3-Layer Hybrid Lockfile

To prove `pgdorm` against real-world upstream test batteries and multi-revision migration chains without bloating the repository or breaking Jujutsu (`jj`) workflows, we adopt a **3-layer hybrid** combining `[dependency-groups] giants` in `uv.lock`, a declarative `tests/cases/giants.lock.toml` manifest materialized into gitignored `.research/giants/` via `tools/giants.py`, and tiered GitLab CI execution with a weekly scheduled `giants-watch` drift and full-chain replay job.

## Considered Options

- **Git Submodules (Rejected):** `jj 0.47.1` has no native submodule support, treating gitlinks as opaque tree entries that break `jj workspace` and `jj rebase` workflows. Submodules also violate `tools/repo_hygiene.py` (`.gitmodules` is disallowed, upstream trees exceed the 10 MiB working-tree cap and contain disallowed file extensions) and bloat every MR clone on the 400 compute-min/month GitLab Free tier.
- **PyPI / Git-Rev Packages in `uv.lock` Alone (Insufficient):** Empirical wheel audits show `fastapi-users`, `langgraph`, `procrastinate`, and `django` strip their `tests/` suites from PEP 517 wheels (only `sqlalchemy` ships `sqlalchemy.testing.suite`). `uv.lock` is necessary for runtime libraries and `sqlalchemy.testing.suite`, but cannot supply upstream `tests/` or full migration trees on its own.
- **Vendoring Upstream Suites into `tests/cases/` (Rejected):** Committing full Alembic, Django, or pytest trees for multiple upstream projects would exceed the 10 MiB working-tree budget and introduce constant manual sync overhead.

## Consequences

- **Layer 1 (`pyproject.toml` `[dependency-groups] giants`):** Runtime adapter targets (`fastapi-users`, `langgraph`, `procrastinate`, and future giants) are isolated from `dev` and locked in `uv.lock`, mirroring `[dependency-groups] bench`.
- **Layer 2 (`tests/cases/giants.lock.toml` + `tools/giants.py` -> `.research/giants/`):** A small (~2–5 KiB) committed TOML manifest pins each giant's `repo`, `ref`, `commit`, `licence`, `sparse_paths`, and `pytest_targets`. `tools/giants.py sync` performs sparse shallow fetches (`--depth=1 --filter=blob:none`) into `.research/giants/<name>/`, which is already gitignored, invisible to `jj` and `repo_hygiene.py`, and excluded from release sdists.
- **Layer 3 (Tiered CI & `giants-watch`):** MR pipelines run Rung 7 adapter smoke tests, upstream conformance subsets, and curated Milestone migration replays (5–10 revisions) using `.research/giants/` cached by `tests/cases/giants.lock.toml`. A weekly scheduled `giants-watch` job (`allow_failure: true`) runs `tools/giants.py check` for upstream drift and full-chain migration replays on PostgreSQL 18+ without slowing MRs or exhausting Free-tier compute.
