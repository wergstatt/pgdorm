import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCS_DIR = REPO_ROOT / "docs"
ASSETS_DIR = DOCS_DIR / "assets"
ART_DIR = ASSETS_DIR / "art"
DIAGRAMS_DIR = ART_DIR / "diagrams"
ERD_DIR = ASSETS_DIR / "erd"
EXAMPLES_DIR = REPO_ROOT / "examples"
WIRE_DIR = EXAMPLES_DIR / "__wire__"
SCHEMA_PATH = EXAMPLES_DIR / "schema.py"
BENCH_DIR = REPO_ROOT / "bench"
BENCH_README = BENCH_DIR / "README.md"
BENCH_RESULTS = BENCH_DIR / "results.json"
ORM_BENCH_RESULTS = BENCH_DIR / "orm_benchmarks_results.json"
FOOTPRINT_RESULTS = BENCH_DIR / "footprint_results.json"
MKDOCS_YML = REPO_ROOT / "mkdocs.yml"
EXAMPLES_README = EXAMPLES_DIR / "README.md"


def rel_link(src: Path, target: Path) -> str:
    """POSIX relative link from the markdown file `src` to `target` (works on GitLab and MkDocs)."""
    return Path(os.path.relpath(target, src.parent)).as_posix()
