import ast
import io
import re
import tokenize
import tomllib
from pathlib import Path

import pytest

from pgdorm.testing import write_or_check_readme

REPO_ROOT = Path(__file__).resolve().parents[2]
PKG_ROOT = REPO_ROOT / "python" / "pgdorm"
TESTS_ROOT = REPO_ROOT / "tests"
ALLOWED_TEST_PGDORM_IMPORTS = frozenset(
    {
        "pgdorm",
        "pgdorm.model",
        "pgdorm.query",
        "pgdorm.runtime",
        "pgdorm.migrate",
        "pgdorm.typing",
        "pgdorm.testing",
    }
)

# Layering itself is enforced by the import-linter contracts in pyproject.toml (test_archmap.py);
# these AST checks cover what no contract type expresses (file layout, own-facade imports).
SUBPACKAGES = ("model", "query", "runtime", "migrate")
MIGRATE_LAYERS = ("_catalog", "_plan", "_exec", "_assimilate", "_cli")
NESTED_SUBPACKAGES: dict[str, tuple[str, ...]] = {"migrate": MIGRATE_LAYERS}


def _module_name(path: Path, root: Path, prefix: str) -> str:
    rel = path.relative_to(root).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join([prefix, *parts]) if parts else prefix


def _package_of(mod: str) -> str:
    return mod.rsplit(".", 1)[0] if "." in mod else mod


def _parse_imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name)
    return sorted(found)


def _collect_pkg_dag() -> dict[str, list[str]]:
    graph: dict[str, list[str]] = {}
    for p in sorted(PKG_ROOT.rglob("*.py")):
        mod = _module_name(p, PKG_ROOT, "pgdorm")
        imps = [m for m in _parse_imports(p) if m == "pgdorm" or m.startswith("pgdorm.")]
        graph[mod] = sorted(set(imps))
    return graph


def _collect_tests_graph() -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    internal: dict[str, list[str]] = {}
    pgdorm_refs: dict[str, list[str]] = {}
    for p in sorted(TESTS_ROOT.rglob("*.py")):
        mod = _module_name(p, TESTS_ROOT, "tests")
        imps = _parse_imports(p)
        internal[mod] = sorted({m for m in imps if m.startswith("tests")})
        pgdorm_refs[mod] = sorted({m for m in imps if m == "pgdorm" or m.startswith("pgdorm.")})
    return internal, pgdorm_refs


def _find_cycles(graph: dict[str, list[str]]) -> list[list[str]]:
    visited: set[str] = set()
    active: set[str] = set()
    cycles: list[list[str]] = []

    def dfs(node: str, trail: list[str]) -> None:
        visited.add(node)
        active.add(node)
        for dep in graph.get(node, ()):
            if dep in active:
                cycles.append([*trail[trail.index(dep) :], dep])
            elif dep in graph and dep not in visited:
                dfs(dep, [*trail, dep])
        active.remove(node)

    for node in sorted(graph):
        if node not in visited:
            dfs(node, [node])
    return cycles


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
        mod = _module_name(p, TESTS_ROOT, "tests")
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
            "| Zero mocking, zero raw SQL, frozen/kw-only/slotted dataclasses | "
            "[`test_layers.py`](./architecture/test_layers.py) |",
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


def test_pgdorm_imports_are_acyclic_and_have_no_type_checking_blocks() -> None:
    dag = _collect_pkg_dag()
    cycles = _find_cycles(dag)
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


def test_pgdorm_stub_has_no_any() -> None:
    stub_path = PKG_ROOT / "_pgdorm.pyi"
    tree = ast.parse(stub_path.read_text(encoding="utf-8"), filename=str(stub_path))
    any_hits: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name == "Any":
                    any_hits.append(f"_pgdorm.pyi:{node.lineno} (import Any)")
        elif isinstance(node, ast.Name) and node.id == "Any":
            any_hits.append(f"_pgdorm.pyi:{node.lineno} (Any)")
        elif isinstance(node, ast.Attribute) and node.attr == "Any":
            any_hits.append(f"_pgdorm.pyi:{node.lineno} (.Any)")
    assert not any_hits, f"python/pgdorm/_pgdorm.pyi must never use `Any`: {any_hits}"
    assert (PKG_ROOT / "py.typed").is_file(), "PEP 561 python/pgdorm/py.typed marker must exist"


_TYPING_BOUNDARY_RE = re.compile(r"#\s*typing-boundary:\s*\S+")
_MAX_TYPING_CASTS = 18


def test_pgdorm_casts_require_typing_boundary_comment() -> None:
    """Every `typing.cast(...)` in `python/pgdorm/` must carry `# typing-boundary: <reason>`."""
    total_casts = 0
    unannotated: list[str] = []
    for p in sorted(PKG_ROOT.rglob("*.py")):
        src = p.read_text(encoding="utf-8")
        lines = src.splitlines()
        tree = ast.parse(src, filename=str(p))

        cast_aliases: set[str] = set()
        typing_aliases: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "typing":
                for alias in node.names:
                    if alias.name == "cast":
                        cast_aliases.add(alias.asname or alias.name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "typing":
                        typing_aliases.add(alias.asname or alias.name)

        if not cast_aliases and not typing_aliases:
            continue

        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            is_typing_cast = (isinstance(node.func, ast.Name) and node.func.id in cast_aliases) or (
                isinstance(node.func, ast.Attribute)
                and node.func.attr == "cast"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id in typing_aliases
            )
            if not is_typing_cast:
                continue
            total_casts += 1
            lineno = node.lineno
            window = [lines[lineno - 1]]
            prev = lineno - 2
            while prev >= 0 and not lines[prev].strip():
                prev -= 1
            if prev >= 0:
                window.append(lines[prev])
            if not any(_TYPING_BOUNDARY_RE.search(line) for line in window):
                unannotated.append(f"{p.relative_to(PKG_ROOT)}:{lineno}")

    assert not unannotated, (
        "Every typing.cast(...) in python/pgdorm/ must be documented with "
        "`# typing-boundary: <reason>` on the call line or preceding line:\n  "
        + "\n  ".join(unannotated)
    )
    assert total_casts <= _MAX_TYPING_CASTS, (
        f"typing.cast(...) count in python/pgdorm/ regressed to {total_casts} "
        f"(budget: <= {_MAX_TYPING_CASTS}); prefer narrower types or runtime validation."
    )


def test_pgdorm_subpackage_layout_and_no_ancestor_imports() -> None:
    dag = _collect_pkg_dag()
    violations: list[str] = []

    for p in sorted(PKG_ROOT.rglob("*.py")):
        rel = p.relative_to(PKG_ROOT)
        if len(rel.parts) == 2 and rel.parts[0] in SUBPACKAGES:
            sub = rel.parts[0]
            if sub in NESTED_SUBPACKAGES:
                if rel.name not in ("__init__.py", "__main__.py"):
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


def _has_typing_boundary_comment(lines: list[str], lineno: int) -> bool:
    window = [lines[lineno - 1]]
    prev = lineno - 2
    while prev >= 0 and not lines[prev].strip():
        prev -= 1
    if prev >= 0:
        window.append(lines[prev])
    return any(_TYPING_BOUNDARY_RE.search(line) for line in window)


def test_pgdorm_any_requires_typing_boundary_comment() -> None:
    """Every `typing.Any` reference in `python/pgdorm/` must carry `# typing-boundary: <reason>`."""
    unannotated: list[str] = []
    for p in sorted(PKG_ROOT.rglob("*.py")):
        src = p.read_text(encoding="utf-8")
        lines = src.splitlines()
        tree = ast.parse(src, filename=str(p))

        any_aliases: set[str] = set()
        typing_aliases: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "typing":
                for alias in node.names:
                    if alias.name == "Any":
                        any_aliases.add(alias.asname or alias.name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "typing":
                        typing_aliases.add(alias.asname or alias.name)

        if not any_aliases and not typing_aliases:
            continue

        for node in ast.walk(tree):
            if not isinstance(node, (ast.Name, ast.Attribute)):
                continue
            is_any = (isinstance(node, ast.Name) and node.id in any_aliases) or (
                isinstance(node, ast.Attribute)
                and node.attr == "Any"
                and isinstance(node.value, ast.Name)
                and node.value.id in typing_aliases
            )
            if is_any and not _has_typing_boundary_comment(lines, node.lineno):
                unannotated.append(f"{p.relative_to(PKG_ROOT)}:{node.lineno}")

    assert not unannotated, (
        "Every typing.Any reference in python/pgdorm/ must be documented with "
        "`# typing-boundary: <reason>` on the same or preceding line:\n  "
        + "\n  ".join(unannotated)
    )


def test_pgdorm_ir_spec_stub_field_parity() -> None:
    """`_pgdorm.pyi` `_*IrSpecProto` properties must stay in exact parity with `model/*.py`."""
    stub_tree = ast.parse((PKG_ROOT / "_pgdorm.pyi").read_text(encoding="utf-8"))

    dc_fields: dict[str, set[str]] = {}
    for p in sorted((PKG_ROOT / "model").glob("*.py")):
        tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                dc_fields[node.name] = {
                    stmt.target.id
                    for stmt in node.body
                    if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name)
                }

    proto_props: dict[str, set[str]] = {}
    for node in stub_tree.body:
        if isinstance(node, ast.ClassDef):
            proto_props[node.name] = {
                stmt.name
                for stmt in node.body
                if isinstance(stmt, ast.FunctionDef)
                and any(isinstance(d, ast.Name) and d.id == "property" for d in stmt.decorator_list)
            }

    pairs = (
        ("GeneratedSpec", "_GeneratedSpecProto"),
        ("ColumnIrSpec", "_ColumnIrSpecProto"),
        ("ResolvedForeignKey", "_ForeignKeyIrSpecProto"),
        ("ResolvedUnique", "_UniqueIrSpecProto"),
        ("ResolvedIndex", "_IndexIrSpecProto"),
        ("ResolvedTemporal", "_TemporalIrSpecProto"),
        ("ResolvedCheck", "_CheckIrSpecProto"),
        ("PartitionBy", "_PartitionByProto"),
        ("TableIrSpec", "_TableIrSpecProto"),
    )
    mismatches: list[str] = []
    for dc_name, proto_name in pairs:
        expected = dc_fields.get(dc_name, set())
        actual = proto_props.get(proto_name, set())
        if expected != actual:
            missing = sorted(expected - actual)
            extra = sorted(actual - expected)
            mismatches.append(f"{proto_name} vs {dc_name}: missing={missing}, extra={extra}")
    assert not mismatches, "IR spec stub parity drift detected:\n  " + "\n  ".join(mismatches)


def _is_dataclass_class(node: ast.ClassDef) -> ast.AST | None:
    for dec in node.decorator_list:
        is_dc = (isinstance(dec, ast.Name) and dec.id == "dataclass") or (
            isinstance(dec, ast.Call)
            and isinstance(dec.func, ast.Name)
            and dec.func.id == "dataclass"
        )
        if is_dc:
            return dec
    return None


def test_pgdorm_dataclasses_are_frozen_kw_only_and_slotted() -> None:
    violations: list[str] = []
    roots = (PKG_ROOT, REPO_ROOT / "tools", REPO_ROOT / "bench")
    for root in roots:
        for p in sorted(root.rglob("*.py")):
            tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
            for node in ast.walk(tree):
                if not isinstance(node, ast.ClassDef):
                    continue
                dec = _is_dataclass_class(node)
                if dec is None:
                    continue
                kws = (
                    {
                        kw.arg: isinstance(kw.value, ast.Constant) and kw.value.value is True
                        for kw in dec.keywords
                    }
                    if isinstance(dec, ast.Call)
                    else {}
                )
                missing = [k for k in ("frozen", "kw_only", "slots") if not kws.get(k, False)]
                if missing:
                    violations.append(f"{p.relative_to(REPO_ROOT)}:{node.name} missing {missing}")
    assert not violations, (
        "All pgdorm/tools/bench dataclasses must set frozen=True, kw_only=True, slots=True:\n"
        + "\n".join(violations)
    )


def test_pgdorm_dataclasses_use_replace_not_manual_reconstruction() -> None:
    """Forbid manual `Cls(a=self.a, b=self.b, ...)` (>=4 `self.*` kwargs) on `@dataclass`es."""
    violations: list[str] = []
    for p in sorted(PKG_ROOT.rglob("*.py")):
        tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
        for cls_node in ast.walk(tree):
            if not isinstance(cls_node, ast.ClassDef) or _is_dataclass_class(cls_node) is None:
                continue
            for item in cls_node.body:
                if not isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                for node in ast.walk(item):
                    if not (
                        isinstance(node, ast.Call)
                        and isinstance(node.func, ast.Name)
                        and node.func.id == cls_node.name
                    ):
                        continue
                    self_kwargs = sum(
                        1
                        for kw in node.keywords
                        if kw.arg is not None
                        and any(
                            isinstance(sub, ast.Attribute)
                            and isinstance(sub.value, ast.Name)
                            and sub.value.id == "self"
                            for sub in ast.walk(kw.value)
                        )
                    )
                    if self_kwargs >= 4:
                        violations.append(
                            f"{p.relative_to(PKG_ROOT)}:{node.lineno} "
                            f"{cls_node.name}.{item.name} copies {self_kwargs} self.* fields "
                            "(use dataclasses.replace)"
                        )
    assert not violations, (
        "Use dataclasses.replace(self, ...) instead of manual multi-field reconstruction:\n  "
        + "\n  ".join(violations)
    )


_TYPE_IGNORE_RE = re.compile(r"#\s*type:\s*ignore\b")
_TY_IGNORE_RE = re.compile(r"#\s*ty:\s*ignore\b")
_CORE_BENCH_FILES = (
    "bench/check.py",
    "bench/run.py",
    "bench/worker.py",
    "bench/profile.py",
    "bench/proxy.py",
    "bench/base.py",
    "bench/dataset.py",
    "bench/metrics.py",
    "bench/adapters/pgdorm_adapter.py",
    "bench/orm_benchmarks/pgdorm_bench.py",
)


def test_type_ignore_has_ty_ignore_parity() -> None:
    """Every `# type: ignore` comment must carry matching `# ty: ignore` parity on the same line."""
    paths: list[Path] = []
    for root in (PKG_ROOT, TESTS_ROOT, REPO_ROOT / "tools", REPO_ROOT / "examples"):
        paths.extend(sorted(root.rglob("*.py")))
    paths.extend(REPO_ROOT / rel for rel in _CORE_BENCH_FILES)

    violations: list[str] = []
    for p in paths:
        src = p.read_text(encoding="utf-8")
        lines = src.splitlines()
        seen_lines: set[int] = set()
        for tok in tokenize.generate_tokens(io.StringIO(src).readline):
            if tok.type != tokenize.COMMENT:
                continue
            lineno = tok.start[0]
            if lineno in seen_lines:
                continue
            if _TYPE_IGNORE_RE.search(tok.string):
                seen_lines.add(lineno)
                if not _TY_IGNORE_RE.search(lines[lineno - 1]):
                    violations.append(f"{p.relative_to(REPO_ROOT)}:{lineno}")
    assert not violations, (
        "Every `# type: ignore[...]` must have matching `# ty: ignore[...]` on the same line:\n  "
        + "\n  ".join(violations)
    )


def test_suite_imports_respect_public_api_and_strict_tree() -> None:
    internal, pgdorm_refs = _collect_tests_graph()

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
        mod_pkg = _package_of(mod)
        for dep in deps:
            dep_pkg = _package_of(dep)
            is_same_scope = dep_pkg == mod_pkg
            is_ancestor = mod_pkg.startswith(dep_pkg + ".")
            is_test_support = dep == "tests.test_support" or dep.startswith("tests.test_support.")
            if not (is_same_scope or is_ancestor or is_test_support):
                violations.append(f"{mod} -> {dep} (cross-branch import)")
    assert not violations, "Tests import graph must be a strict tree:\n  " + "\n  ".join(violations)

    cycles = _find_cycles(internal)
    assert not cycles, f"Circular imports detected in tests/: {cycles}"


def test_no_mocking_in_test_suite() -> None:
    """Enforce zero mocking in `tests/`: pure logic in `tests/unit/`, real PG in integration."""
    forbidden_modules = frozenset({"unittest.mock", "mock", "pytest_mock"})
    hits: list[str] = []
    for p in sorted(TESTS_ROOT.rglob("*.py")):
        tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                if node.module in forbidden_modules or node.module.startswith("unittest.mock."):
                    hits.append(f"{p.relative_to(TESTS_ROOT)}:{node.lineno} (from {node.module})")
                elif node.module == "unittest" and any(a.name == "mock" for a in node.names):
                    hits.append(
                        f"{p.relative_to(TESTS_ROOT)}:{node.lineno} (from unittest import mock)"
                    )
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name in forbidden_modules or alias.name.startswith("unittest.mock."):
                        hits.append(
                            f"{p.relative_to(TESTS_ROOT)}:{node.lineno} (import {alias.name})"
                        )
    assert not hits, (
        "Mocking libraries are forbidden in tests/ (use real unit tests or live PG 18):\n  "
        + "\n  ".join(hits)
    )


def test_zero_raw_sql_api_and_internal_discipline() -> None:
    """Enforce zero public raw SQL execution API across `pgdorm` and zero `query_raw` in code."""
    import importlib

    import pgdorm as pg

    rust_mod = importlib.import_module("pgdorm._pgdorm")

    forbidden_public = frozenset(
        {"query_raw", "execute_raw", "sql", "raw", "ident", "Sql", "RawFragment", "Ident", "RunSql"}
    )
    leaked_exports = sorted(set(pg.__all__) & forbidden_public)
    assert not leaked_exports, f"Public raw SQL exports are forbidden: {leaked_exports}"

    for cls in (
        pg.Pool,
        pg.ReadPool,
        pg.Transaction,
        pg.ReadTransaction,
        rust_mod.RustPool,
        rust_mod.RustTx,
    ):
        leaked_attrs = sorted(a for a in forbidden_public if hasattr(cls, a))
        assert not leaked_attrs, f"{cls.__name__} must not expose raw SQL methods: {leaked_attrs}"

    forbidden_anywhere = frozenset({"query_raw", "execute_raw"})
    hits: list[str] = []
    for p in sorted(PKG_ROOT.rglob("*.py")):
        tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in forbidden_anywhere:
                hits.append(f"{p.relative_to(PKG_ROOT)}:{node.lineno} (.{node.attr})")
    assert not hits, "python/pgdorm/ must never reference query_raw/execute_raw:\n  " + "\n  ".join(
        hits
    )

    assert not hasattr(rust_mod.RustCompiledQuery, "compile_raw"), (
        "RustCompiledQuery must not expose compile_raw to Python (M1)"
    )

    raw_compile_hits: list[str] = []
    for p in sorted(PKG_ROOT.rglob("*.py")):
        tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "compile_raw":
                raw_compile_hits.append(f"{p.relative_to(PKG_ROOT)}:{node.lineno} (.compile_raw)")
    assert not raw_compile_hits, (
        "python/pgdorm/ must use typed Rust ASTs (zero compile_raw anywhere):\n  "
        + "\n  ".join(raw_compile_hits)
    )

    # Verify sealed FFI: `RustCompiledDdl` cannot be constructed directly from a raw string!
    from typing import Any

    ddl_cls: Any = rust_mod.RustCompiledDdl
    with pytest.raises(TypeError):
        ddl_cls("SELECT 1")

    # Verify ZERO DDL SQL string building in `python/pgdorm/migrate/` or `python/pgdorm/runtime/`!
    ddl_prefixes = ("CREATE ", "ALTER ", "DROP ", "GRANT ", "ANALYZE ")
    ddl_str_hits: list[str] = []
    for subpkg in ("migrate", "runtime"):
        for p in sorted((PKG_ROOT / subpkg).rglob("*.py")):
            tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    val = node.value.lstrip()
                    if any(val.startswith(pref) for pref in ddl_prefixes):
                        ddl_str_hits.append(
                            f"{p.relative_to(PKG_ROOT)}:{node.lineno} ({val[:32]!r})"
                        )
    assert not ddl_str_hits, (
        "All DDL SQL emission must live in Rust (`crates/pgdorm-compiler/src/ddl_ops.rs`), "
        "not Python strings:\n  " + "\n  ".join(ddl_str_hits)
    )

    # Verify ZERO tests call private `_execute_ddl(...)` directly!
    test_ddl_hits: list[str] = []
    for p in sorted(TESTS_ROOT.rglob("*.py")):
        tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "_execute_ddl":
                test_ddl_hits.append(f"{p.relative_to(TESTS_ROOT)}:{node.lineno}")
    assert not test_ddl_hits, (
        "Tests must use typed `pg.apply_ddl(...)` / `pg.execute_step(...)` "
        "(zero `_execute_ddl` calls):\n  " + "\n  ".join(test_ddl_hits)
    )


def test_architecture_readme_up_to_date(request: pytest.FixtureRequest) -> None:
    tests_internal, _ = _collect_tests_graph()
    readme = _render_tests_readme(tests_internal)
    write_or_check_readme(
        TESTS_ROOT / "README.md",
        readme,
        update=bool(request.config.getoption("--update-readmes")),
        check=bool(request.config.getoption("--check-readmes")),
    )
