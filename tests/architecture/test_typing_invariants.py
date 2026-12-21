import ast
import importlib
import re
import typing
from pathlib import Path

from archmap.metrics import load_budget
from repo_lint import lint_repo_cached
from tests.architecture._common import (
    PKG_ROOT,
    TESTS_ROOT,
    has_typing_boundary_comment,
)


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


def test_pgdorm_stub_objects_require_typing_boundary() -> None:
    """Every `object` in `_pgdorm.pyi` must carry `# typing-boundary:` within budget cap."""
    stub_path = PKG_ROOT / "_pgdorm.pyi"
    src = stub_path.read_text(encoding="utf-8")
    lines = src.splitlines()
    tree = ast.parse(src, filename=str(stub_path))
    total = 0
    unannotated: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == "object":
            total += 1
            if not has_typing_boundary_comment(lines, node.lineno):
                unannotated.append(f"_pgdorm.pyi:{node.lineno}")
    assert not unannotated, (
        "Every `object` in python/pgdorm/_pgdorm.pyi must carry `# typing-boundary: <reason>`:\n  "
        + "\n  ".join(unannotated)
    )
    cap = load_budget().limits.stub_objects
    assert total <= cap, f"`object` count in _pgdorm.pyi regressed to {total} (budget: <= {cap})"


def test_pgdorm_stub_forbids_bare_str() -> None:
    """Forbid bare `str` in `_pgdorm.pyi` outside semantic `type _* = str` and scalar aliases."""
    stub_path = PKG_ROOT / "_pgdorm.pyi"
    tree = ast.parse(stub_path.read_text(encoding="utf-8"), filename=str(stub_path))
    allowed_scalar_aliases = frozenset({"_JsonScalar", "_PgScalar"})
    allowed_str_nodes: set[int] = set()
    for node in tree.body:
        if isinstance(node, ast.TypeAlias):
            if isinstance(node.value, ast.Name) and node.value.id == "str":
                allowed_str_nodes.add(id(node.value))
            elif node.name.id in allowed_scalar_aliases:
                for sub in ast.walk(node.value):
                    if isinstance(sub, ast.Name) and sub.id == "str":
                        allowed_str_nodes.add(id(sub))
    violations = [
        f"_pgdorm.pyi:{node.lineno}"
        for node in ast.walk(tree)
        if isinstance(node, ast.Name) and node.id == "str" and id(node) not in allowed_str_nodes
    ]
    assert not violations, (
        "Bare `str` is forbidden in python/pgdorm/_pgdorm.pyi; use a semantic `_PgIdent`/"
        "`_SqlFragment`/`_PgTypeName`/`_OpTag`/`_SqlState`/`_DsnStr`/`_FreeText` alias or "
        "StrEnum/Literal:\n  " + "\n  ".join(violations)
    )


def test_pgdorm_casts_require_typing_boundary_comment() -> None:
    """Every `typing.cast(...)` in `python/pgdorm/` must carry `# typing-boundary: <reason>`."""
    report = lint_repo_cached()
    unannotated = report.errors_for("typing-boundary-cast")
    assert not unannotated, (
        "Every typing.cast(...) in python/pgdorm/ must be documented with "
        "`# typing-boundary: <reason>` on the call line or preceding line:\n  "
        + "\n  ".join(unannotated)
    )
    max_casts = load_budget().limits.typing_casts
    assert report.typing_cast_count <= max_casts, (
        f"typing.cast(...) count in python/pgdorm/ regressed to {report.typing_cast_count} "
        f"(budget: <= {max_casts}); prefer narrower types or runtime validation."
    )


def test_pgdorm_any_requires_typing_boundary_comment() -> None:
    """Every `typing.Any` reference in `python/pgdorm/` must carry `# typing-boundary: <reason>`."""
    unannotated = lint_repo_cached().errors_for("typing-boundary-any")
    assert not unannotated, (
        "Every typing.Any reference in python/pgdorm/ must be documented with "
        "`# typing-boundary: <reason>` on the same or preceding line:\n  "
        + "\n  ".join(unannotated)
    )


def test_pgdorm_forbids_internal_typed_dict() -> None:
    """Forbid `TypedDict` in `python/pgdorm/` outside explicit external JSON boundaries."""
    violations = lint_repo_cached().errors_for("no-internal-typed-dict")
    assert not violations, (
        "Prefer `@dataclass(frozen=True, kw_only=True, slots=True)` or Rust `#[pyclass(frozen, "
        "get_all)]` over `TypedDict` in python/pgdorm/ (only external JSON payloads are "
        "allowlisted):\n  " + "\n  ".join(violations)
    )


_RUST_STRUCT_RE = re.compile(
    r"#\[derive\([^)]*FromPyObject[^)]*\)\]\s*"
    r"(?:#\[[^\]]*\]\s*)*(?:pub(?:\([^)]*\))?\s+)?struct\s+(\w+)(?:<[^>]*>)?\s*\{([^}]*)\}",
    re.DOTALL,
)
_RUST_FIELD_RE = re.compile(r"^(?:pub(?:\([^)]*\))?\s+)?(\w+)\s*:")
_PYO3_ATTR_RE = re.compile(r'attribute\("([^"]+)"\)')

_RUST_ONLY_DEFAULTED_RATCHET: dict[tuple[str, str], frozenset[str]] = {
    ("PyForeignKeyIrSpec", "_DdlFkSpecProto"): frozenset({"auto_index"}),
}
# Python-only metadata carried on spec dataclasses for SQL coverage / hydration / migrations
# that does not cross FFI (and therefore must NOT appear in `_pgdorm.pyi` or Rust `FromPyObject`).
_PYTHON_ONLY_METADATA_FIELDS: dict[tuple[str, str], frozenset[str]] = {
    ("ResolvedCheck", "_CheckIrSpecProto"): frozenset({"expr"}),
    ("ResolvedExclude", "_ExcludeIrSpecProto"): frozenset({"where_expr"}),
    ("GeneratedSpec", "_GeneratedSpecProto"): frozenset({"expr"}),
    ("ReturningRefBase", "_ReturningSpecProto"): frozenset({"pg_type"}),
    ("TableIrSpec", "_TableIrSpecProto"): frozenset({"preserved_constraints"}),
}


def _parse_rust_struct_fields(body: str) -> tuple[set[str], set[str]]:
    fields, defaults = set(), set()
    pending_default, pending_attr = False, None
    for raw in body.splitlines():
        line = raw.strip()
        if line.startswith("#[pyo3("):
            pending_default = pending_default or "default" in line
            if attr_m := _PYO3_ATTR_RE.search(line):
                pending_attr = attr_m.group(1)
        elif field_m := _RUST_FIELD_RE.match(line):
            name = pending_attr or field_m.group(1)
            fields.add(name)
            if pending_default:
                defaults.add(name)
            pending_default, pending_attr = False, None
    return fields, defaults


def _parse_rust_from_py_specs(crates_py_src: Path) -> dict[str, tuple[set[str], set[str]]]:
    specs: dict[str, tuple[set[str], set[str]]] = {}
    for p in sorted(crates_py_src.rglob("*.rs")):
        for m in _RUST_STRUCT_RE.finditer(p.read_text(encoding="utf-8")):
            specs[m.group(1)] = _parse_rust_struct_fields(m.group(2))
    return specs


def _check_rust_stub_parity(
    triples: tuple[tuple[str, str, str], ...],
    proto_props: dict[str, set[str]],
    rust_specs: dict[str, tuple[set[str], set[str]]],
) -> list[str]:
    issues: list[str] = []
    registered_rust = {r for _, _, r in triples}
    unregistered = sorted(set(rust_specs) - registered_rust)
    if unregistered:
        issues.append(f"Unregistered Rust FromPyObject structs: {unregistered}")
    for _, proto_name, rust_name in triples:
        if rust_name not in rust_specs:
            issues.append(f"Missing Rust FromPyObject struct {rust_name} for {proto_name}")
            continue
        r_all, r_defs = rust_specs[rust_name]
        s_all = proto_props.get(proto_name, set())
        req_missing = sorted((r_all - r_defs) - s_all)
        if req_missing:
            issues.append(f"{rust_name} required fields missing in {proto_name}: {req_missing}")
        key = (rust_name, proto_name)
        def_only = frozenset((r_all & r_defs) - s_all)
        if def_only != _RUST_ONLY_DEFAULTED_RATCHET.get(key, frozenset()):
            issues.append(
                f"{rust_name} vs {proto_name} defaulted-only drift: got={sorted(def_only)}"
            )
        stub_only = sorted(s_all - r_all)
        if stub_only:
            issues.append(f"{rust_name} vs {proto_name} dead stub-only properties: {stub_only}")
    return issues


def _collect_dc_and_proto_fields() -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    stub_tree = ast.parse((PKG_ROOT / "_pgdorm.pyi").read_text(encoding="utf-8"))
    dc_fields: dict[str, set[str]] = {}
    for p in sorted(PKG_ROOT.rglob("*.py")):
        tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                fields = {
                    stmt.target.id
                    for stmt in node.body
                    if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name)
                }
                if fields:
                    dc_fields[node.name] = fields
    proto_props = {
        node.name: {
            stmt.name
            for stmt in node.body
            if isinstance(stmt, ast.FunctionDef)
            and any(isinstance(d, ast.Name) and d.id == "property" for d in stmt.decorator_list)
        }
        for node in stub_tree.body
        if isinstance(node, ast.ClassDef)
    }
    return dc_fields, proto_props


def test_pgdorm_ffi_spec_stub_field_parity() -> None:
    """3-way FFI parity: Python dataclasses <-> `_pgdorm.pyi` `_*Proto` <-> Rust `FromPyObject`."""
    dc_fields, proto_props = _collect_dc_and_proto_fields()

    triples = (
        ("GeneratedSpec", "_GeneratedSpecProto", "PyGeneratedSpec"),
        ("ColumnIrSpec", "_ColumnIrSpecProto", "PyColumnIrSpec"),
        ("ResolvedForeignKey", "_ForeignKeyIrSpecProto", "PyForeignKeyIrSpec"),
        ("ResolvedUnique", "_UniqueIrSpecProto", "PyUniqueIrSpec"),
        ("ResolvedIndex", "_IndexIrSpecProto", "PyIndexIrSpec"),
        ("ResolvedExclude", "_ExcludeIrSpecProto", "PyExcludeIrSpec"),
        ("ResolvedTemporal", "_TemporalIrSpecProto", "PyTemporalIrSpec"),
        ("ResolvedCheck", "_CheckIrSpecProto", "PyCheckIrSpec"),
        ("PartitionBy", "_PartitionByProto", "PyPartitionSpec"),
        ("TableIrSpec", "_TableIrSpecProto", "PyTableIrSpec"),
        ("WindowFrame", "_WindowFrameProto", "PyWindowFrame"),
        ("WindowCompileSpec", "_WindowCompileSpecProto", "PyWindowSpec"),
        ("DdlColSpec", "_DdlColSpecProto", "PyDdlColSpec"),
        ("DdlFkSpec", "_DdlFkSpecProto", "PyForeignKeyIrSpec"),
        ("UniqueSnapshot", "_DdlUniqueSpecProto", "PyUniqueIrSpec"),
        ("TemporalSnapshot", "_DdlTemporalSpecProto", "PyTemporalIrSpec"),
        ("ExcludeSnapshot", "_DdlExcludeSpecProto", "PyExcludeIrSpec"),
        ("DdlCheckSpec", "_DdlCheckSpecProto", "PyCheckIrSpec"),
        ("CreateTableDdlSpec", "_CreateTableDdlSpecProto", "PyCreateTableSpec"),
        ("CreateIndexDdlSpec", "_CreateIndexDdlSpecProto", "PyCreateIndexSpec"),
        ("AttachPartitionDdlSpec", "_AttachPartitionDdlSpecProto", "PyAttachPartitionSpec"),
        ("DetachPartitionDdlSpec", "_DetachPartitionDdlSpecProto", "PyDetachPartitionSpec"),
        ("CreatePolicyDdlSpec", "_CreatePolicyDdlSpecProto", "PyCreatePolicySpec"),
        ("CreateCollationDdlSpec", "_CreateCollationSpecProto", "PyCreateCollationSpec"),
        ("OrderSpec", "_OrderBySpecProto", "PyOrderBySpec"),
        ("GroupBySpec", "_GroupBySpecProto", "PyGroupBySpec"),
        ("RowLockSpec", "_RowLockSpecProto", "PyRowLockSpec"),
        ("ReturningRefBase", "_ReturningSpecProto", "PyReturningSpec"),
        ("UnnestCompileSpec", "_UnnestCompileSpecProto", "PyUnnestSpec"),
        ("FromTableCompileSpec", "_FromTableCompileSpecProto", "PyFromTableSpec"),
        ("JoinOnPairSpec", "_JoinOnPairSpecProto", "PyJoinOnPairSpec"),
        ("InsertValueSpec", "_InsertValueSpecProto", "PyInsertValueSpec"),
        ("UpdateSetSpec", "_UpdateSetSpecProto", "PyUpdateSetSpec"),
        ("OnConflictCompileSpec", "_OnConflictCompileSpecProto", "PyOnConflictSpec"),
        ("MergeSourceCompileSpec", "_MergeSourceCompileSpecProto", "PyMergeSourceSpec"),
        ("MergeAssignSpec", "_MergeAssignSpecProto", "PyMergeAssignSpec"),
        ("MergeClauseCompileSpec", "_MergeClauseCompileSpecProto", "PyMergeClauseSpec"),
        ("CteSearchSpec", "_CteSearchSpecProto", "PyCteSearchSpec"),
        ("CteCycleSpec", "_CteCycleSpecProto", "PyCteCycleSpec"),
        ("CteCompileSpec", "_CteCompileSpecProto", "PyCteDefSpec"),
        ("JoinCompileSpec", "_JoinCompileSpecProto", "PyJoinSpec"),
        ("SelectCompileSpec", "_SelectCompileSpecProto", "PySelectSpec"),
        ("InsertCompileSpec", "_InsertCompileSpecProto", "PyInsertSpec"),
        ("InsertManyCompileSpec", "_InsertManyCompileSpecProto", "PyInsertManySpec"),
        (
            "InsertFromSelectCompileSpec",
            "_InsertFromSelectCompileSpecProto",
            "PyInsertFromSelectSpec",
        ),
        ("UpdateCompileSpec", "_UpdateCompileSpecProto", "PyUpdateSpec"),
        ("MergeCompileSpec", "_MergeCompileSpecProto", "PyMergeSpec"),
        ("ConnectSpec", "_ConnectSpecProto", "PyConnectSpec"),
        ("CoverageSchemaSpec", "_CoverageSchemaSpecProto", "PyCoverageSchemaSpec"),
    )
    registered_protos = {proto_name for _, proto_name, _ in triples}
    unregistered_protos = sorted(
        name
        for name in proto_props
        if name.endswith("Proto")
        and name != "_DataclassFieldProto"
        and name not in registered_protos
    )
    assert not unregistered_protos, (
        f"Unregistered FFI spec protocols in _pgdorm.pyi: {unregistered_protos}"
    )
    mismatches: list[str] = []
    for dc_name, proto_name, _ in triples:
        expected = dc_fields.get(dc_name, set())
        actual = proto_props.get(proto_name, set())
        py_only_allowed = _PYTHON_ONLY_METADATA_FIELDS.get((dc_name, proto_name), frozenset())
        extra = sorted(actual - expected)
        py_only = frozenset(expected - actual)
        if not expected or extra or py_only != py_only_allowed:
            mismatches.append(
                f"{proto_name} vs {dc_name}: py_only={sorted(py_only)}, extra={extra}"
            )
    rust_specs = _parse_rust_from_py_specs(PKG_ROOT.parent.parent / "crates" / "pgdorm-py" / "src")
    mismatches.extend(_check_rust_stub_parity(triples, proto_props, rust_specs))
    assert not mismatches, "FFI spec 3-way parity drift detected:\n  " + "\n  ".join(mismatches)


def test_forbids_mypy_type_ignore_comments() -> None:
    """Use `# ty: ignore[...]` directly; legacy `# type: ignore` comments are forbidden."""
    violations = lint_repo_cached().errors_for("type-ignore")
    assert not violations, (
        "Legacy `# type: ignore[...]` comments are forbidden (use `# ty: ignore[...]`):\n  "
        + "\n  ".join(violations)
    )


def test_pgdorm_stub_has_no_dead_public_symbols() -> None:
    """Every public top-level class/def in `_pgdorm.pyi` must be referenced in code or tests."""
    stub_tree = ast.parse((PKG_ROOT / "_pgdorm.pyi").read_text(encoding="utf-8"))
    public_defs = sorted(
        {
            node.name
            for node in stub_tree.body
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and not node.name.startswith("_")
        }
    )

    referenced: set[str] = set()
    for root in (PKG_ROOT, TESTS_ROOT):
        for p in root.rglob("*.py"):
            tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
            for node in ast.walk(tree):
                if isinstance(node, ast.Name):
                    referenced.add(node.id)
                elif isinstance(node, ast.Attribute):
                    referenced.add(node.attr)
                elif isinstance(node, ast.ImportFrom):
                    for alias in node.names:
                        referenced.add(alias.name)
                elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                    referenced.add(node.value)

    dead = [name for name in public_defs if name not in referenced]
    assert not dead, f"Dead public symbols in python/pgdorm/_pgdorm.pyi: {dead}"


def test_pgdorm_runtime_and_stub_symbol_and_method_parity() -> None:
    """Runtime `pgdorm._pgdorm` symbols and `Rust*` members match `_pgdorm.pyi`."""
    ext = importlib.import_module("pgdorm._pgdorm")
    stub_tree = ast.parse((PKG_ROOT / "_pgdorm.pyi").read_text(encoding="utf-8"))

    stub_top = {
        node.name
        for node in stub_tree.body
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
        and not node.name.startswith("_")
    }
    ext_top = {name for name in dir(ext) if not name.startswith("_")}
    assert ext_top == stub_top, (
        "Top-level pgdorm._pgdorm / _pgdorm.pyi mismatch: "
        f"only_in_runtime={sorted(ext_top - stub_top)}, "
        f"only_in_stub={sorted(stub_top - ext_top)}"
    )

    mismatches: list[str] = []
    for node in stub_tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        if not node.name.startswith("Rust"):
            continue
        stub_members = {
            stmt.name
            for stmt in node.body
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef))
            and not stmt.name.startswith("_")
        }
        runtime_cls = getattr(ext, node.name)
        runtime_members = {name for name in dir(runtime_cls) if not name.startswith("_")}
        if runtime_members != stub_members:
            mismatches.append(
                f"{node.name}: only_in_runtime={sorted(runtime_members - stub_members)}, "
                f"only_in_stub={sorted(stub_members - runtime_members)}"
            )
    assert not mismatches, (
        "Runtime pgdorm._pgdorm / _pgdorm.pyi class member drift:\n  " + "\n  ".join(mismatches)
    )


def _ruf022_sort_key(name: str) -> tuple[int, str]:
    if name.isupper():
        return (0, name)
    if name[:1].isupper():
        return (1, name)
    return (2, name)


def test_facade_dunder_all_hygiene_and_pure_typing_facade() -> None:
    """Public facades keep sorted, duplicate-free `__all__`; `pgdorm.typing` exports types only."""
    required_facades = (
        "pgdorm",
        "pgdorm.enums",
        "pgdorm.model",
        "pgdorm.query",
        "pgdorm.runtime",
        "pgdorm.migrate",
        "pgdorm.migrate.enums",
        "pgdorm.typing",
    )
    violations: list[str] = []
    for mod_name in (*required_facades, "pgdorm.testing"):
        mod = importlib.import_module(mod_name)
        all_val = getattr(mod, "__all__", None)
        if all_val is None:
            if mod_name in required_facades:
                violations.append(f"{mod_name}: missing __all__")
            continue
        names = list(all_val)
        dups = sorted({n for n in names if names.count(n) > 1})
        if dups:
            violations.append(f"{mod_name}: duplicate __all__ entries {dups}")
        expected = sorted(names, key=_ruf022_sort_key)
        if names != expected:
            violations.append(f"{mod_name}: __all__ is not sorted in RUF022 isort order")
        missing = [n for n in names if not hasattr(mod, n)]
        if missing:
            violations.append(f"{mod_name}: __all__ names missing from module: {missing}")

    limits = load_budget().limits
    root_mod = importlib.import_module("pgdorm")
    assert len(root_mod.__all__) <= limits.public_api_root, (
        f"pgdorm.__all__ grew to {len(root_mod.__all__)} (cap: <= {limits.public_api_root})"
    )

    migrate_mod = importlib.import_module("pgdorm.migrate")
    assert len(migrate_mod.__all__) <= limits.public_api_migrate, (
        f"pgdorm.migrate.__all__ grew to {len(migrate_mod.__all__)} "
        f"(cap: <= {limits.public_api_migrate})"
    )

    typing_mod = importlib.import_module("pgdorm.typing")
    non_types = [
        f"{name} ({type(getattr(typing_mod, name)).__name__})"
        for name in typing_mod.__all__
        if not (
            isinstance(getattr(typing_mod, name), (type, typing.TypeAliasType))
            or typing.get_origin(getattr(typing_mod, name)) is not None
        )
    ]
    if non_types:
        violations.append(f"pgdorm.typing exports non-type runtime objects: {non_types}")
    assert not violations, "Facade __all__ violations:\n  " + "\n  ".join(violations)
