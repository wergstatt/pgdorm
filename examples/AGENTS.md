# examples/AGENTS.md — Documentation, Positioning & Elephant Dormitory

This guide applies to `examples/`, `docs/`, and `tools/docsgen/`.

## Marketing Positioning & `README.md`

- **Root `README.md` is strictly human-written:** Never overwrite, expand, or auto-sync `README.md` unless explicitly instructed by the user. `README.md` stays code-block-free, relative-link-free, and competitor-name-free (`tests/docs/test_readme_integrity.py` + `tools/test_docsgen_positioning.py`).
- **Docs as core marketing material:** Showcase `pgdorm`'s features and decisive edges clearly — **do not name competing frameworks** in general narrative, guides, or story pages. Competitor names belong strictly in `docs/benchmarks/` and dedicated assimilation / "coming from other ORMs" guides (verified by `tools/test_docsgen_positioning.py`).

## Executable Elephant Dormitory (`examples/` + `tools/docsgen/`)

- `tools/docsgen/story.py` drives `mkdocs.yml` nav, story tables, and `examples/README.md` with stable `examples/<slug>.py` filenames. When adding examples for a new public subpackage, register it in `examples/_tools.py:ALLOWED_PGDORM_IMPORTS`.
- Put DDL and seeding in `async def setup(pool)` (outside `_WireRecorder`) so wire traces capture only the real query/DML round-trips.
- Include a concise 1-line `# <intent>` comment in every exported Cookbook/Story step function.
- Sync `<!-- dorm:... -->` regions, `docs/urls.txt` (whenever Markdown headings change), and architecture SVGs via `uv run --no-sync python tools/sync.py` (pass `--live` to refresh PG 19 examples/plans/onboarding snapshots). Parallel workers without `docs/urls.txt` ownership must preserve Markdown heading text in `docs/**/*.md` until stack-tip `tools/sync.py` (changing headings trips `tools/test_docsgen_no_wheel.py` heading-hash checks). Chapter hero/table badge strings (`<!-- dorm:hero -->` / `<!-- dorm:chapters -->`) live in `tools/docsgen/story_chapters_{early,late}.py`, and re-introducing a previously retired CLI flag or API name requires updating `tools/docsgen/prose_api_check.py:_REMOVED_FEATURE_PATTERNS`.
- Keep `tools/docsgen/` 100% wheel-free (no `import pgdorm`, enforced by `tools/test_docsgen_no_wheel.py`; `tools/docsgen/prose_sig_check.py` validates call kwargs in `docs/**/*.md` via AST, and `tests/docs/test_readme_integrity.py` checks `README.md`). Never run bare `ruff format` on `docs/**/*.md` — it mutates fenced code blocks and trips `docsgen check`.

## Fast Docs Verification

```bash
PYTHONPATH=tools uv run --no-sync python -m docsgen check
uv run --no-sync --group docs mkdocs build --strict -d site-check
```
