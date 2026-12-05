"""Unit tests verifying Python 3.15+ native features adopted by pgdorm."""

import subprocess
import sys

import pgdorm as pg
from pgdorm.migrate import SchemaSnapshot


class Py315Sample(pg.Table, schema="public"):
    py315_sample_id: pg.Col[int] = pg.pk()
    name: pg.Col[str]


def test_frozendict_registry_and_schema_snapshot_are_immutable_and_hashable() -> None:
    frozen = pg.Registry(Py315Sample).freeze()
    assert isinstance(frozen._by_key, frozendict)
    assert hash(frozen._by_key) == hash(frozendict({("public", "py315_sample"): Py315Sample}))

    snap = SchemaSnapshot(schema="public", tables={})
    assert isinstance(snap.tables, frozendict)
    assert hash(snap.tables) == hash(frozendict())
    assert not hasattr(snap.tables, "__setitem__")
    # Passing an existing frozendict preserves it directly without copying
    snap2 = SchemaSnapshot(schema="public", tables=frozendict())
    assert isinstance(snap2.tables, frozendict)
    assert repr(pg.UNSET) == "UNSET"


def test_typeform_param_preserves_union_and_generic_pg_types() -> None:
    p_opt = pg.param("maybe_id", int | None)
    assert p_opt.pg_type == "int8"

    p_tags = pg.param("tags", list[str])
    assert p_tags.pg_type == "text[]"


def test_lazy_imports_defer_pydantic_and_optional_runtime_modules() -> None:
    code = (
        "import sys, pgdorm\n"
        "assert 'pydantic' not in sys.modules, 'pydantic was imported eagerly'\n"
        "assert 'pydantic_core' not in sys.modules, 'pydantic_core was imported eagerly'\n"
        "assert 'pgdorm.runtime._doctor' not in sys.modules, '_doctor was imported eagerly'\n"
        "assert 'pgdorm.runtime._listen' not in sys.modules, '_listen was imported eagerly'\n"
        "assert 'pgdorm.runtime._telemetry' not in sys.modules, '_telemetry was imported eagerly'\n"
    )
    res = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
