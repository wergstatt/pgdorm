"""Opt-in static discovery of module-level `PreparedQuery` and zero-arg query builders."""

import annotationlib
import ast
import importlib
import inspect
import pkgutil
from types import FunctionType, ModuleType

from pgdorm.typing import Executable, PreparedQuery

type DiscoveredQuery = PreparedQuery[object] | Executable[object]

_QUERY_RETURN_TOKENS = frozenset(
    {
        "Delete",
        "DmlStatement",
        "Executable",
        "FuncSelect",
        "Insert",
        "InsertFromSelect",
        "InsertMany",
        "Merge",
        "PreparedQuery",
        "ReadPreparedQuery",
        "ReadQuery",
        "Returning",
        "Select",
        "SetOp",
        "Statement",
        "Update",
        "WithQuery",
        "WriteWithQuery",
    }
)


def _iter_target_modules(root: ModuleType) -> list[ModuleType]:
    modules: list[ModuleType] = [root]
    pkg_path = getattr(root, "__path__", None)
    if pkg_path is not None:
        prefix = f"{root.__name__}."
        for info in sorted(pkgutil.walk_packages(pkg_path, prefix=prefix), key=lambda m: m.name):
            modules.append(importlib.import_module(info.name))
    return modules


def _matches_query_annotation(node: ast.expr) -> bool:
    if isinstance(node, ast.Name):
        return node.id in _QUERY_RETURN_TOKENS
    if isinstance(node, ast.Attribute):
        return node.attr in _QUERY_RETURN_TOKENS
    if isinstance(node, ast.Subscript):
        return _matches_query_annotation(node.value)
    return False


def _has_query_return_annotation(fn: FunctionType) -> bool:
    try:
        anns = annotationlib.get_annotations(fn, format=annotationlib.Format.STRING)
    except TypeError, ValueError, NameError, AttributeError:
        return False
    ret = anns.get("return")
    if not isinstance(ret, str):
        return False
    try:
        expr = ast.parse(ret, mode="eval").body
    except SyntaxError:
        return False
    return _matches_query_annotation(expr)


def _is_zero_arg_query_builder(fn: object, mod_name: str) -> bool:
    if not isinstance(fn, FunctionType) or fn.__module__ != mod_name:
        return False
    if inspect.iscoroutinefunction(fn) or not _has_query_return_annotation(fn):
        return False
    try:
        sig = inspect.signature(fn)
    except TypeError, ValueError:
        return False
    for param in sig.parameters.values():
        if param.default is inspect.Parameter.empty and param.kind not in (
            inspect.Parameter.VAR_POSITIONAL,
            inspect.Parameter.VAR_KEYWORD,
        ):
            return False
    return True


def _collect_module_queries(mod: ModuleType, seen_ids: set[int]) -> list[DiscoveredQuery]:
    found: list[DiscoveredQuery] = []
    for name in sorted(vars(mod)):
        if name.startswith("_"):
            continue
        obj: object = getattr(mod, name)
        candidate: DiscoveredQuery | None = None
        if isinstance(obj, (PreparedQuery, Executable)):
            candidate = obj
        elif _is_zero_arg_query_builder(obj, mod.__name__):
            assert isinstance(obj, FunctionType)
            built: object = obj()
            if isinstance(built, (PreparedQuery, Executable)):
                candidate = built
        if candidate is not None and id(candidate) not in seen_ids:
            seen_ids.add(id(candidate))
            found.append(candidate)
    return found


def discover_queries(module_or_pkg: ModuleType | str) -> tuple[DiscoveredQuery, ...]:
    """Import `module_or_pkg` (recursively for packages) and return discovered queries."""
    root = (
        importlib.import_module(module_or_pkg) if isinstance(module_or_pkg, str) else module_or_pkg
    )
    if not isinstance(root, ModuleType):
        raise TypeError(
            f"discover_queries expects a module or dotted module name, got {type(root).__name__}"
        )
    seen_ids: set[int] = set()
    discovered: list[DiscoveredQuery] = []
    for mod in _iter_target_modules(root):
        discovered.extend(_collect_module_queries(mod, seen_ids))
    return tuple(discovered)
