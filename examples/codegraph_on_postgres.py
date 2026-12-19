# PostgreSQL-backed code graph: disposable `cg` schema, 4-layer indexing, and CoW overlays.

import asyncio
import shutil
import tempfile
from collections import Counter
from pathlib import Path

import pgdorm as pg
from pgdorm.codegraph import (
    CODEGRAPH_REGISTRY,
    CODEGRAPH_SCHEMA,
    CodeRepo,
    CodeWorkspace,
    EdgeKindType,
    GraphFile,
    SymbolEdge,
    SymbolNode,
    init_codegraph,
    sync_extraction,
)
from pgdorm.codegraph._extract import extract_repository
from schema import DATABASE_URL

REPO_KEY = "mini-dorm"

_RUST_LIB = """\
#[pyfunction]
pub fn compute_score(points: i64) -> i64 {
    points * 2
}
"""

_PYI_STUB = """\
def compute_score(points: int) -> int: ...
"""

_MODELS_PY = """\
import pgdorm as pg


class Guest(pg.Table):
    guest_id: pg.Col[int] = pg.pk()
    peanut_points: pg.Col[int] = pg.col()
"""

_SERVICE_PY = """\
import pgdorm as pg
from myapp._core import compute_score
from myapp.models import Guest


async def rank_guests(pool: pg.Pool) -> list[int]:
    rows = await pool.all(pg.select(Guest).columns(Guest.peanut_points))
    return [compute_score(r[0]) for r in rows]
"""

_SERVICE_MODIFIED_PY = """\
import pgdorm as pg
from myapp._core import compute_score
from myapp.models import Guest


async def rank_guests(pool: pg.Pool) -> list[int]:
    rows = await pool.all(pg.select(Guest).columns(Guest.peanut_points))
    return [compute_score(r[0]) + 1 for r in rows]
"""

_DOC_MD = """\
# Scoring Guests

Rank `Guest` records with `compute_score` from `python/myapp/service.py`.
"""


def _write_mini_repo(root: Path) -> None:
    files = {
        "crates/core/src/lib.rs": _RUST_LIB,
        "python/myapp/_core.pyi": _PYI_STUB,
        "python/myapp/models.py": _MODELS_PY,
        "python/myapp/service.py": _SERVICE_PY,
        "docs/guide/scoring.md": _DOC_MD,
    }
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


async def bootstrap_codegraph(pool: pg.Pool) -> None:
    # Create the disposable `cg` schema cleanly alongside application migrations (no ledger edits).
    await init_codegraph(pool, reset=True)
    table_names = sorted(t.__pg_table__ for t in CODEGRAPH_REGISTRY.tables)
    print(f"schema={CODEGRAPH_SCHEMA} tables={len(table_names)}")
    # => schema=cg tables=9


async def index_main_workspace(pool: pg.Pool, repo_root: Path) -> None:
    # Extract Rust, PyO3 stub, Python `pg.Table`, and Markdown docs into `workspace="main"`.
    extraction = extract_repository(repo_root)
    stats = await sync_extraction(
        pool,
        repo_key=REPO_KEY,
        root_path=str(repo_root),
        workspace="main",
        result=extraction,
    )
    edge_rows = await pool.all(
        pg.select(SymbolEdge)
        .columns(SymbolEdge.edge_kind_type_id)
        .join(CodeWorkspace)
        .join(CodeRepo)
        .where((CodeRepo.repo_key == REPO_KEY) & (CodeWorkspace.name == "main"))
    )
    counts = Counter(EdgeKindType(int(row[0])).name for row in edge_rows)
    print(
        f"main: upserted={stats.files_upserted} unchanged={stats.files_unchanged} "
        f"symbols={stats.symbols_written} edges={stats.edges_written}"
    )
    # => main: upserted=5 unchanged=0 symbols=10 edges=16
    print(
        f"cross-layer: ffi={counts['FFI_BINDS']} "
        f"queries_table={counts['QUERIES_TABLE']} documents={counts['DOCUMENTS']}"
    )
    # => cross-layer: ffi=1 queries_table=1 documents=1


async def apply_cow_overlay(pool: pg.Pool, repo_root: Path) -> None:
    # Mutate 1 file and delete 1 doc; Copy-on-Write stores only the dirty/tombstoned deltas.
    (repo_root / "python/myapp/service.py").write_text(_SERVICE_MODIFIED_PY, encoding="utf-8")
    (repo_root / "docs/guide/scoring.md").unlink()
    overlay_stats = await sync_extraction(
        pool,
        repo_key=REPO_KEY,
        root_path=str(repo_root),
        workspace="feature-branch",
        result=extract_repository(repo_root),
    )
    print(
        f"overlay: upserted={overlay_stats.files_upserted} "
        f"tombstoned={overlay_stats.files_tombstoned} "
        f"unchanged={overlay_stats.files_unchanged}"
    )
    # => overlay: upserted=1 tombstoned=1 unchanged=3


async def inspect_workspace_isolation(pool: pg.Pool) -> None:
    # Query `cg.graph_file` in 1 RTT: `main` stays intact, `feature-branch` stores only deltas.
    async with pool.trace() as tr:
        rows = await pool.all(
            pg.select(GraphFile)
            .columns(CodeWorkspace.name, GraphFile.file_path, GraphFile.is_tombstone)
            .join(CodeWorkspace)
            .join(CodeRepo)
            .where(CodeRepo.repo_key == REPO_KEY)
            .order_by(CodeWorkspace.name.asc(), GraphFile.file_path.asc())
        )
    main_live = {r[1] for r in rows if r[0] == "main" and not r[2]}
    overlay_rows = [(r[1], r[2]) for r in rows if r[0] == "feature-branch"]
    tombstones = {fp for fp, is_tomb in overlay_rows if is_tomb}
    overrides = {fp for fp, is_tomb in overlay_rows if not is_tomb}
    effective_live = (main_live - tombstones) | overrides
    print(
        f"rtts={tr.rtts} main_files={len(main_live)} "
        f"overlay_deltas={len(overlay_rows)} effective_live={len(effective_live)}"
    )
    # => rtts=1 main_files=5 overlay_deltas=2 effective_live=4


async def query_table_callers(pool: pg.Pool) -> None:
    # Find every symbol that queries `Guest` or binds to Rust via typed `pgdorm` joins in 1 RTT.
    rows = await pool.all(
        pg.select(SymbolEdge)
        .columns(
            SymbolEdge.edge_kind_type_id,
            SymbolNode.qualified_name,
            SymbolEdge.target_key,
        )
        .join(
            SymbolNode,
            on=(
                (SymbolEdge.source_key == SymbolNode.symbol_key)
                & (SymbolEdge.code_workspace_id == SymbolNode.code_workspace_id)
            ),
        )
        .join(CodeWorkspace, on=SymbolEdge.code_workspace_id == CodeWorkspace.code_workspace_id)
        .join(CodeRepo)
        .where(
            (CodeRepo.repo_key == REPO_KEY)
            & (CodeWorkspace.name == "main")
            & SymbolEdge.edge_kind_type_id.in_any(
                (EdgeKindType.FFI_BINDS, EdgeKindType.QUERIES_TABLE)
            )
        )
        .order_by(SymbolEdge.edge_kind_type_id.asc(), SymbolNode.qualified_name.asc())
    )
    for kind_id, source_name, target_key in rows:
        print(f"{EdgeKindType(int(kind_id)).name}: {source_name} -> {target_key}")
        # => FFI_BINDS: compute_score -> py:python.myapp._core.compute_score
        # => QUERIES_TABLE: python.myapp.service.rank_guests -> py:myapp.models.Guest


async def setup(pool: pg.Pool) -> Path:
    await pool.drop_schema(CODEGRAPH_SCHEMA, if_exists=True, cascade=True)
    repo_root = Path(tempfile.mkdtemp(prefix="pgdorm_cg_example_"))
    _write_mini_repo(repo_root)
    return repo_root


async def run(pool: pg.Pool, repo_root: Path) -> None:
    try:
        await bootstrap_codegraph(pool)
        await index_main_workspace(pool, repo_root)
        await apply_cow_overlay(pool, repo_root)
        await inspect_workspace_isolation(pool)
        await query_table_callers(pool)
    finally:
        shutil.rmtree(repo_root, ignore_errors=True)


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL)
    try:
        repo_root = await setup(pool)
        await run(pool, repo_root)
    finally:
        await pool.drop_schema(CODEGRAPH_SCHEMA, if_exists=True, cascade=True)
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
