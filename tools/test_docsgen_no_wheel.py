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
