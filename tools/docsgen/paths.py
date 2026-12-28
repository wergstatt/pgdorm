import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCS_DIR = REPO_ROOT / "docs"
ASSETS_DIR = DOCS_DIR / "assets"
ART_DIR = ASSETS_DIR / "art"
DIAGRAMS_DIR = ART_DIR / "diagrams"
BUILD_CACHE_DIR = REPO_ROOT / ".cache" / "docs-build"
BUILD_SITE_DIR = BUILD_CACHE_DIR / "site"
BUILD_DIAGRAMS_DIR = BUILD_SITE_DIR / "assets" / "art" / "diagrams"
ERD_DIR = ASSETS_DIR / "erd"
EXAMPLES_DIR = REPO_ROOT / "examples"
WIRE_DIR = EXAMPLES_DIR / "__wire__"
SCHEMA_PATH = EXAMPLES_DIR / "schema"
BENCH_DIR = REPO_ROOT / "bench"
BENCH_README = BENCH_DIR / "README.md"
BENCH_RESULTS = BENCH_DIR / "results.json"
FOOTPRINT_RESULTS = BENCH_DIR / "footprint_results.json"
MKDOCS_YML = REPO_ROOT / "mkdocs.yml"
EXAMPLES_README = EXAMPLES_DIR / "README.md"


def rel_link(src: Path, target: Path) -> str:
    """POSIX relative link from the markdown file `src` to `target` (works on GitLab and MkDocs)."""
    return Path(os.path.relpath(target, src.parent)).as_posix()
