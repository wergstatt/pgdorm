"""Unit tests verifying Python 3.15+ native features adopted by pgdorm."""

import os
import subprocess
import sys

import pytest

import pgdorm as pgd
from pgdorm._compat import frozendict
from pgdorm.migrate import SchemaSnapshot
from tests.test_support.dorm import Region


def test_frozendict_registry_and_schema_snapshot_are_immutable_and_hashable() -> None:
    frozen = pgd.Registry(Region).freeze()
    assert isinstance(frozen._by_key, frozendict)
    assert hash(frozen._by_key) == hash(frozendict({("core", "region"): Region}))

    snap = SchemaSnapshot(schema="public", tables={})
    assert isinstance(snap.tables, frozendict)
    assert hash(snap.tables) == hash(frozendict())
    assert not hasattr(snap.tables, "__setitem__")
    # Passing an existing frozendict preserves it directly without copying
    snap2 = SchemaSnapshot(schema="public", tables=frozendict())
    assert isinstance(snap2.tables, frozendict)
    assert repr(pgd.UNSET) == "UNSET"


def test_typeform_param_preserves_union_and_generic_pg_types() -> None:
    p_opt = pgd.param("maybe_id", int | None)
    assert p_opt.pg_type == "int8"

    p_tags = pgd.param("tags", list[str])
    assert p_tags.pg_type == "text[]"


@pytest.mark.parametrize(
    ("imported_module", "forbidden_modules"),
    [
        pytest.param(
            "pgdorm",
            (
                "pydantic",
                "pydantic_core",
                "cyclopts",
                "pytest",
                "testcontainers",
                "xml.etree.ElementTree",
            ),
            id="pgdorm",
        ),
        pytest.param(
            "pgdorm.typing",
            (
                "pydantic",
                "pydantic_core",
                "cyclopts",
                "pytest",
                "testcontainers",
                "xml.etree.ElementTree",
            ),
            id="pgdorm_typing",
        ),
        pytest.param(
            "pgdorm.migrate",
            (
                "pydantic",
                "pydantic_core",
                "cyclopts",
                "pytest",
                "testcontainers",
                "xml.etree.ElementTree",
            ),
            id="pgdorm_migrate",
        ),
        pytest.param(
            "pgdorm.testing",
            (
                "pydantic",
                "pydantic_core",
                "cyclopts",
                "pytest",
                "testcontainers",
                "xml.etree.ElementTree",
            ),
            id="pgdorm_testing",
        ),
        pytest.param("_pgdorm_pytest", ("pgdorm",), id="pytest11_shim"),
    ],
)
def test_lazy_import_boundaries(
    imported_module: str,
    forbidden_modules: tuple[str, ...],
) -> None:
    checks = "\n".join(
        f"assert {mod!r} not in sys.modules, {f'{mod} was imported eagerly by {imported_module}'!r}"
        for mod in forbidden_modules
    )
    code = f"import importlib, sys\nimportlib.import_module({imported_module!r})\n{checks}\n"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("COV_", "COVERAGE_"))}
    res = subprocess.run(
        [sys.executable, "-c", code],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
