## Summary

<!-- Briefly describe what this MR changes and why. -->

## Type of Change

- [ ] `fix:` Bug fix (patch)
- [ ] `feat:` New feature (minor)
- [ ] `!` / `BREAKING CHANGE:` Breaking change
- [ ] `refactor:` / `perf:` / `docs:` / `ci:` / `chore:`

## Pre-Review Checklist

- [ ] Commits follow Conventional Commits (`uv run --no-sync python tools/release.py check-commits`)
- [ ] For feature/fix MRs: `pyproject.toml` / `python/pgdorm/__init__.py` versions were **not** bumped (maintainers bump versions on `release/vX.Y.Z` branches)
- [ ] `uv run --no-sync pre-commit run --all-files` passes locally
- [ ] No raw SQL execution APIs added; architectural tests pass
- [ ] Generated docs/ERDs/architecture maps synced (`uv run --no-sync python tools/sync.py`) if applicable

<!-- Maintainer note: after inspecting the diff, click Play on `approve-and-run-integration` and assign yourself as reviewer. -->
