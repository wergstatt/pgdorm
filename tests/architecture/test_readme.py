import tomllib
from pathlib import Path

import pytest

from pgdorm.testing import write_or_check_readme
from tests.architecture._common import REPO_ROOT, TESTS_ROOT, collect_tests_graph, module_name


def _render_tests_readme(tests_internal: dict[str, list[str]]) -> str:
    config = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    n_contracts = len(config["tool"]["importlinter"]["contracts"])
    tiers = (
        (
            "unit",
            "tests/unit/",
            "unit",
            "Fast pure-Python unit tests (0 Docker, 100% pure-layer gate)",
        ),
        (
            "integration",
            "tests/integration/",
            "integration",
            "Granular live PostgreSQL 18/19 & PgBouncer suites (shared Dormitory + micro-schemas)",
        ),
        (
            "docs",
            "tests/docs/",
            "docs",
            "Executable Elephant Dormitory examples (`# =>` + wire SQL) & `docsgen` checks",
        ),
        (
            "compat",
            "tests/compat/",
            "unit",
            "Release snapshots stay loadable & diffable; `tools/compat.py` reuses `tests/docs/`",
        ),
        (
            "cases",
            "tests/cases/",
            "cases",
            "Real upstream applications: adoption ladders, migration replays and ported data "
            "paths graded by upstream SQL",
        ),
        (
            "typing",
            "tests/typing/",
            "typing",
            "Positive `assert_type` reveals & dual-checker compile-fail tests (`ty` + `mypy`)",
        ),
        (
            "architecture",
            "tests/architecture/",
            "architecture",
            "import-linter contracts, size & complexity ratchet, fresh architecture maps, "
            "and AST invariants",
        ),
        (
            "test_support",
            "tests/test_support/",
            "—",
            "Root `conftest.py`, shared Elephant Dormitory re-exports, "
            "seed factories & 3-tier DB fixtures",
        ),
    )

    # Group modules by directory so `test_support/__init__.py` stays in `test_support/`.
    by_dir: dict[Path, list[tuple[str, str]]] = {}
    for p in sorted(TESTS_ROOT.rglob("*.py")):
        rel_dir = p.parent.relative_to(TESTS_ROOT)
        mod = module_name(p, TESTS_ROOT, "tests")
        by_dir.setdefault(rel_dir, []).append((p.stem, mod))

    tier_scopes: dict[str, list[Path]] = {key: [] for key, _, _, _ in tiers}
    for rel_dir in sorted(by_dir):
        if rel_dir == Path(".") or rel_dir.parts[0] == "test_support":
            tier_scopes["test_support"].append(rel_dir)
        else:
            tier_scopes[rel_dir.parts[0]].append(rel_dir)

    lines = [
        "# `pgdorm` Test Suite",
        "",
        "A 4-tier test pyramid with zero mocking. User-facing executable tutorials live in "
        "[The Elephant Dormitory](../docs/index.md) (`examples/` + `docs/`); the package "
        "architecture (import layers, coupling, size & complexity budget, hotspots) is mapped on "
        "[Architecture Map & Code Health](../docs/backstage/architecture.md).",
        "",
        "## Codebase Footprint",
        "",
        "![Codebase SLOC breakdown](../docs/assets/art/diagrams/codebase_loc.svg)",
        "",
        "*Non-blank, non-comment SLOC across the repository. Rust crates are split into "
        "production code (`crates/*/src/`) vs. tests (`crates/*/tests/` and inline "
        "`#[cfg(test)]` blocks). Refresh with `uv run --no-sync python tools/archmap loc-chart`.*",
        "",
        "## Test Pyramid",
        "",
        "| Tier | Marker | Scopes | Modules | Purpose |",
        "| :--- | :--- | :---: | :---: | :--- |",
    ]
    for tier_key, path_label, marker, desc in tiers:
        scopes = tier_scopes[tier_key]
        mod_count = sum(len(by_dir[s]) for s in scopes)
        link = f"[`{path_label}`](./{tier_key}/)"
        lines.append(f"| {link} | `{marker}` | {len(scopes)} | {mod_count} | {desc} |")

    lines.extend(
        [
            "",
            "## Enforced Invariants",
            "",
            "| Invariant | Enforced by |",
            "| :--- | :--- |",
            "| Import layering, facade-only cross-package imports, no sibling cycles "
            f"({n_contracts} contracts in `pyproject.toml`) | `lint-imports` via "
            "[`test_archmap.py`](./architecture/test_archmap.py) |",
            "| File-size and cognitive-complexity ratchet (`tools/archmap/budget.toml`) | "
            "[`test_archmap.py`](./architecture/test_archmap.py) |",
            "| Architecture diagrams and `tools/archmap/snapshot.json` match the live code | "
            "[`test_archmap.py`](./architecture/test_archmap.py) |",
            "| `_`-prefixed private modules, no import of an enclosing package facade, "
            "no `if TYPE_CHECKING:` | [`test_layers.py`](./architecture/test_layers.py) |",
            "| Tests import only public facades and form a strict tree "
            "(siblings, ancestors, or `tests.test_support`) | "
            "[`test_layers.py`](./architecture/test_layers.py) |",
            "| Zero mocking, zero raw SQL, frozen/kw-only/slotted dataclasses, FFI arity & "
            "executor/CLI boundaries | [`test_invariants.py`](./architecture/test_invariants.py) |",
            "| Zero-`Any`/dead-stub `.pyi`, typing-boundary comments & facade `__all__` hygiene | "
            "[`test_typing_invariants.py`](./architecture/test_typing_invariants.py) |",
            "| Native PEP 649 (no `from __future__ import annotations`) & CI/hook typecheck "
            "parity | [`test_ci_parity.py`](./architecture/test_ci_parity.py) |",
            "",
            "## Test Suite Inventory",
            "",
        ]
    )
    for tier_key, path_label, _, _ in tiers:
        scopes = tier_scopes[tier_key]
        mod_count = sum(len(by_dir[s]) for s in scopes)
        scope_word = "scope" if len(scopes) == 1 else "scopes"
        mod_word = "module" if mod_count == 1 else "modules"
        lines.extend(
            [
                "<details>",
                f"<summary><strong><code>{path_label}</code></strong> — "
                f"{len(scopes)} {scope_word} · {mod_count} {mod_word}</summary>",
                "",
                "| Scope | Modules | Shared helpers |",
                "| :--- | :--- | :--- |",
            ]
        )
        for rel_dir in scopes:
            entries = by_dir[rel_dir]
            if rel_dir == Path("."):
                scope_cell = "[`tests/` (root)](./)"
                scope_pkg = "tests"
            else:
                posix = rel_dir.as_posix()
                short = posix.removeprefix(f"{tier_key}/") if posix != tier_key else path_label
                if not short.endswith("/"):
                    short += "/"
                scope_cell = f"[`{short}`](./{posix}/)"
                scope_pkg = "tests." + ".".join(rel_dir.parts)

            mod_cell = ", ".join(f"`{stem}`" for stem, _ in entries)
            helper_deps: set[str] = set()
            for _, mod in entries:
                for dep in tests_internal.get(mod, ()):
                    if not dep.startswith(f"{scope_pkg}."):
                        helper_deps.add(dep.removeprefix("tests."))
            helpers_cell = ", ".join(f"`{d}`" for d in sorted(helper_deps)) if helper_deps else "—"
            lines.append(f"| {scope_cell} | {mod_cell} | {helpers_cell} |")
        lines.extend(["", "</details>", ""])

    lines.extend(
        [
            f"> Verified automatically by `pytest --check-readmes` ({len(tests_internal)} test "
            f"modules across {len(by_dir)} scopes checked; 0 cross-branch edges). "
            "Regenerate with `uv run --no-sync pytest --update-readmes`.",
            "",
        ]
    )
    return "\n".join(lines)


def test_architecture_readme_up_to_date(request: pytest.FixtureRequest) -> None:
    tests_internal, _ = collect_tests_graph()
    readme = _render_tests_readme(tests_internal)
    write_or_check_readme(
        TESTS_ROOT / "README.md",
        readme,
        update=bool(request.config.getoption("--update-readmes")),
        check=bool(request.config.getoption("--check-readmes")),
    )
