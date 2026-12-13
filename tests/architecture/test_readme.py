import tomllib
from pathlib import Path

import pytest

from tests.architecture._common import REPO_ROOT, TESTS_ROOT, collect_tests_graph, module_name
from tests.test_support import write_or_check_readme


def _render_tests_readme(tests_internal: dict[str, list[str]]) -> str:
    config = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    n_contracts = len(config["tool"]["importlinter"]["contracts"])
    tiers = (
        (
            "unit",
            "tests/unit/",
            "unit",
            "no",
            "Pure logic: SQL compilation, schema rules, migration planning",
        ),
        (
            "integration",
            "tests/integration/",
            "integration",
            "yes",
            "Every feature against live PostgreSQL 18/19, directly and behind PgBouncer, "
            "with 1-RTT, `EXPLAIN`, and SQL AST branch coverage proofs",
        ),
        (
            "docs",
            "tests/docs/",
            "docs",
            "yes",
            "Every tutorial runs and prints exactly what the docs claim, live `__wire__/` "
            "and `__probes__/` SQL included",
        ),
        ("compat", "tests/compat/", "unit", "no", "Older release snapshots still load and diff"),
        (
            "typing",
            "tests/typing/",
            "typing",
            "no",
            "Correct code type-checks; wrong code is rejected",
        ),
        (
            "architecture",
            "tests/architecture/",
            "architecture",
            "no",
            "Layering, size budgets and repository-wide rules hold",
        ),
        (
            "test_support",
            "tests/test_support/",
            "—",
            "—",
            "Shared Dormitory schema (`dorm.py`), fixtures, seed data and database helpers "
            "(no tests)",
        ),
    )

    # Group modules by directory so `test_support/__init__.py` stays in `test_support/`.
    by_dir: dict[Path, list[tuple[str, str]]] = {}
    for p in sorted(TESTS_ROOT.rglob("*.py")):
        rel_dir = p.parent.relative_to(TESTS_ROOT)
        mod = module_name(p, TESTS_ROOT, "tests")
        by_dir.setdefault(rel_dir, []).append((p.stem, mod))

    tier_scopes: dict[str, list[Path]] = {key: [] for key, *_ in tiers}
    for rel_dir in sorted(by_dir):
        if rel_dir == Path() or rel_dir.parts[0] == "test_support":
            tier_scopes["test_support"].append(rel_dir)
        else:
            tier_scopes[rel_dir.parts[0]].append(rel_dir)

    lines = [
        "# `pgdorm` Test Suite",
        "",
        "Every claim `pgdorm` makes is a test: the SQL it emits, the round trips it needs, "
        "the query plans it chooses, the migrations it plans, and the examples in the docs. "
        "Nothing is mocked — the 4-tier verification pyramid (`unit`, `integration`, `docs`, "
        "and `typing` + `architecture`) runs against live PostgreSQL 18/19 and PgBouncer, "
        "shares one canonical Dormitory schema (`examples/schema/` via "
        "`tests/test_support/dorm.py`), and dogfoods Structural SQL AST Branch Coverage "
        "(`--pgdorm-sql-cov`, enforced at `>= 95%` by `sql-coverage-combine`) alongside "
        "100% Python branch coverage and 4-crate cross-FFI Rust LLVM coverage.",
        "",
        "## Running the tests",
        "",
        "| Goal | Command |",
        "| :--- | :--- |",
        "| Quick check, no database | "
        '`uv run --no-sync pytest -m "unit or typing or architecture" --snapshot-warn-unused` |',
        "| Live PostgreSQL integration + SQL AST branch coverage | "
        "`uv run --no-sync pytest -n 4 --pg=19 -m integration --pgdorm-sql-cov "
        "--pgdorm-sql-cov-source=pgdorm` |",
        "| Tutorials & docs (`__wire__/` + `__probes__/` SQL) | "
        "`uv run --no-sync pytest -m docs` |",
        "| Full pre-push DAG (100% Py, `>= 95%` `sql-coverage-combine`, Rust LLVM) | "
        "`uv run --no-sync python tools/verify.py --stage pre-push` |",
        "| Refresh this page | `uv run --no-sync pytest --update-readmes` |",
        "",
        "Tests that need PostgreSQL start a throwaway container on their own (pass "
        "`--pg=18,19` and `--pgbouncer` for the full server/pooler matrix).",
        "",
        "## What each kind of test proves",
        "",
        "| Folder | Marker | Needs PostgreSQL | Proves that… | Modules |",
        "| :--- | :--- | :---: | :--- | :---: |",
    ]
    for tier_key, path_label, marker, needs_pg, desc in tiers:
        scopes = tier_scopes[tier_key]
        mod_count = sum(len(by_dir[s]) for s in scopes)
        link = f"[`{path_label}`](./{tier_key}/)"
        lines.append(f"| {link} | `{marker}` | {needs_pg} | {desc} | {mod_count} |")

    lines.extend(
        [
            "",
            "## Where the code lives",
            "",
            "![Codebase SLOC breakdown](../docs/assets/art/diagrams/codebase_loc.svg)",
            "",
            "*Non-blank, non-comment SLOC across the repository. The inner ring splits "
            "production code into **Rust** (`crates/*/src/`) and **Python** (`python/pgdorm/` "
            "plus `python/_pgdorm_pytest/`) alongside Tests, Docs & Examples, and Tools & Bench; "
            "the outer ring breaks each down further and surfaces **SQL branch coverage** across "
            "Rust, Python, and the test suite (inline Rust `#[cfg(test)]` blocks are counted "
            "under Tests). Refresh with `uv run --no-sync python tools/archmap loc-chart`.*",
        ]
    )

    lines.extend(
        [
            "",
            "## Rules the repository enforces",
            "",
            "These hold for every commit; the architecture tests fail otherwise.",
            "",
            "| Rule | Checked in |",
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
            "| Native PEP 649 annotations (no `from __future__ import annotations`) & CI/hook "
            "parity | [`test_ci_parity.py`](./architecture/test_ci_parity.py) |",
            "",
            "## Inventory",
            "",
            "Every test module, grouped by folder. *Shared helpers* lists what a folder "
            "borrows from elsewhere in `tests/`.",
            "",
        ]
    )
    for tier_key, path_label, *_ in tiers:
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
            if rel_dir == Path():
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
