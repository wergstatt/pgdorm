import ast
import importlib
import io
import re
import tokenize
import typing
from pathlib import Path

from tests.architecture._common import (
    PKG_ROOT,
    REPO_ROOT,
    TESTS_ROOT,
    has_typing_boundary_comment,
)

_MAX_TYPING_CASTS = 18
_TYPE_IGNORE_RE = re.compile(r"#\s*type:\s*ignore\b")
_TY_IGNORE_RE = re.compile(r"#\s*ty:\s*ignore\b")
_CORE_BENCH_FILES = (
    "bench/check.py",
    "bench/run.py",
    "bench/worker.py",
    "bench/worker_stay.py",
    "bench/profile.py",
    "bench/proxy.py",
    "bench/base.py",
    "bench/dataset.py",
    "bench/stay_graph.py",
    "bench/metrics.py",
    "bench/adapters/pgdorm_adapter.py",
    "bench/adapters/stay_pgdorm.py",
    "bench/orm_benchmarks/pgdorm_bench.py",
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
    """Every `object` in `_pgdorm.pyi` must carry `# typing-boundary:` and total count <= 4."""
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
    assert total <= 4, f"`object` count in _pgdorm.pyi regressed to {total} (budget: <= 4)"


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
            if not has_typing_boundary_comment(lines, node.lineno):
                unannotated.append(f"{p.relative_to(PKG_ROOT)}:{node.lineno}")

    assert not unannotated, (
        "Every typing.cast(...) in python/pgdorm/ must be documented with "
        "`# typing-boundary: <reason>` on the call line or preceding line:\n  "
        + "\n  ".join(unannotated)
    )
    assert total_casts <= _MAX_TYPING_CASTS, (
        f"typing.cast(...) count in python/pgdorm/ regressed to {total_casts} "
        f"(budget: <= {_MAX_TYPING_CASTS}); prefer narrower types or runtime validation."
    )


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
            if is_any and not has_typing_boundary_comment(lines, node.lineno):
                unannotated.append(f"{p.relative_to(PKG_ROOT)}:{node.lineno}")

    assert not unannotated, (
        "Every typing.Any reference in python/pgdorm/ must be documented with "
        "`# typing-boundary: <reason>` on the same or preceding line:\n  "
        + "\n  ".join(unannotated)
    )


def test_pgdorm_forbids_internal_typed_dict() -> None:
    """Forbid `TypedDict` in `python/pgdorm/` outside explicit external JSON boundaries."""
    allowed_defs = frozenset({("runtime/_trace.py", "RawPlanNodeDict")})
    allowed_import_files = frozenset({rel for rel, _ in allowed_defs})
    violations: list[str] = []

    for p in [*sorted(PKG_ROOT.rglob("*.py")), PKG_ROOT / "_pgdorm.pyi"]:
        rel = p.relative_to(PKG_ROOT).as_posix()
        tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
        for node in tree.body:
            if isinstance(node, ast.ImportFrom) and node.module == "typing":
                if (
                    any(a.name == "TypedDict" for a in node.names)
                    and rel not in allowed_import_files
                ):
                    violations.append(f"{rel}:{node.lineno} (import TypedDict)")
            elif isinstance(node, ast.ClassDef):
                uses_td = any(
                    (isinstance(b, ast.Name) and b.id == "TypedDict")
                    or (isinstance(b, ast.Attribute) and b.attr == "TypedDict")
                    for b in node.bases
                )
                if uses_td and (rel, node.name) not in allowed_defs:
                    violations.append(f"{rel}:{node.lineno} (class {node.name}(TypedDict))")
            elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                fn = node.value.func
                is_td_call = (isinstance(fn, ast.Name) and fn.id == "TypedDict") or (
                    isinstance(fn, ast.Attribute) and fn.attr == "TypedDict"
                )
                if is_td_call:
                    for tgt in node.targets:
                        name = tgt.id if isinstance(tgt, ast.Name) else "<expr>"
                        if (rel, name) not in allowed_defs:
                            violations.append(f"{rel}:{node.lineno} ({name} = TypedDict(...))")

    assert not violations, (
        "Prefer `@dataclass(frozen=True, kw_only=True, slots=True)` or Rust `#[pyclass(frozen, "
        "get_all)]` over `TypedDict` in python/pgdorm/ (only external JSON payloads are "
        "allowlisted):\n  " + "\n  ".join(violations)
    )


def test_pgdorm_ffi_spec_stub_field_parity() -> None:
    """`_pgdorm.pyi` `_*Proto` FFI spec properties must stay in exact parity with dataclasses."""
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
        ("WindowFrame", "_WindowFrameProto"),
        ("WindowCompileSpec", "_WindowCompileSpecProto"),
        ("DdlColSpec", "_DdlColSpecProto"),
        ("DdlFkSpec", "_DdlFkSpecProto"),
        ("UniqueSnapshot", "_DdlUniqueSpecProto"),
        ("TemporalSnapshot", "_DdlTemporalSpecProto"),
        ("DdlCheckSpec", "_DdlCheckSpecProto"),
        ("IdentitySeqOptions", "_IdentitySeqOptionsProto"),
        ("CreateTableDdlSpec", "_CreateTableDdlSpecProto"),
        ("CreateIndexDdlSpec", "_CreateIndexDdlSpecProto"),
        ("BackfillEnumFkSpec", "_BackfillEnumFkSpecProto"),
        ("_CreateFunctionDdlSpec", "_CreateFunctionDdlSpecProto"),
        ("PlpgsqlStmtSpec", "_PlpgsqlStmtSpecProto"),
        ("CreateTriggerFunctionSpec", "_CreateTriggerFunctionSpecProto"),
        ("CreateTriggerSpec", "_CreateTriggerSpecProto"),
        ("OrderSpec", "_OrderBySpecProto"),
        ("GroupBySpec", "_GroupBySpecProto"),
        ("RowLockSpec", "_RowLockSpecProto"),
        ("ReturningRefBase", "_ReturningSpecProto"),
        ("UnnestCompileSpec", "_UnnestCompileSpecProto"),
        ("FromTableCompileSpec", "_FromTableCompileSpecProto"),
        ("JoinOnPairSpec", "_JoinOnPairSpecProto"),
        ("InsertValueSpec", "_InsertValueSpecProto"),
        ("UpdateSetSpec", "_UpdateSetSpecProto"),
        ("OnConflictCompileSpec", "_OnConflictCompileSpecProto"),
        ("MergeSourceCompileSpec", "_MergeSourceCompileSpecProto"),
        ("MergeAssignSpec", "_MergeAssignSpecProto"),
        ("MergeClauseCompileSpec", "_MergeClauseCompileSpecProto"),
        ("CteSearchSpec", "_CteSearchSpecProto"),
        ("CteCycleSpec", "_CteCycleSpecProto"),
        ("CteCompileSpec", "_CteCompileSpecProto"),
        ("CtiColBindSpec", "_CtiColBindSpecProto"),
        ("CtiStepCompileSpec", "_CtiStepCompileSpecProto"),
        ("JoinCompileSpec", "_JoinCompileSpecProto"),
        ("SelectCompileSpec", "_SelectCompileSpecProto"),
        ("InsertCompileSpec", "_InsertCompileSpecProto"),
        ("InsertManyCompileSpec", "_InsertManyCompileSpecProto"),
        ("InsertFromSelectCompileSpec", "_InsertFromSelectCompileSpecProto"),
        ("UpdateCompileSpec", "_UpdateCompileSpecProto"),
        ("MergeCompileSpec", "_MergeCompileSpecProto"),
        ("LateralJsonbCompileSpec", "_LateralJsonbCompileSpecProto"),
        ("CtiInsertCompileSpec", "_CtiInsertCompileSpecProto"),
        ("InsertSubtypeCompileSpec", "_InsertSubtypeCompileSpecProto"),
        ("RepackTableDdlSpec", "_RepackTableDdlSpecProto"),
        ("ConnectSpec", "_ConnectSpecProto"),
        ("UserFuncSpec", "_UserFuncSpecProto"),
        ("CoverageSchemaSpec", "_CoverageSchemaSpecProto"),
    )
    registered_protos = {proto_name for _, proto_name in pairs}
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
    for dc_name, proto_name in pairs:
        expected = dc_fields.get(dc_name, set())
        actual = proto_props.get(proto_name, set())
        if not expected or expected != actual:
            missing = sorted(expected - actual)
            extra = sorted(actual - expected)
            mismatches.append(f"{proto_name} vs {dc_name}: missing={missing}, extra={extra}")
    assert not mismatches, "FFI spec stub parity drift detected:\n  " + "\n  ".join(mismatches)


def test_forbids_mypy_type_ignore_comments() -> None:
    """Use `# ty: ignore[...]` directly; legacy `# type: ignore` comments are forbidden."""
    paths: list[Path] = []
    for root in (PKG_ROOT, TESTS_ROOT, REPO_ROOT / "tools", REPO_ROOT / "examples"):
        paths.extend(sorted(root.rglob("*.py")))
    paths.extend(REPO_ROOT / rel for rel in _CORE_BENCH_FILES)

    violations: list[str] = []
    for p in paths:
        src = p.read_text(encoding="utf-8")
        seen_lines: set[int] = set()
        for tok in tokenize.generate_tokens(io.StringIO(src).readline):
            if tok.type != tokenize.COMMENT:
                continue
            lineno = tok.start[0]
            if lineno in seen_lines:
                continue
            if _TYPE_IGNORE_RE.search(tok.string):
                seen_lines.add(lineno)
                violations.append(f"{p.relative_to(REPO_ROOT)}:{lineno}")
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
    """Runtime `pgdorm._pgdorm` symbols and `Rust*`/`ArrowStream` members match `_pgdorm.pyi`."""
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
        if not (node.name.startswith("Rust") or node.name == "ArrowStream"):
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

    root_mod = importlib.import_module("pgdorm")
    assert len(root_mod.__all__) <= 196, (
        f"pgdorm.__all__ grew to {len(root_mod.__all__)} (cap: <= 196)"
    )

    migrate_mod = importlib.import_module("pgdorm.migrate")
    assert len(migrate_mod.__all__) <= 165, (
        f"pgdorm.migrate.__all__ grew to {len(migrate_mod.__all__)} (cap: <= 165)"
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
