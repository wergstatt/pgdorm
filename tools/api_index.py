"""Shared cached static Griffe API index for `docsgen`, `archmap`, and `repo_lint`."""

from collections.abc import Iterator
from functools import cache
from pathlib import Path

import griffe

from _compat import frozendict

REPO_ROOT = Path(__file__).resolve().parent.parent
PYTHON_ROOT = REPO_ROOT / "python"


class _OfflineGriffeLoader(griffe.GriffeLoader):
    """Static Griffe loader that skips `GitInfo` `git` subprocess probes."""

    def _post_load(self, module: griffe.Module, obj_path: str) -> griffe.Object | griffe.Alias:
        self.expand_exports(module)
        self.expand_wildcards(module, external=False)
        obj = self.modules_collection.get_member(obj_path)
        if not isinstance(obj, (griffe.Object, griffe.Alias)):
            raise TypeError(f"Expected Griffe Object or Alias for {obj_path!r}")
        return obj


@cache
def load_package(
    pkg_name: str = "pgdorm",
    search_root: Path = PYTHON_ROOT,
) -> griffe.Module:
    """Statically load `pkg_name` via Griffe once per `(pkg_name, search_root)` (wheel-free)."""
    loader = _OfflineGriffeLoader(
        search_paths=[str(search_root)],
        allow_inspection=False,
    )
    loaded = loader.load(pkg_name)
    if not isinstance(loaded, griffe.Module):
        raise TypeError(f"Expected Griffe Module for {pkg_name!r}, got {type(loaded).__name__}")
    return loaded


def unwrap_alias(obj: griffe.Object | griffe.Alias) -> griffe.Object:
    """Resolve a Griffe `Alias` to its final defining `Object`."""
    return obj.final_target if isinstance(obj, griffe.Alias) else obj


def get_module(
    mod_name: str,
    *,
    search_root: Path = PYTHON_ROOT,
) -> griffe.Module:
    """Return the Griffe `Module` for `mod_name` (e.g. `'pgdorm'` or `'pgdorm.migrate'`)."""
    top, _, rest = mod_name.partition(".")
    try:
        pkg = load_package(top, search_root)
        raw = pkg if not rest else pkg[rest]
    except KeyError as exc:
        raise ValueError(f"Module not found: {mod_name}") from exc
    target = unwrap_alias(raw)
    if not isinstance(target, griffe.Module):
        raise TypeError(f"Expected module for {mod_name!r}, got {target.kind.value}")
    return target


def module_exports(
    mod_name: str,
    *,
    search_root: Path = PYTHON_ROOT,
) -> frozenset[str]:
    """Return the static `__all__` export names of `mod_name` via Griffe."""
    mod = get_module(mod_name, search_root=search_root)
    return frozenset(name for name in (mod.exports or ()) if isinstance(name, str))


def resolve_member(
    mod_name: str,
    symbol: str,
    *,
    search_root: Path = PYTHON_ROOT,
) -> tuple[griffe.Object | griffe.Alias, griffe.Object]:
    """Resolve `(mod_name, symbol)` via Griffe to `(module_member, final_target)`."""
    mod = get_module(mod_name, search_root=search_root)
    member = mod.members.get(symbol)
    if member is None:
        raise ValueError(f"Symbol `{symbol}` not found in `{mod_name}`")
    return member, unwrap_alias(member)


def object_filepath(obj: griffe.Object | griffe.Alias) -> Path:
    """Return the single source `Path` for a Griffe object or alias."""
    fp = obj.filepath
    if isinstance(fp, list):
        if not fp:
            raise ValueError(f"Griffe object `{obj.path}` has no source file")
        return Path(fp[0])
    if fp is None:
        raise ValueError(f"Griffe object `{obj.path}` has no source file")
    return Path(fp)


def _walk_classes(mod: griffe.Module, out: dict[str, griffe.Class]) -> None:
    for member in mod.members.values():
        if member.is_alias:
            continue
        if isinstance(member, griffe.Class):
            out[member.name] = member
        elif isinstance(member, griffe.Module):
            _walk_classes(member, out)


@cache
def find_classes(
    pkg_name: str = "pgdorm",
    search_root: Path = PYTHON_ROOT,
) -> frozendict[str, griffe.Class]:
    """Return a name-indexed map of all classes defined in `pkg_name`."""
    out: dict[str, griffe.Class] = {}
    _walk_classes(load_package(pkg_name, search_root), out)
    return frozendict(out)


def _walk_functions(obj: griffe.Module | griffe.Class) -> Iterator[griffe.Function]:
    for member in obj.members.values():
        if member.is_alias:
            continue
        if isinstance(member, griffe.Function):
            yield member
        elif isinstance(member, (griffe.Module, griffe.Class)):
            yield from _walk_functions(member)


def iter_package_functions(
    pkg_name: str = "pgdorm",
    search_root: Path = PYTHON_ROOT,
) -> Iterator[griffe.Function]:
    """Yield every function and method defined across `pkg_name`."""
    yield from _walk_functions(load_package(pkg_name, search_root))
