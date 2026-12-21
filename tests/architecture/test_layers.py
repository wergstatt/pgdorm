from pathlib import Path

from repo_lint import lint_repo_cached
from tests.architecture._common import (
    ALLOWED_TEST_PGDORM_IMPORTS,
    NESTED_SUBPACKAGES,
    PKG_ROOT,
    SUBPACKAGES,
    collect_pkg_dag,
    collect_tests_graph,
    find_cycles,
    package_of,
    parse_imports,
)


def test_pgdorm_imports_are_acyclic_and_have_no_type_checking_blocks() -> None:
    dag = collect_pkg_dag()
    cycles = find_cycles(dag)
    assert not cycles, f"Circular imports detected in python/pgdorm: {cycles}"

    tc_hits = lint_repo_cached().errors_for("type-checking-guard")
    assert not tc_hits, f"`if TYPE_CHECKING:` blocks are forbidden in python/pgdorm/: {tc_hits}"


def test_pgdorm_subpackage_layout_and_no_ancestor_imports() -> None:
    dag = collect_pkg_dag()
    violations: list[str] = []

    for p in sorted(PKG_ROOT.rglob("*.py")):
        rel = p.relative_to(PKG_ROOT)
        if len(rel.parts) == 2 and rel.parts[0] in SUBPACKAGES:
            sub = rel.parts[0]
            if sub in NESTED_SUBPACKAGES:
                if rel.name not in ("__init__.py", "__main__.py", "enums.py") and (
                    sub,
                    rel.name,
                ) != ("query", "_internal.py"):
                    violations.append(
                        f"{rel}: `{sub}/` uses nested subpackages {NESTED_SUBPACKAGES[sub]}; "
                        f"move `{rel.name}` into one of its layered subpackages"
                    )
            elif rel.name != "__init__.py" and not rel.stem.startswith("_"):
                violations.append(
                    f"{rel}: internal subpackage modules must be `_`-prefixed "
                    f"(use `_{rel.name}` and re-export via `{sub}/__init__.py`)"
                )
        elif len(rel.parts) == 3 and rel.parts[0] in NESTED_SUBPACKAGES:
            sub, nested = rel.parts[0], rel.parts[1]
            if nested not in NESTED_SUBPACKAGES[sub]:
                violations.append(
                    f"{rel}: unknown nested subpackage `{nested}` in `{sub}/` "
                    f"(expected one of {NESTED_SUBPACKAGES[sub]})"
                )
            elif rel.name != "__init__.py" and not rel.stem.startswith("_"):
                violations.append(
                    f"{rel}: internal nested module must be `_`-prefixed "
                    f"(use `_{rel.name}` and re-export via `{sub}/{nested}/__init__.py`)"
                )
        elif len(rel.parts) >= 3:
            violations.append(f"{rel}: unexpected nesting depth under `python/pgdorm/`")

    # A module importing its own (or any enclosing) package facade closes an import cycle
    # through that `__init__.py`; only `pgdorm.testing` and `pgdorm.codegraph` build on the
    # root facade by design.
    for mod, deps in sorted(dag.items()):
        ancestors = {mod.rsplit(".", n)[0] for n in range(1, mod.count(".") + 1)}
        for dep in deps:
            if dep in ancestors and (mod, dep) not in (
                ("pgdorm.testing", "pgdorm"),
                ("pgdorm.codegraph", "pgdorm"),
            ):
                violations.append(f"{mod} -> {dep}: never import an enclosing package facade")

    assert not violations, "Subpackage layout violations in python/pgdorm:\n  " + "\n  ".join(
        violations
    )


def test_suite_imports_respect_public_api_and_strict_tree() -> None:
    internal, pgdorm_refs = collect_tests_graph()

    bad_api = {
        mod: [m for m in refs if m not in ALLOWED_TEST_PGDORM_IMPORTS]
        for mod, refs in pgdorm_refs.items()
        if any(m not in ALLOWED_TEST_PGDORM_IMPORTS for m in refs)
    }
    assert not bad_api, (
        "Tests must only import public `pgdorm` facades "
        "(pgdorm, pgdorm.model/query/runtime/migrate/typing/testing), "
        f"found internal imports: {bad_api}"
    )

    violations: list[str] = []
    for mod, deps in internal.items():
        mod_pkg = package_of(mod)
        for dep in deps:
            dep_pkg = package_of(dep)
            is_same_scope = dep_pkg == mod_pkg
            is_ancestor = mod_pkg.startswith(dep_pkg + ".")
            is_test_support = dep == "tests.test_support" or dep.startswith("tests.test_support.")
            if not (is_same_scope or is_ancestor or is_test_support):
                violations.append(f"{mod} -> {dep} (cross-branch import)")
    assert not violations, "Tests import graph must be a strict tree:\n  " + "\n  ".join(violations)

    cycles = find_cycles(internal)
    assert not cycles, f"Circular imports detected in tests/: {cycles}"


def test_parse_imports_resolves_submodule_reexports_without_self_edges(tmp_path: Path) -> None:
    sample = tmp_path / "sample.py"
    sample.write_text(
        "from pgdorm import enums as enums\n"
        "from pgdorm.migrate import enums as migrate_enums\n"
        "from pgdorm import typing as pgt\n",
        encoding="utf-8",
    )
    assert parse_imports(sample) == [
        "pgdorm.enums",
        "pgdorm.migrate.enums",
        "pgdorm.typing",
    ]

    mixed = tmp_path / "mixed.py"
    mixed.write_text("from pgdorm import Pool, enums\n", encoding="utf-8")
    assert parse_imports(mixed) == ["pgdorm", "pgdorm.enums"]

    dag = collect_pkg_dag()
    assert "pgdorm" not in dag["pgdorm"]
    assert "pgdorm.enums" in dag["pgdorm"]
    assert "pgdorm.migrate" not in dag["pgdorm.migrate"]
    assert "pgdorm.migrate.enums" in dag["pgdorm.migrate"]
