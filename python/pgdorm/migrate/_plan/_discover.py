import importlib
import pkgutil

from pgdorm.migrate._plan._manifest import Migration
from pgdorm.migrate._plan._version import validate_migration_versions


def discover_migrations(package: str) -> tuple[Migration, ...]:
    """Import every non-private module in ``package`` and return sorted ``Migration`` values.

    Rejects duplicate versions and invalid version strings via ``validate_migration_versions``.
    """
    pkg = importlib.import_module(package)
    pkg_path = getattr(pkg, "__path__", None)
    if pkg_path is None:
        raise ValueError(f"{package!r} is not a package (missing __path__).")

    seen_ids: set[int] = set()
    found: list[Migration] = []
    for mod_info in sorted(pkgutil.iter_modules(pkg_path), key=lambda m: m.name):
        if mod_info.name.startswith("_"):
            continue
        mod = importlib.import_module(f"{pkg.__name__}.{mod_info.name}")
        for value in vars(mod).values():
            if isinstance(value, Migration) and id(value) not in seen_ids:
                seen_ids.add(id(value))
                found.append(value)

    found.sort(key=lambda m: m.version)
    validate_migration_versions([m.version for m in found])
    return tuple(found)
