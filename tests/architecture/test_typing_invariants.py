import importlib
import typing

from archmap.metrics import load_budget
from repo_lint import lint_repo_cached
from tests.architecture._common import PKG_ROOT


def test_pgdorm_py_typed_marker_exists() -> None:
    assert (PKG_ROOT / "py.typed").is_file(), "PEP 561 python/pgdorm/py.typed marker must exist"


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
        "Prefer `@dataclass(frozen=True, kw_only=True, slots=True)` over `TypedDict` "
        "in python/pgdorm/ (only external JSON payloads are allowlisted):\n  "
        + "\n  ".join(violations)
    )


def test_forbids_mypy_type_ignore_comments() -> None:
    """Use `# ty: ignore[...]` directly; legacy `# type: ignore` comments are forbidden."""
    violations = lint_repo_cached().errors_for("type-ignore")
    assert not violations, (
        "Legacy `# type: ignore[...]` comments are forbidden (use `# ty: ignore[...]`):\n  "
        + "\n  ".join(violations)
    )


def test_ty_ignore_hygiene_and_budget() -> None:
    """Forbid bare `# ty: ignore` repo-wide, forbid ignores in `tools/`, and cap package ignores."""
    report = lint_repo_cached()
    violations = report.errors_for(
        "ty-ignore-bare",
        "tools-no-ty-ignore",
        "typing-boundary-ty-ignore",
        "ty-ignores-cap",
    )
    assert not violations, "Typing ignore hygiene violations:\n  " + "\n  ".join(violations)
    max_ignores = load_budget().limits.ty_ignores
    if max_ignores is not None:
        assert report.ty_ignore_count <= max_ignores, (
            f"`# ty: ignore[...]` count in python/pgdorm/ regressed to {report.ty_ignore_count} "
            f"(budget: <= {max_ignores})."
        )


def test_coverage_pragma_hygiene_and_budget() -> None:
    """Require reasoned `# pragma: no cover` comments and cap them in `python/pgdorm/`."""
    report = lint_repo_cached()
    violations = report.errors_for("coverage-pragma-no-reason", "coverage-pragmas-cap")
    assert not violations, "Coverage pragma hygiene violations:\n  " + "\n  ".join(violations)
    max_pragmas = load_budget().limits.coverage_pragmas
    assert max_pragmas is not None, "[limits].coverage_pragmas must be configured in budget.toml"
    assert report.coverage_pragma_count <= max_pragmas, (
        f"`# pragma: no cover` count in python/pgdorm/ regressed to {report.coverage_pragma_count} "
        f"(budget: <= {max_pragmas})."
    )


def test_unconditional_raising_getattr_annotates_never() -> None:
    """Raising-only `__getattr__` in `python/pgdorm/` must take and return `Never`."""
    violations = lint_repo_cached().errors_for("getattr-never-return")
    assert not violations, (
        "Unconditional-raising `__getattr__` silently masks attribute typos unless annotated "
        "`(self, name: Never) -> Never`:\n  " + "\n  ".join(violations)
    )


def test_public_object_annotations_stay_within_budget() -> None:
    """Non-exempt public-API `object` annotations must stay within the ratcheted budget."""
    report = lint_repo_cached()
    violations = report.errors_for("typing-public-objects-cap")
    assert not violations, "\n  ".join(violations)
    max_public_objects = load_budget().limits.typing_public_objects
    if max_public_objects is not None:
        assert report.public_object_count <= max_public_objects, (
            f"Public-API `object` count regressed to {report.public_object_count} "
            f"(budget: <= {max_public_objects})."
        )


def test_forbids_path_str_unions() -> None:
    """Annotations in `python/`, `tools/`, and `bench/` must not combine `Path` and `str`."""
    violations = lint_repo_cached().errors_for("no-path-str-union")
    assert not violations, (
        "Convert strings to pathlib.Path once at the boundary and accept Path only internally:\n  "
        + "\n  ".join(violations)
    )


def test_ast_object_params_stay_within_budget() -> None:
    """`stmt`/`query`/`source`/`target` parameters annotated `object` must stay ratcheted."""
    report = lint_repo_cached()
    violations = report.errors_for("typing-ast-objects-cap")
    assert not violations, "\n  ".join(violations)
    max_ast_objects = load_budget().limits.typing_ast_objects
    assert max_ast_objects is not None, "[limits].typing_ast_objects must be set in budget.toml"
    assert report.ast_object_param_count <= max_ast_objects, (
        f"stmt/query/source/target `object` parameter count regressed to "
        f"{report.ast_object_param_count} (budget: <= {max_ast_objects})."
    )


def test_pgdorm_getattr_hygiene_and_ratchet() -> None:
    """Enforce typed `TableInfo`/dataclass/protocol access over `getattr` in `python/pgdorm/`."""
    report = lint_repo_cached()
    violations = report.errors_for(
        "getattr-pg-dunder",
        "getattr-or-chain",
        "getattr-private-attr",
    )
    assert not violations, (
        "Avoid untyped getattr probes in python/pgdorm/ (use TableInfo, frozen dataclasses, "
        "or runtime-checkable Protocols):\n  " + "\n  ".join(violations)
    )
    max_getattrs = load_budget().limits.getattr_calls
    assert max_getattrs is not None, "[limits].getattr_calls must be configured in budget.toml"
    assert report.getattr_call_count <= max_getattrs, (
        f"getattr(...) count in python/pgdorm/ regressed to {report.getattr_call_count} "
        f"(budget: <= {max_getattrs}); prefer typed slot access or Protocols."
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
        "pgdorm.errors",
        "pgdorm.fn",
        "pgdorm.types",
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
