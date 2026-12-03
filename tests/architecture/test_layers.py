import ast

from tests.architecture._common import (
    ALLOWED_TEST_PGDORM_IMPORTS,
    NESTED_SUBPACKAGES,
    PKG_ROOT,
    SUBPACKAGES,
    collect_pkg_dag,
    collect_tests_graph,
    find_cycles,
    package_of,
)


def test_pgdorm_imports_are_acyclic_and_have_no_type_checking_blocks() -> None:
    dag = collect_pkg_dag()
    cycles = find_cycles(dag)
    assert not cycles, f"Circular imports detected in python/pgdorm: {cycles}"

    tc_hits: list[str] = []
    for p in sorted(PKG_ROOT.rglob("*.py")):
        tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
        for node in ast.walk(tree):
            if isinstance(node, ast.If) and (
                (isinstance(node.test, ast.Name) and node.test.id == "TYPE_CHECKING")
                or (isinstance(node.test, ast.Attribute) and node.test.attr == "TYPE_CHECKING")
            ):
                tc_hits.append(f"{p.relative_to(PKG_ROOT)}:{node.lineno}")
    assert not tc_hits, f"`if TYPE_CHECKING:` blocks are forbidden in python/pgdorm/: {tc_hits}"


def test_pgdorm_subpackage_layout_and_no_ancestor_imports() -> None:
    dag = collect_pkg_dag()
    violations: list[str] = []

    for p in sorted(PKG_ROOT.rglob("*.py")):
        rel = p.relative_to(PKG_ROOT)
        if len(rel.parts) == 2 and rel.parts[0] in SUBPACKAGES:
            sub = rel.parts[0]
            if sub in NESTED_SUBPACKAGES:
                if rel.name not in ("__init__.py", "__main__.py", "enums.py"):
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
    # through that `__init__.py`; only `pgdorm.testing` builds on the root facade by design.
    for mod, deps in sorted(dag.items()):
        ancestors = {mod.rsplit(".", n)[0] for n in range(1, mod.count(".") + 1)}
        for dep in deps:
            if dep in ancestors and (mod, dep) != ("pgdorm.testing", "pgdorm"):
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
