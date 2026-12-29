"""Subprocess guard verifying cold `import pgdorm` skips heavy optional subsystems."""

import json
import subprocess
import sys


def test_cold_import_pgdorm_skips_heavy_subsystems() -> None:
    """Importing `pgdorm` in a fresh interpreter must not eagerly load optional subsystems."""
    code = (
        "import json, sys, pgdorm\n"
        "forbidden = (\n"
        "    'urllib.request',\n"
        "    'http.client',\n"
        "    'xml.sax.saxutils',\n"
        "    'pydantic',\n"
        "    'pydantic_core',\n"
        "    'psycopg',\n"
        "    'typer',\n"
        "    'rich',\n"
        "    'pgdorm.runtime._sql_cov',\n"
        "    'pgdorm.runtime._exec._probe_wire',\n"
        "    'pgdorm.runtime._exec._probe_pipeline',\n"
        "    'pgdorm.runtime._exec._probe_schema',\n"
        "    'pgdorm.runtime._pool._doctor',\n"
        "    'pgdorm.model._schema._erd',\n"
        "    'pgdorm.query._compile._coverage_extract',\n"
        ")\n"
        "loaded = [m for m in forbidden if m in sys.modules]\n"
        "print(json.dumps(loaded))\n"
    )
    out = subprocess.check_output([sys.executable, "-c", code], text=True)
    loaded = json.loads(out.strip())
    assert loaded == [], f"Unexpected modules eagerly loaded by `import pgdorm`: {loaded}"


def test_lazy_public_exports_resolve_cleanly() -> None:
    """Deferred exports (`doctor`, `to_svg_erd`, `pgdorm.runtime.SqlCoverageRecorder`) resolve."""
    import pgdorm as pgd
    import pgdorm.runtime as pgdr

    assert callable(pgd.doctor)
    assert callable(pgd.to_svg_erd)
    assert pgdr.SqlCoverageRecorder is not None
    assert callable(pgdr.inspect_coverage)
