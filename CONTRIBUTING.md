# Contributing to `pgdorm`

Thank you for your interest in contributing to `pgdorm`!

## Development Prerequisites

- **Python 3.14+/3.15+** managed via [`uv`](https://docs.astral.sh/uv/) (pure Python built on `psycopg`, `pydantic`, and `typer`; zero build toolchain required)
- **Local PostgreSQL 18/19** (e.g. Homebrew `/opt/homebrew/opt/postgresql@19` for instant ~40–80 ms APFS-cloned `NativePgCluster` test runs) or **Docker** (`warm-docker` / `ephemeral-testcontainers` for PostgreSQL 18/19 and PgBouncer integration tests)
- **Jujutsu (`jj`)** or **Git**

## Local Setup

```bash
uv sync --group dev --group docs
uv run pre-commit install
uv run pre-commit install --hook-type commit-msg
uv run pre-commit install --hook-type pre-push
```

Run selective tests for your diff with `tools/impact.py`, or run the full verification DAG before opening a Merge Request:

```bash
uv run --no-sync python tools/impact.py --run
uv run --no-sync python tools/verify.py --stage pre-push
```

If you change test schemas or query plans, regenerate executable README snapshots with:

```bash
uv run --no-sync pytest --update-readmes
```

## Engineering Principles

See [`AGENTS.md`](AGENTS.md) for architectural invariants, including:
- **Zero raw SQL execution** (all queries, DDL, and migrations use typed ORM primitives).
- **1-RTT & O(1) `pg_stat_statements`** (`= ANY($1)`, `UNNEST(...) WITH ORDINALITY`, single-`Sync` pipelines).
- **100% branch coverage** on `python/pgdorm/` and strict `ty` typing (`--error unused-ignore-comment`).

## Commits, Linear History & Versioning

- We maintain a **linear history** (fast-forward merges on `main`).
- Every commit message must follow **[Conventional Commits](https://www.conventionalcommits.org/)**:
  - `fix:` / `perf:` → **patch** bump (`0.1.0` → `0.1.1`)
  - `feat:` → **minor** bump (`0.1.0` → `0.2.0`)
  - `feat!:` / `fix!:` or `BREAKING CHANGE:` footer → **major** bump (pre-1.0 bumps minor unless promoting to `1.0.0`)
  - `docs:`, `test:`, `ci:`, `chore:`, `refactor:` (without `!`) → no version bump
- **Do not bump `pyproject.toml` or `python/pgdorm/__init__.py` versions in feature/fix PRs.** Submit Conventional Commits (`feat:`, `fix:`, `docs:`, etc.) — maintainers cherry-pick or merge contributor PRs into the next `release/vX.Y.Z` branch with full attribution and run `tools/release.py bump auto` as the final commit before merging to `main`. Merging never publishes; the release tag does (see below).
- Check your commits and implied SemVer bump at any time:
  ```bash
  uv run --no-sync python tools/release.py check-commits
  uv run --no-sync python tools/release.py next-version
  ```

### Parallel Maintenance Releases (Long-Term Branching)

- `main` always tracks the next minor (or major) release.
- Maintenance branches (`release/X.Y`) are created **lazily** when a bugfix needs backporting after newer `feat:` commits have already landed on `main`.
- Fixes land on `main` first, are cherry-picked (`jj duplicate`) onto `release/X.Y`, and tagged `vX.Y.Z`. Because `tools/release.py` resolves the latest reachable `v*` tag on the current branch, patch releases on `release/X.Y` and minor releases on `main` run in parallel cleanly.

## GitLab CI & Review Gate

- **Tier 0 (automatic on every MR)**: Fast lint, `ty` typecheck, unit tests, architecture checks, and docs strict-build run automatically.
- **Tier 1 (maintainer-gated)**: Expensive Docker/PostgreSQL integration jobs sit behind the manual `approve-and-run-integration` gate. After reviewing the diff, a maintainer clicks **Play** to run the full PG 18 / PG 19 / PgBouncer matrix and assigns themselves as reviewer.
- **Merges (`main` / `release/X.Y`)**: Run the verification jobs that have not yet passed on the exact commit, plus the security audit. They never publish, so no version increment is needed.
- **Releases (`vX.Y.Z` tags)**: After the release commit is on `main` (or `release/X.Y`), a maintainer creates the tag on it in GitLab (**Code → Tags → New tag**). `v*` tags are protected, so only Maintainers can publish. The tag runs the preflight checks (branch, version parity, SemVer, and free PyPI version), any missing verification jobs, release wheels, smoke test, Pages deployment, PyPI OIDC publishing, and the GitLab Release.
- External contributors do **not** need signed commits to open issues or Merge Requests.
