"""Production-source codegraph extraction for the 3-band pure-Python constellation."""

from collections import Counter
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Literal

from _compat import frozendict
from archmap.paths import REPO_ROOT
from cg_offline import EdgeKind, ExtractedEdge, extract_repository

type BandId = Literal["band1", "band2", "band3"]


@dataclass(frozen=True, kw_only=True, slots=True)
class ComponentSpec:
    label: str
    full: str
    accent: str
    tint: str
    band: BandId
    sublayers: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class ConstellationFile:
    path: str
    comp: str
    sub: str
    band: BandId
    symbols: int


@dataclass(frozen=True, kw_only=True, slots=True)
class ConstellationEdge:
    src: str
    tgt: str
    weight: int


@dataclass(frozen=True, kw_only=True, slots=True)
class ConstellationData:
    files: tuple[ConstellationFile, ...]
    edges: tuple[ConstellationEdge, ...]


# Ordered across the 3 pure-Python architectural bands (mirroring [tool.importlinter]).
COMPONENTS: frozendict[str, ComponentSpec] = frozendict(
    {
        "py:migrate": ComponentSpec(
            label="pgdorm.migrate",
            full="pgdorm.migrate",
            accent="c-mig",
            tint="t-mig",
            band="band3",
            sublayers=("_cli", "_exec", "_plan", "_catalog"),
        ),
        "py:pgdorm": ComponentSpec(
            label="pgdorm / typing",
            full="pgdorm & pgdorm.typing",
            accent="c-fac",
            tint="t-fac",
            band="band3",
        ),
        "py:testing": ComponentSpec(
            label="pgdorm.testing",
            full="pgdorm.testing",
            accent="c-test",
            tint="t-test",
            band="band3",
        ),
        "py:codegraph": ComponentSpec(
            label="pgdorm.codegraph",
            full="pgdorm.codegraph",
            accent="c-cg",
            tint="t-cg",
            band="band3",
            sublayers=("_cli", "_query", "_sync", "_schema", "_extract"),
        ),
        "py:query": ComponentSpec(
            label="pgdorm.query",
            full="pgdorm.query",
            accent="c-qry",
            tint="t-qry",
            band="band2",
            sublayers=("_compile", "_ast", "_clauses"),
        ),
        "py:runtime": ComponentSpec(
            label="pgdorm.runtime",
            full="pgdorm.runtime",
            accent="c-rt",
            tint="t-rt",
            band="band2",
            sublayers=("_pool", "_exec", "_sql_cov", "_primitives"),
        ),
        "py:model": ComponentSpec(
            label="pgdorm.model",
            full="pgdorm.model",
            accent="c-mod",
            tint="t-mod",
            band="band1",
            sublayers=("_schema", "_rules", "_fields", "_expr"),
        ),
        "py:enums": ComponentSpec(
            label="pgdorm.enums",
            full="pgdorm.enums",
            accent="c-enum",
            tint="t-enum",
            band="band1",
        ),
        "py:_compat": ComponentSpec(
            label="pgdorm._compat",
            full="pgdorm._compat",
            accent="c-cmp",
            tint="t-cmp",
            band="band1",
        ),
    }
)


_TOP_FILE_MAP: frozendict[str, tuple[str, str, BandId]] = frozendict(
    {
        "__init__.py": ("py:pgdorm", "__init__", "band3"),
        "typing.py": ("py:pgdorm", "typing", "band3"),
        "_compat.py": ("py:_compat", "_compat", "band1"),
        "enums.py": ("py:enums", "enums", "band1"),
    }
)


def classify_prod_file(path: str) -> tuple[str, str, BandId] | None:
    """Classify production Python source files under `python/pgdorm/**/*.py`."""
    parts = path.split("/")
    if (
        len(parts) < 3
        or parts[0] != "python"
        or parts[1] != "pgdorm"
        or not parts[-1].endswith(".py")
    ):
        return None
    seg = parts[2]
    if seg in _TOP_FILE_MAP:
        return _TOP_FILE_MAP[seg]
    comp = f"py:{seg}"
    spec = COMPONENTS.get(comp)
    if spec is None:
        return None
    has_sub = len(parts) >= 4 and parts[3].startswith("_") and not parts[3].endswith(".py")
    return (comp, parts[3] if has_sub else seg, spec.band)


def collect_production_paths(root: Path) -> list[str]:
    """Collect production Python source files under `python/pgdorm/` for fast offline extraction."""
    py_dir = root / "python" / "pgdorm"
    if not py_dir.is_dir():
        return []
    return sorted(
        p.relative_to(root).as_posix()
        for p in py_dir.rglob("*.py")
        if p.is_file() and "__pycache__" not in p.parts
    )


def _resolve_edges(
    raw_edges: tuple[ExtractedEdge, ...],
    sym_file: dict[str, str],
    valid_paths: set[str],
) -> tuple[ConstellationEdge, ...]:
    counts: Counter[tuple[str, str]] = Counter()
    for e in raw_edges:
        if e.kind_id == EdgeKind.CONTAINS:
            continue
        sf, tf = sym_file.get(e.source_key), sym_file.get(e.target_key)
        if sf and tf and sf != tf and sf in valid_paths and tf in valid_paths:
            counts[(sf, tf)] += 1
    return tuple(ConstellationEdge(src=s, tgt=t, weight=w) for (s, t), w in sorted(counts.items()))


@cache
def _extract_cached(root: Path) -> ConstellationData:
    extraction = extract_repository(root, paths=collect_production_paths(root))
    sym_file = {s.symbol_key: s.file_path for s in extraction.symbols}
    sym_counts: Counter[str] = Counter(s.file_path for s in extraction.symbols)

    meta_by_path: dict[str, tuple[str, str, BandId]] = {}
    for f in extraction.files:
        info = classify_prod_file(f.file_path)
        if info is not None:
            meta_by_path[f.file_path] = info

    edges = _resolve_edges(extraction.edges, sym_file, set(meta_by_path))
    files = tuple(
        ConstellationFile(
            path=p,
            comp=info[0],
            sub=info[1],
            band=info[2],
            symbols=sym_counts[p],
        )
        for p, info in sorted(meta_by_path.items())
    )
    return ConstellationData(files=files, edges=edges)


def extract_constellation(root: Path = REPO_ROOT) -> ConstellationData:
    """Extract pure-Python production constellation data offline from `root`."""
    return _extract_cached(root.resolve())
