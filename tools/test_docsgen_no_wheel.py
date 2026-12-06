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
    import pgdorm  # noqa: F401
except ModuleNotFoundError:
    pass
else:
    raise AssertionError("Expected pgdorm import to be blocked")

repo = Path.cwd()
sys.path.insert(0, str(repo / "tools"))

from docsgen import lint, mkdocs_hooks  # noqa: E402, F401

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


def test_sig_sync_collapses_multiline_constants_and_suppresses_builtin_docs() -> None:
    sys.path.insert(0, str(REPO_ROOT / "tools"))
    from docsgen import sig_sync

    rules_sig = sig_sync.render_symbol_code("pgdorm.migrate", "ONBOARDING_RULES")
    assert rules_sig.startswith("ONBOARDING_RULES: tuple[OnboardingRule, ...] = ...  # ")
    assert rules_sig.endswith(" entries")
    assert "\n" not in rules_sig

    legacy_sig = sig_sync.render_symbol_code("pgdorm.migrate", "LEGACY_MIGRATION_TABLES")
    assert legacy_sig == "LEGACY_MIGRATION_TABLES: frozenset[str] = ...  # 8 entries"

    assert sig_sync.extract_symbol_doc("pgdorm.migrate", "ONBOARDING_RULES") is None
    assert sig_sync.extract_symbol_doc("pgdorm.migrate", "LEGACY_MIGRATION_TABLES") is None
    assert sig_sync.extract_symbol_doc("pgdorm.migrate", "AuditSeverity") is None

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
    assert "audit-schema" in cli_idx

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
        "docsgen-sync",
        "tests-readme",
        "archmap-update",
    ]
    assert fast[0].cmd == ("python", "examples/_tools.py", "gen-erds")
    assert fast[1].cmd == ("python", "tools/docsgen", "sync")
    assert "--update-readmes" in fast[2].cmd
    assert fast[3].cmd == ("python", "tools/archmap", "update")

    live = sync_tool.build_plan(live=True, python="python")
    assert [step.name for step in live] == [
        "update-examples",
        "update-plans",
        "update-onboarding",
        "gen-erds",
        "docsgen-sync",
        "tests-readme",
        "archmap-update",
    ]
    assert "--update-examples" in live[0].cmd
    assert "--snapshot-update" in live[1].cmd
    assert "--update-onboarding" in live[2].cmd

    proc = subprocess.run(
        [sys.executable, "tools/sync.py", "--dry-run"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "[1/4] gen-erds:" in proc.stdout
    assert "[4/4] archmap-update:" in proc.stdout

    proc_live = subprocess.run(
        [sys.executable, "tools/sync.py", "--live", "--dry-run"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_live.returncode == 0, proc_live.stderr
    assert "[1/7] update-examples:" in proc_live.stdout
    assert "[7/7] archmap-update:" in proc_live.stdout
