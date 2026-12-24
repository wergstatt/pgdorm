import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

_WHEEL_FREE_CHECK = """\
import importlib.abc
import importlib.machinery
import runpy
import sys
from pathlib import Path


class _BlockPgdormFinder(importlib.abc.MetaPathFinder):
    def find_spec(
        self,
        fullname: str,
        path: object = None,
        target: object = None,
    ) -> importlib.machinery.ModuleSpec | None:
        if fullname == "pgdorm" or fullname.startswith("pgdorm."):
            raise ModuleNotFoundError("No module named 'pgdorm'", name="pgdorm")
        return None


for loaded in [k for k in sys.modules if k == "pgdorm" or k.startswith("pgdorm.")]:
    del sys.modules[loaded]
sys.meta_path.insert(0, _BlockPgdormFinder())

try:
    import pgdorm
except ModuleNotFoundError:
    pass
else:
    raise AssertionError("Expected pgdorm import to be blocked")

repo = Path.cwd()
sys.path.insert(0, str(repo / "tools"))

from docsgen import lint, mkdocs_hooks

assert mkdocs_hooks is not None
assert lint.check_all() == []

examples_tools = runpy.run_path(str(repo / "examples" / "_tools.py"))
check_fn = examples_tools["check_all"]
assert check_fn() == []
assert "pgdorm" not in sys.modules
"""


def test_docsgen_and_examples_check_run_without_pgdorm_wheel() -> None:
    proc = subprocess.run(
        [sys.executable, "-c", _WHEEL_FREE_CHECK],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Wheel-free check failed:\n{proc.stdout}\n{proc.stderr}"


_TIER0_TOOLS_NO_WHEEL_CHECK = """\
import importlib.abc
import importlib.machinery
import os
import sys
from pathlib import Path

os.environ.pop("PGDORM_CODEGRAPH_DSN", None)
repo = Path.cwd()
py_src = str((repo / "python").resolve())
sys.path = [p for p in sys.path if Path(p).resolve() != Path(py_src)]


class _NoEditableOrRustExtFinder(importlib.abc.MetaPathFinder):
    def find_spec(
        self,
        fullname: str,
        path: object = None,
        target: object = None,
    ) -> importlib.machinery.ModuleSpec | None:
        if fullname == "pgdorm._pgdorm" or fullname.startswith("pgdorm._pgdorm."):
            raise ModuleNotFoundError("No module named 'pgdorm._pgdorm'", name="pgdorm._pgdorm")
        if fullname == "pgdorm" and path is None:
            raise ModuleNotFoundError("No module named 'pgdorm'", name="pgdorm")
        return None


for loaded in [k for k in sys.modules if k == "pgdorm" or k.startswith("pgdorm.")]:
    del sys.modules[loaded]
sys.meta_path.insert(0, _NoEditableOrRustExtFinder())

try:
    import pgdorm
except ModuleNotFoundError:
    pass
else:
    raise AssertionError("Expected top-level pgdorm import to be blocked")

import pytest

rc = pytest.main(
    [
        "-q",
        "-p",
        "no:pgdorm",
        "tools/test_archmap_constellation.py",
        "tools/test_archmap_dot.py",
        "tools/test_impact.py",
        "tools/test_agents_status.py",
        "tools/test_ws.py",
    ]
)
assert rc == 0, f"Tier-0 wheel-free tool tests failed with exit code {rc}"
assert "pgdorm" not in sys.modules
assert "pgdorm._pgdorm" not in sys.modules
"""


def test_tier0_tool_suites_run_without_installed_pgdorm_or_compiled_wheel() -> None:
    proc = subprocess.run(
        [sys.executable, "-c", _TIER0_TOOLS_NO_WHEEL_CHECK],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, (
        f"Tier-0 wheel-free tool tests failed:\n{proc.stdout}\n{proc.stderr}"
    )


def test_sig_sync_collapses_multiline_constants_and_suppresses_builtin_docs() -> None:
    sys.path.insert(0, str(REPO_ROOT / "tools"))
    from docsgen import sig_sync

    img_sig = sig_sync.render_symbol_code("pgdorm.testing", "PG18_IMAGE")
    assert img_sig == 'PG18_IMAGE = "postgres:18-alpine"'
    assert "\n" not in img_sig

    assert sig_sync.extract_symbol_doc("pgdorm.testing", "PG18_IMAGE") is None
    assert sig_sync.extract_symbol_doc("pgdorm.migrate", "LockMode") is None

    select_sig = sig_sync.render_symbol_code("pgdorm.typing", "Select")
    assert "def where(" in select_sig
    assert "def columns(" in select_sig
    assert "def join(" in select_sig
    assert "def semi_join(" in select_sig
    assert len(select_sig.splitlines()) > 10

    insert_sig = sig_sync.render_symbol_code("pgdorm.typing", "Insert")
    assert "def values(" in insert_sig
    assert "def returning(" in insert_sig


def test_usage_index_and_coverage_report() -> None:
    sys.path.insert(0, str(REPO_ROOT / "tools"))
    from docsgen import usage_index
    from docsgen.paths import DOCS_DIR

    sym_idx = usage_index.build_symbol_usage_index()
    assert ("pgdorm", "select") in sym_idx
    assert ("pgdorm.migrate", "sync_schema") in sym_idx
    assert len(sym_idx[("pgdorm", "select")]) > usage_index.MAX_USED_IN_LINKS

    used_line = usage_index.render_symbol_used_in(
        "pgdorm", "select", src=DOCS_DIR / "reference" / "queries-and-dml.md"
    )
    assert used_line.startswith("Used in: [")
    assert "+ " not in used_line
    assert " more" in used_line

    cli_idx = usage_index.build_cli_usage_index()
    assert "sync" in cli_idx
    assert "drift" in cli_idx

    proc = subprocess.run(
        [sys.executable, "tools/docsgen", "coverage-report"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "Reference & Tutorial Coverage Report" in proc.stdout
    assert "pgdorm.migrate:" in proc.stdout
    assert "CLI subcommands:" in proc.stdout


def test_unified_sync_plan_order_and_dry_run() -> None:
    sys.path.insert(0, str(REPO_ROOT / "tools"))
    import sync as sync_tool

    fast = sync_tool.build_plan(live=False, python="python")
    assert [step.name for step in fast] == [
        "gen-erds",
        "archmap-update",
        "docsgen-sync",
        "tests-readme",
    ]
    assert fast[0].cmd == ("python", "examples/_tools.py", "gen-erds")
    assert fast[1].cmd == ("python", "tools/archmap", "update")
    assert fast[2].cmd == ("python", "tools/docsgen", "sync")
    assert "--update-readmes" in fast[3].cmd

    live = sync_tool.build_plan(live=True, python="python")
    assert [step.name for step in live] == [
        "update-examples",
        "update-plans",
        "gen-erds",
        "archmap-update",
        "docsgen-sync",
        "tests-readme",
    ]
    assert live[0].cmd == (
        "python",
        "-m",
        "pytest",
        "tests/docs/test_examples.py",
        "--update-examples",
    )
    assert "--snapshot-update" in live[1].cmd
    assert "PG 19" in (sync_tool.__doc__ or "")

    proc = subprocess.run(
        [sys.executable, "tools/sync.py", "--dry-run"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "[1/4] gen-erds:" in proc.stdout
    assert "[2/4] archmap-update:" in proc.stdout
    assert "[4/4] tests-readme:" in proc.stdout

    proc_live = subprocess.run(
        [sys.executable, "tools/sync.py", "--live", "--dry-run"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_live.returncode == 0, proc_live.stderr
    assert "[1/6] update-examples:" in proc_live.stdout
    assert "[4/6] archmap-update:" in proc_live.stdout
    assert "[6/6] tests-readme:" in proc_live.stdout


def test_strip_noqa_comments_strips_directives_and_preserves_domain_comments() -> None:
    from docsgen.test_code_sync import strip_noqa_comments

    sample = (
        "# ruff: noqa: E501\n"
        "from fastapi import FastAPI  # noqa: E402\n"
        'PASS = "pass"  # noqa: S105 — CheckStatus enum value, not a password\n'
        "x = 1  # SchemaLintError: missing primary key\n"
        "y = 2  # keep this note  # noqa: F841\n"
        'literal = "keep # noqa: E501 inside strings"\n'
        "    # NOQA: PLR0913\n"
        "z = 3  # noqa\n"
    )
    got = strip_noqa_comments(sample)
    assert got == (
        "from fastapi import FastAPI\n"
        'PASS = "pass"\n'
        "x = 1  # SchemaLintError: missing primary key\n"
        "y = 2  # keep this note\n"
        'literal = "keep # noqa: E501 inside strings"\n'
        "z = 3"
    )
    assert strip_noqa_comments("") == ""


def test_sig_sync_strips_noqa_and_resolves_reexport_imports() -> None:
    import ast

    from docsgen import sig_sync

    for pkg, symbol in (
        ("pgdorm", "col"),
        ("pgdorm", "fk"),
        ("pgdorm", "self_fk"),
        ("pgdorm", "enums"),
        ("pgdorm.typing", "CheckStatus"),
        ("pgdorm.migrate", "sync_schema"),
        ("pgdorm.migrate", "upgrade_schema"),
        ("pgdorm.migrate", "enums"),
        ("pgdorm.testing", "postgres_container"),
    ):
        rendered = sig_sync.render_symbol_code(pkg, symbol)
        assert "noqa" not in rendered.lower(), f"noqa leaked in {pkg}:{symbol}:\n{rendered}"
        ast.parse(rendered)

    # Verify both `import <pkg>.enums as enums` and `from <pkg> import enums as enums` resolve.
    from_reexport = ast.parse("from pgdorm import enums as enums\n").body[0]
    migrate_reexport = ast.parse("from pgdorm.migrate import enums as enums\n").body[0]
    import_reexport = ast.parse("import pgdorm.enums as enums\n").body[0]
    assert sig_sync._is_def_for(from_reexport, "enums", "pgdorm")
    assert sig_sync._is_def_for(migrate_reexport, "enums", "pgdorm.migrate")
    assert sig_sync._is_def_for(import_reexport, "enums", "pgdorm")


def test_test_code_sync_strips_noqa_and_preserves_explanatory_comments() -> None:
    from docsgen.test_code_sync import extract_snippet

    fastapi_snippet = extract_snippet(
        "tests/integration/docs/test_doc_quickstart_and_library.py", "prod_fastapi_lifespan"
    )
    assert "noqa" not in fastapi_snippet.lower()
    assert "from fastapi import Depends, FastAPI, Request" in fastapi_snippet
    assert "from fastapi.responses import JSONResponse" in fastapi_snippet

    bad_table = extract_snippet("tests/unit/docs/test_doc_guide_snippets.py", "bad_table_name")
    assert "noqa" not in bad_table.lower()
    assert "# SchemaLintError:" in bad_table

    quickstart = extract_snippet(
        "tests/integration/docs/test_doc_quickstart_and_library.py", "quickstart_app"
    )
    assert quickstart.startswith(
        "import asyncio\nimport os\n\nimport pgdorm as pgd\n\n\nclass Guest"
    )
    assert "noqa" not in quickstart.lower()


def test_wire_transcript_uses_unnumbered_flush_headers_and_parses_legacy() -> None:
    from docsgen import wire

    flushes = [
        wire.Flush(rtts=1, statements=(wire.Stmt(sql="SELECT 1", rows=1),)),
        wire.Flush(rtts=1, error="23505", statements=(wire.Stmt(sql="INSERT INTO t VALUES (1)"),)),
    ]
    rendered = wire.format_transcript("demo", flushes)
    assert "\n-- flush · 1 RTT\n" in rendered
    assert "\n-- flush · 1 RTT · error 23505\n" in rendered
    assert "-- flush 1" not in rendered
    assert wire.parse_transcript(rendered) == flushes

    legacy = rendered.replace("-- flush · 1 RTT", "-- flush 1 · 1 RTT", 1).replace(
        "-- flush · 1 RTT · error 23505", "-- flush 2 · 1 RTT · error 23505", 1
    )
    assert wire.parse_transcript(legacy) == flushes
