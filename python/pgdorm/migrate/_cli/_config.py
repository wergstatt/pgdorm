import importlib
import sys
import tomllib
from collections.abc import Sequence
from pathlib import Path

from pgdorm.migrate._cli._types import PyprojectConfig
from pgdorm.migrate._plan import MigrationApp
lazy from pgdorm.migrate._assimilate import AdoptionMap


def normalize_schemas(raw: Sequence[str]) -> tuple[str, ...]:
    seen: dict[str, None] = {}
    for entry in raw:
        for part in entry.split(","):
            name = part.strip()
            if name:
                seen[name] = None
    return tuple(seen)


def load_pyproject_config(config_path: Path | None = None) -> PyprojectConfig:
    path = config_path or Path.cwd() / "pyproject.toml"
    if not path.is_file():
        return PyprojectConfig()
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    tool = data.get("tool", {})
    raw = tool.get("pgdorm", {}) if isinstance(tool, dict) else {}
    if not isinstance(raw, dict):
        return PyprojectConfig()
    raw_app, raw_dsn = raw.get("app"), raw.get("dsn")
    raw_ign = raw.get("ignore_tables", ())
    ign = (
        tuple(str(x) for x in raw_ign)
        if isinstance(raw_ign, Sequence) and not isinstance(raw_ign, (str, bytes))
        else ()
    )
    return PyprojectConfig(
        app=str(raw_app) if raw_app else None,
        dsn=str(raw_dsn) if raw_dsn else None,
        ignore_tables=ign,
    )


def _import_attr[T](target: str, expected: type[T], *, kind: str, label: str) -> T:
    if ":" not in target:
        raise ValueError(f"Invalid {kind} target {target!r}: expected 'module.path:attr'")
    cwd = str(Path.cwd())
    if cwd not in sys.path:
        sys.path.insert(0, cwd)
    mod_name, attr_name = target.split(":", 1)
    obj = getattr(importlib.import_module(mod_name), attr_name)
    if not isinstance(obj, expected):
        raise TypeError(f"{target!r} resolved to {type(obj).__name__}, expected {label}")
    return obj


def import_migration_app(target: str) -> MigrationApp:
    return _import_attr(target, MigrationApp, kind="app", label="pgm.MigrationApp")


def import_adoption_map(target: str) -> AdoptionMap:
    return _import_attr(target, AdoptionMap, kind="adoption", label="pgm.AdoptionMap")
