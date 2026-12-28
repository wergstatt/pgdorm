from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
PKG_ROOT = REPO_ROOT / "python" / "pgdorm"
TOOLS_DIR = REPO_ROOT / "tools"
BENCH_DIR = REPO_ROOT / "bench"
CRATES_DIR = REPO_ROOT / "crates"
DIAGRAMS_DIR = REPO_ROOT / "docs" / "assets" / "art" / "diagrams"
BUILD_DIAGRAMS_DIR = REPO_ROOT / ".cache" / "docs-build" / "site" / "assets" / "art" / "diagrams"
BUDGET_TOML = REPO_ROOT / "tools" / "archmap" / "budget.toml"
SNAPSHOT_JSON = REPO_ROOT / "tools" / "archmap" / "snapshot.json"
PYPROJECT = REPO_ROOT / "pyproject.toml"


def rel(path: Path) -> str:
    return path.relative_to(REPO_ROOT).as_posix()
