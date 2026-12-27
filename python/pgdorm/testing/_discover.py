"""Static module/package discovery of `pgdorm` queries and zero-arg query builders."""

import annotationlib
import ast
import importlib
import inspect
import pkgutil
from types import ModuleType
from typing import TypeIs

from pgdorm.typing import Executable, PreparedQuery

type DiscoveredQuery = Executable[object] | PreparedQuery[object]

_QUERY_TYPE_NAMES: frozenset[str] = frozenset(
    {
        "BoundQuery",
        "Delete",
        "DmlStatement",
        "Executable",
        "Insert",
        "InsertFromSelect",
        "InsertMany",
        "Merge",
        "PreparedQuery",
        "ReadBoundQuery",
        "ReadPreparedQuery",
        "ReadQuery",
        "Returning",
        "Select",
        "SetOp",
        "Statement",
        "Update",
        "UpdateMany",
        "WithQuery",
        "WriteWithQuery",
    }
)


def _is_query_object(obj: object) -> TypeIs[DiscoveredQuery]:
    if isinstance(obj, type):
        return False
    return type(obj).__name__ in _QUERY_TYPE_NAMES


def _annotation_is_query_type(ann: object) -> bool:
    if isinstance(ann, type):
        return ann.__name__ in _QUERY_TYPE_NAMES
    origin = getattr(ann, "__origin__", None)
    if isinstance(origin, type):
        return origin.__name__ in _QUERY_TYPE_NAMES
    if not isinstance(ann, str):
        return False
    try:
        expr = ast.parse(ann, mode="eval").body
    except SyntaxError:
        return False
    if isinstance(expr, ast.Subscript):
        expr = expr.value
    name = (
        expr.id
        if isinstance(expr, ast.Name)
        else (expr.attr if isinstance(expr, ast.Attribute) else "")
    )
    return name in _QUERY_TYPE_NAMES


def _call_annotate(annotate: object, fmt: int) -> dict[str, object] | None:
    if not callable(annotate):
        return None
    try:
        anns = annotate(fmt)
    except Exception:  # noqa: BLE001 — PEP 649 __annotate__ may raise arbitrary NameError/TypeError
        return None
    return anns if isinstance(anns, dict) else None


def _raw_return_annotation(fn: object) -> object:
    annotate = getattr(fn, "__annotate__", None)
    if callable(annotate):
        for fmt in (2, 3):
            anns = _call_annotate(annotate, fmt)
            if anns is not None and "return" in anns:
                return anns.get("return")
    try:
        raw = getattr(fn, "__annotations__", None)
    except Exception:  # noqa: BLE001 — broken PEP 649 __annotate__ may raise on __annotations__
        return None
    return raw.get("return") if isinstance(raw, dict) else None


def _is_zero_arg_sync_builder(fn: object) -> bool:
    if not inspect.isfunction(fn) or inspect.iscoroutinefunction(fn):
        return False
    if not _annotation_is_query_type(_raw_return_annotation(fn)):
        return False
    try:
        sig = inspect.signature(fn, annotation_format=annotationlib.Format.STRING)
    except TypeError, ValueError:
        return False
    for param in sig.parameters.values():
        if param.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
            continue
        if param.default is inspect.Parameter.empty:
            return False
    return True


def _iter_modules(root_mod: ModuleType) -> list[ModuleType]:
    modules = [root_mod]
    pkg_path = getattr(root_mod, "__path__", None)
    if pkg_path is None:
        return modules
    prefix = root_mod.__name__ + "."
    for info in pkgutil.walk_packages(pkg_path, prefix=prefix):
        modules.append(importlib.import_module(info.name))
    return modules


def _discover_in_module(mod: ModuleType, seen: set[int], found: list[DiscoveredQuery]) -> None:
    for name, value in vars(mod).items():
        if name.startswith("_"):
            continue
        candidate = _resolve_candidate(mod, value)
        if candidate is not None and id(candidate) not in seen:
            seen.add(id(candidate))
            found.append(candidate)


def _resolve_candidate(mod: ModuleType, value: object) -> DiscoveredQuery | None:
    if _is_query_object(value):
        return value
    if (
        getattr(value, "__module__", None) != mod.__name__
        or not _is_zero_arg_sync_builder(value)
        or not callable(value)
    ):
        return None
    built = value()
    return built if built is not None and _is_query_object(built) else None


def discover_queries(module_or_pkg: ModuleType | str) -> tuple[DiscoveredQuery, ...]:
    if isinstance(module_or_pkg, str):
        root_mod = importlib.import_module(module_or_pkg)
    elif isinstance(module_or_pkg, ModuleType):
        root_mod = module_or_pkg
    else:
        raise TypeError(
            "discover_queries() expects a module or dotted module name, "
            f"got {type(module_or_pkg).__name__}"
        )
    seen: set[int] = set()
    found: list[DiscoveredQuery] = []
    for mod in _iter_modules(root_mod):
        _discover_in_module(mod, seen, found)
    return tuple(found)


__all__ = [
    "DiscoveredQuery",
    "discover_queries",
]
